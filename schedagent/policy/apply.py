"""执行层：把 Profile 落地为对系统/进程/调度器/多资源 hook 的实际操作，并支持回滚。"""

from __future__ import annotations

import os
from typing import Optional

from ..log import get_logger
from ..models import ApplyResult, Profile, Snapshot
from ..runtime import tasks as task_ops
from ..runtime.scx import ScxController
from ..sensors.cgroup import Cgroup, resolve_cgroup, same_cgroup

log = get_logger("apply")


class Applier:
    """应用 profile；记录上一个 profile 以便回滚，支持 dry-run 与多资源联合执行。"""

    def __init__(
        self,
        scx: ScxController,
        target_cgroup: str = "",
        *,
        net_cgroup: str = "",
        mem_cgroup: str = "",
        io_cgroup: str = "",
    ) -> None:
        self.scx = scx
        self.target_cgroup = resolve_cgroup(target_cgroup) if target_cgroup else ""
        self.net_cgroup = net_cgroup
        self.mem_cgroup = mem_cgroup
        self.io_cgroup = io_cgroup
        self.cgroup = Cgroup()
        self.current: Optional[Profile] = None
        self._touched_pids: set[int] = set()

    # ------------------------------------------------------------ 应用
    def apply(self, profile: Profile, snapshot: Snapshot | None = None, *, dry_run: bool = False) -> ApplyResult:
        details: dict = {"profile": profile.name, "args": list(profile.args)}
        errors: list[str] = []

        if dry_run:
            details["dry_run"] = True
            details["would_set_nice"] = profile.task_nice
            if profile.net_action:
                details["would_set_net"] = {
                    "action": profile.net_action,
                    "port": profile.net_port,
                    "rate_bps": profile.net_rate_bps,
                }
            if profile.mem_limit_mb is not None:
                details["would_set_mem_mb"] = profile.mem_limit_mb
            if profile.io_device:
                details["would_set_io"] = {"device": profile.io_device, "write_bps": profile.io_write_bps}
            log.info("dry-run apply %s detail=%s", profile.name, details)
            return ApplyResult(ok=True, scheduler=profile.scheduler, details=details)

        # 记录当前 profile，使 enforce() 能按新 profile 的过滤条件执行
        self.current = profile

        # 1) sched_ext / scx
        if profile.scheduler and profile.scheduler != "none":
            res = self.scx.load(profile.scheduler, profile.args)
            details["scx"] = res.to_dict()
            if not res.ok:
                errors.append(res.error)
        else:
            res = self.scx.unload()
            details["scx"] = res.to_dict()

        # 2) cgroup CPU 调整
        if self.target_cgroup:
            if profile.cgroup_shares is not None:
                ok = self.cgroup.set_shares(self.target_cgroup, profile.cgroup_shares)
                details["cgroup_shares"] = ok
                if not ok:
                    errors.append("设置 cgroup shares 失败")
            if profile.cgroup_cpuset:
                ok = self.cgroup.set_cpuset(self.target_cgroup, profile.cgroup_cpuset)
                details["cgroup_cpuset"] = ok

        # 3) 任务级调整
        pids = self._target_pids(snapshot)
        if profile.task_nice is not None:
            changed = 0
            for pid in pids:
                if task_ops.set_nice(pid, profile.task_nice):
                    changed += 1
            details["nice"] = {"value": profile.task_nice, "changed": changed}
        if profile.task_affinity:
            changed = 0
            for pid in pids:
                if task_ops.set_affinity(pid, profile.task_affinity):
                    changed += 1
            details["affinity"] = {"cpus": profile.task_affinity, "changed": changed}

        # 4) 多资源联合管控（可选：eBPF 网络 / cgroup 内存 / cgroup IO）
        if profile.net_action and self.net_cgroup:
            try:
                from ..extensions.hooks import NetPolicyHook

                hook = NetPolicyHook()
                net_res = hook.set_policy(
                    self.net_cgroup,
                    profile.net_action,
                    profile.net_port,
                    profile.net_rate_bps,
                )
                details["net_policy"] = net_res
                if not net_res.get("ok"):
                    errors.append("设置网络策略失败")
            except Exception as exc:
                details["net_policy"] = {"ok": False, "error": str(exc)}
                errors.append(f"网络策略异常: {exc}")

        if profile.mem_limit_mb is not None and self.mem_cgroup:
            ok = self.cgroup.set_memory_limit(self.mem_cgroup, int(profile.mem_limit_mb) * 1024 * 1024)
            details["mem_limit_mb"] = {"value": profile.mem_limit_mb, "ok": ok}
            if not ok:
                errors.append("设置内存限制失败")

        if profile.io_device and self.io_cgroup:
            ok = self.cgroup.set_io_throttle(self.io_cgroup, profile.io_device, write_bps=profile.io_write_bps)
            details["io_throttle"] = {"device": profile.io_device, "write_bps": profile.io_write_bps, "ok": ok}
            if not ok:
                errors.append("设置 IO 限速失败")

        self._touched_pids.update(pids)
        ok = not errors
        result = ApplyResult(ok=ok, scheduler=profile.scheduler, details=details, error="; ".join(errors))
        log.info("apply %s ok=%s detail=%s", profile.name, ok, details)
        return result

    def reset(self) -> ApplyResult:
        """恢复默认：停止 scx、恢复目标任务 nice=0。"""
        res = self.scx.unload()
        restored = 0
        for pid in list(self._touched_pids):
            if os.path.isdir(f"/proc/{pid}") and task_ops.set_nice(pid, 0):
                restored += 1
        self._touched_pids.clear()
        self.current = None
        return ApplyResult(ok=res.ok, scheduler="none", details={"profile": "baseline", "scx": res.to_dict(), "nices": restored})

    def rollback(self, previous: Optional[Profile]) -> ApplyResult:
        if previous is not None:
            return self.apply(previous)
        return self.reset()

    # ------------------------------------------------------------ 持续执行
    def enforce(self, snapshot: Snapshot) -> dict:
        """在闭环测量期间持续把任务级策略应用到新出现的进程上。

        基准 workload 每轮都会创建新进程，仅在 apply() 时设置一次是不够的；
        控制器每次采样后调用本方法，保证策略在测量窗口内始终生效。
        """
        if self.current is None:
            return {}
        profile = self.current
        if profile.task_nice is None and not profile.task_affinity:
            return {}

        pids = self._target_pids(snapshot)
        nice_changed = 0
        aff_changed = 0
        for pid in pids:
            if profile.task_nice is not None and task_ops.set_nice(pid, profile.task_nice):
                nice_changed += 1
            if profile.task_affinity and task_ops.set_affinity(pid, profile.task_affinity):
                aff_changed += 1
        self._touched_pids.update(pids)
        return {"pids": len(pids), "nice_changed": nice_changed, "affinity_changed": aff_changed}

    # ------------------------------------------------------------ 辅助
    def _target_pids(self, snapshot: Snapshot | None) -> list[int]:
        if snapshot is None:
            return []
        prefix = self.current.task_comm if self.current else ""
        pids: list[int] = []
        for task in snapshot.tasks:
            if prefix and not task.comm.startswith(prefix):
                continue
            if not self.target_cgroup or same_cgroup(task.cgroup, self.target_cgroup):
                pids.append(task.pid)
        return pids
