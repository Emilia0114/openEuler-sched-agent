"""把 Snapshot 变成可解释的分类特征（融合 /proc + 可选 eBPF/memory/network 指标）。"""

from __future__ import annotations

import os

from ..models import Features, Snapshot
from ..sensors.cgroup import same_cgroup

# 判定「目标 workload」时忽略的进程（Agent 自身、采集器与守护进程）
IGNORED_COMMS = {
    "schedagent",
    "bpftrace",
    "perf",
    "ps",
    "sshd",
    "scx_agent",
    "net_policy",
    "sec_policy",
    "sched_lat",
}


def _is_target(task_cgroup: str, target: str) -> bool:
    return same_cgroup(task_cgroup, target)


def extract(snapshot: Snapshot, window_sec: float = 1.0) -> Features:
    """从快照提取特征。

    :param window_sec: 两次采样间隔，用于把增量换算成速率。
    """
    window = max(1e-3, window_sec)
    target = snapshot.target_cgroup
    self_pid = os.getpid()
    tasks = [
        t
        for t in snapshot.tasks
        if t.pid != self_pid
        and t.comm not in IGNORED_COMMS
        and (not target or _is_target(t.cgroup, target))
    ]

    active = [t for t in tasks if t.cpu_pct >= 0.5]
    waking = [t for t in tasks if t.vcs_delta >= 1]
    wake = sum(t.vcs_delta for t in waking) / window
    invol = sum(t.ivcs_delta for t in waking) / window
    ctx = wake + invol
    delay = sum(t.run_delay_ms for t in waking)
    run_delay_ms = round(delay / max(1, len(waking)), 3)

    # eBPF sched_lat 内核级唤醒延迟指标（若已启用）
    ebpf_p99_ms = 0.0
    ebpf_wakeups = 0
    ebpf_sched = snapshot.meta.get("ebpf_sched") if snapshot.meta else None
    if isinstance(ebpf_sched, dict) and ebpf_sched.get("ok"):
        ebpf_p99_ms = round(float(ebpf_sched.get("p99_us", 0.0)) / 1000.0, 3)
        ebpf_wakeups = int(ebpf_sched.get("wakeups", 0))
        if ebpf_p99_ms > 0 and run_delay_ms == 0.0:
            run_delay_ms = ebpf_p99_ms

    # cgroup 内存压力指标（若已配置 mem_cgroup）
    mem_usage_ratio = 0.0
    mem_meta = snapshot.meta.get("memory") if snapshot.meta else None
    if isinstance(mem_meta, dict):
        limit = float(mem_meta.get("limit_bytes", 0) or 0)
        usage = float(mem_meta.get("usage_bytes", 0) or 0)
        if limit > 0 and limit < (1 << 50):
            mem_usage_ratio = round(min(1.0, usage / limit), 4)

    # eBPF cgroup_skb 网络热点端口（若已启用 net_policy hook）
    net_hot_port = 0
    net_hot_bytes = 0
    net_meta = snapshot.meta.get("network") if snapshot.meta else None
    if isinstance(net_meta, dict) and net_meta.get("ok"):
        ports = net_meta.get("ports") or []
        if ports:
            hottest = max(ports, key=lambda p: int(p.get("bytes", 0)))
            net_hot_port = int(hottest.get("port", 0))
            net_hot_bytes = int(hottest.get("bytes", 0))

    feats = Features(
        cpu_util=snapshot.cpu.util,
        iowait_ratio=snapshot.cpu.iowait,
        runnable=snapshot.sched.procs_running,
        blocked=snapshot.sched.procs_blocked,
        ctxt_rate=snapshot.sched.ctxt_rate,
        wake_rate=round(wake, 2),
        invol_ratio=round(invol / ctx, 3) if ctx else 0.0,
        run_delay_ms=run_delay_ms,
        threads=sum(t.threads for t in tasks),
        target_cpu_pct=round(sum(t.cpu_pct for t in tasks), 2),
        active_tasks=len(active),
        ebpf_p99_ms=ebpf_p99_ms,
        ebpf_wakeups=ebpf_wakeups,
        mem_usage_ratio=mem_usage_ratio,
        net_hot_port=net_hot_port,
        net_hot_bytes=net_hot_bytes,
    )
    return feats


def feature_summary(feats: Features) -> str:
    extra = ""
    if feats.ebpf_p99_ms > 0:
        extra += f" ebpf_p99={feats.ebpf_p99_ms:.2f}ms"
    if feats.net_hot_port > 0:
        extra += f" net_hot={feats.net_hot_port}({feats.net_hot_bytes}B)"
    if feats.mem_usage_ratio > 0:
        extra += f" mem={feats.mem_usage_ratio*100:.0f}%"
    return (
        f"cpu={feats.cpu_util:.2f} iowait={feats.iowait_ratio:.2f} "
        f"wake/s={feats.wake_rate:.0f} invol={feats.invol_ratio:.2f} "
        f"run_delay={feats.run_delay_ms:.2f}ms tasks={feats.active_tasks}{extra}"
    )
