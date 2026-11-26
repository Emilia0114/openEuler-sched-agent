"""感知层入口：把 /proc、cgroup、sched_ext 状态汇总为 Snapshot。"""

from __future__ import annotations

import os
from typing import Optional

from ..models import CgroupInfo, Snapshot
from ..util import read_text
from .cgroup import Cgroup, resolve_cgroup
from .procfs import Procfs


class Collector:
    """有状态的快照采集器。

    :param target_cgroup: 目标 workload 的 cgroup 路径；为空时只做系统级感知。
    """

    def __init__(self, target_cgroup: str = "") -> None:
        self.procfs = Procfs()
        self.cgroup = Cgroup()
        self.target_cgroup = os.path.realpath(resolve_cgroup(target_cgroup)) if target_cgroup else ""

    # ------------------------------------------------------------ 辅助
    def _target_tasks(self, tasks):
        if not self.target_cgroup:
            return tasks
        target = os.path.abspath(self.target_cgroup)
        selected = []
        for task in tasks:
            cg = resolve_cgroup(task.cgroup) if task.cgroup else ""
            if cg and os.path.abspath(cg).startswith(target):
                selected.append(task)
        return selected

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

        snap = Snapshot(ts=__import__("time").time())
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
        snap.meta["cgroup_version"] = self.cgroup.version
        snap.meta["cpu_count"] = os.cpu_count() or 1
        return snap

    def target_tasks(self):
        return self._target_tasks(self.procfs.tasks())
