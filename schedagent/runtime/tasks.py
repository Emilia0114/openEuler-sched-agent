"""任务级控制：nice、CPU 亲和性、调度策略。"""

from __future__ import annotations

import os
import signal
from typing import Iterable, Optional

from ..util import run


def set_nice(pid: int, nice: int) -> bool:
    try:
        os.setpriority(os.PRIO_PROCESS, pid, nice)
        return True
    except OSError:
        return False


def get_nice(pid: int) -> Optional[int]:
    try:
        return os.getpriority(os.PRIO_PROCESS, pid)
    except OSError:
        return None


def set_affinity(pid: int, cpus: str) -> bool:
    """cpus 形如 "0-1" 或 "0,2"。"""
    selected: set[int] = set()
    for part in cpus.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            selected.update(range(int(lo), int(hi) + 1))
        else:
            selected.add(int(part))
    if not selected:
        return False
    try:
        os.sched_setaffinity(pid, selected)
        return True
    except (OSError, AttributeError):
        return False


def get_affinity(pid: int) -> str:
    try:
        cpus = sorted(os.sched_getaffinity(pid))
    except (OSError, AttributeError):
        return ""
    return ",".join(str(c) for c in cpus)


def set_policy(pid: int, policy: str, priority: int = 0) -> bool:
    """policy ∈ {other, batch, idle, fifo, rr}；fifo/rr 需要 root 与 priority。"""
    mapping = {
        "other": (0, os.SCHED_OTHER),
        "batch": (0, getattr(os, "SCHED_BATCH", os.SCHED_OTHER)),
        "idle": (0, getattr(os, "SCHED_IDLE", os.SCHED_OTHER)),
        "fifo": (priority, os.SCHED_FIFO),
        "rr": (priority, os.SCHED_RR),
    }
    if policy not in mapping:
        return False
    param = mapping[policy]
    try:
        os.sched_setscheduler(pid, param[1], os.sched_param(param[0]))
        return True
    except (OSError, AttributeError):
        return False


def signal_task(pid: int, sig: int = signal.SIGTERM) -> bool:
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def pids_of_cgroup(tasks: Iterable) -> list[int]:
    return [t.pid for t in tasks]
