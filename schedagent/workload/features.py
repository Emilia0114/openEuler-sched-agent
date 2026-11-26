"""把 Snapshot 变成可解释的分类特征。"""

from __future__ import annotations

import os
from typing import Optional

from ..models import Features, Snapshot
from ..sensors.cgroup import same_cgroup

# 判定「目标 workload」时忽略的进程（Agent 自身、采集器）
IGNORED_COMMS = {"schedagent", "python3", "python", "bpftrace", "perf", "ps", "sshd"}


def _is_target(task_cgroup: str, target: str) -> bool:
    return same_cgroup(task_cgroup, target)


def extract(snapshot: Snapshot, window_sec: float = 1.0) -> Features:
    """从快照提取特征。

    :param window_sec: 两次采样间隔，用于把增量换算成速率。
    """
    window = max(1e-3, window_sec)
    target = snapshot.target_cgroup
    tasks = [t for t in snapshot.tasks if _is_target(t.cgroup, target)] if target else snapshot.tasks

    active = [t for t in tasks if t.cpu_pct >= 0.5]
    waking = [t for t in tasks if t.vcs_delta >= 1]
    wake = sum(t.vcs_delta for t in waking) / window
    invol = sum(t.ivcs_delta for t in waking) / window
    ctx = wake + invol
    delay = sum(t.run_delay_ms for t in waking)

    feats = Features(
        cpu_util=snapshot.cpu.util,
        iowait_ratio=snapshot.cpu.iowait,
        runnable=snapshot.sched.procs_running,
        blocked=snapshot.sched.procs_blocked,
        ctxt_rate=snapshot.sched.ctxt_rate,
        wake_rate=round(wake, 2),
        invol_ratio=round(invol / ctx, 3) if ctx else 0.0,
        run_delay_ms=round(delay / max(1, len(waking)), 3),
        threads=sum(t.threads for t in tasks),
        target_cpu_pct=round(sum(t.cpu_pct for t in tasks), 2),
        active_tasks=len(active),
    )
    return feats


def feature_summary(feats: Features) -> str:
    return (
        f"cpu={feats.cpu_util:.2f} iowait={feats.iowait_ratio:.2f} "
        f"wake/s={feats.wake_rate:.0f} invol={feats.invol_ratio:.2f} "
        f"run_delay={feats.run_delay_ms:.2f}ms tasks={feats.active_tasks}"
    )
