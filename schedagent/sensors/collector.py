"""感知层入口：把 /proc、cgroup、eBPF(sched_ext / sched_lat / net) 状态汇总为 Snapshot。"""

from __future__ import annotations

import os
import time

from ..models import Snapshot
from ..util import read_text
from .cgroup import Cgroup, resolve_cgroup, same_cgroup
from .ebpf import EbpfSchedSensor
from .procfs import Procfs


class Collector:
    """有状态的快照采集器。

    :param target_cgroup: 目标 workload 的 cgroup 路径；为空时只做系统级感知。
    :param enable_ebpf: 是否采集 eBPF sched_lat 唤醒延迟指标。
    :param net_cgroup: 可选，配合已运行的 net_policy hook 读取网络端口统计。
    :param mem_cgroup: 可选，读取指定 cgroup 的内存压力指标。
    """

    def __init__(
        self,
        target_cgroup: str = "",
        *,
        enable_ebpf: bool = False,
        net_cgroup: str = "",
        mem_cgroup: str = "",
    ) -> None:
        self.procfs = Procfs()
        self.cgroup = Cgroup()
        self.target_cgroup = os.path.realpath(resolve_cgroup(target_cgroup)) if target_cgroup else ""
        self.enable_ebpf = enable_ebpf
        self.net_cgroup = net_cgroup
        self.mem_cgroup = mem_cgroup
        self._ebpf_sensor = EbpfSchedSensor()

    # ------------------------------------------------------------ 辅助
    def _target_tasks(self, tasks):
        if not self.target_cgroup:
            return tasks
        return [task for task in tasks if same_cgroup(task.cgroup, self.target_cgroup)]

    def _cgroup_pids(self) -> list[int] | None:
        """只采样目标 cgroup 内的进程，避免全量扫描 /proc 干扰测量。"""
        if not self.target_cgroup:
            return None
        raw = read_text(os.path.join(self.target_cgroup, "cgroup.procs"))
        pids = []
        for line in raw.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.append(int(line))
        return pids

    # ------------------------------------------------------------ 快照
    def snapshot(self) -> Snapshot:
        from ..runtime.scx import ScxController  # 延迟导入避免循环

        snap = Snapshot(ts=time.time())
        snap.cpu = self.procfs.cpu()
        snap.sched = self.procfs.sched()
        snap.tasks = self.procfs.tasks(self._cgroup_pids())
        snap.target_cgroup = self.target_cgroup
        snap.scx = ScxController().state()

        if self.target_cgroup:
            try:
                snap.cgroups = [self.cgroup.info(self.target_cgroup)]
            except OSError:
                snap.cgroups = []

        if self.enable_ebpf or self._ebpf_sensor.alive():
            st = self._ebpf_sensor.stats()
            if st.get("ok"):
                snap.meta["ebpf_sched"] = st

        if self.mem_cgroup:
            try:
                snap.meta["memory"] = self.cgroup.memory_stats(self.mem_cgroup)
            except OSError:
                pass

        if self.net_cgroup:
            try:
                from ..extensions.hooks import NetPolicyHook

                hook = NetPolicyHook()
                if hook.alive():
                    st = hook.stats()
                    if st.get("ok"):
                        snap.meta["network"] = st
            except Exception:
                pass

        snap.meta["cgroup_version"] = self.cgroup.version
        snap.meta["cpu_count"] = os.cpu_count() or 1
        return snap

    def target_tasks(self):
        return self._target_tasks(self.procfs.tasks())
