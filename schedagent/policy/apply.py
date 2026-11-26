"""执行层：把 Profile 落地为对系统/进程/调度器的实际操作，并支持回滚。"""

from __future__ import annotations

import os
from typing import Optional

from ..models import ApplyResult, Profile, Snapshot
from ..runtime.scx import ScxController
from ..runtime import tasks as task_ops
from ..sensors.cgroup import Cgroup, resolve_cgroup
from ..log import get_logger

log = get_logger("apply")


class Applier:
    """应用 profile；记录上一个 profile 以便回滚。"""

    def __init__(self, scx: ScxController, target_cgroup: str = "") -> None:
        self.scx = scx
        self.target_cgroup = resolve_cgroup(target_cgroup) if target_cgroup else ""
        self.target_key = os.path.realpath(self.target_cgroup) if self.target_cgroup else ""
        self.cgroup = Cgroup()
        self.current: Optional[Profile] = None
        self._touched_pids: set[int] = set()

    # ------------------------------------------------------------ 应用
    def apply(self, profile: Profile, snapshot: Snapshot | None = None) -> ApplyResult:
        details: dict = {"profile": profile.name}
        errors: list[str] = []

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

        # 2) cgroup 调整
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
        return ApplyResult(ok=res.ok, scheduler="none", details={"scx": res.to_dict(), "nices": restored})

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
            if not self.target_key:
                pids.append(task.pid)
                continue
            cg = resolve_cgroup(task.cgroup) if task.cgroup else ""
            if cg and os.path.realpath(cg).startswith(self.target_key):
                pids.append(task.pid)
        return pids
