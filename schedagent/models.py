"""领域数据模型：所有感知/决策/执行结果统一用可 JSON 序列化的 dataclass 表达。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


def _asdict(obj: Any) -> Any:
    if hasattr(obj, "__dataclass_fields__"):
        return {k: _asdict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, list):
        return [_asdict(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _asdict(v) for k, v in obj.items()}
    return obj


class Serializable:
    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass
class CpuStat(Serializable):
    """两次采样之间的 CPU 使用增量。"""

    util: float = 0.0            # 0~1，整体 CPU 利用率
    user: float = 0.0
    system: float = 0.0
    iowait: float = 0.0
    idle: float = 0.0
    steal: float = 0.0
    per_cpu: list[float] = field(default_factory=list)


@dataclass
class TaskInfo(Serializable):
    pid: int
    comm: str
    state: str
    nice: int
    threads: int
    cpu_pct: float = 0.0          # 该任务在采样区间内占单核百分比
    run_delay_ms: float = 0.0     # 采样区间内的平均等待时间（近似）
    vcs_delta: int = 0            # 主动上下文切换增量
    ivcs_delta: int = 0           # 被动上下文切换增量
    cgroup: str = ""
    rss_kb: int = 0


@dataclass
class CgroupInfo(Serializable):
    path: str
    version: int = 1
    cpu_pct: float = 0.0
    shares: Optional[int] = None
    weight: Optional[int] = None
    quota_us: Optional[int] = None
    period_us: Optional[int] = None
    cpuset: str = ""
    pids: int = 0
    memory_kb: int = 0


@dataclass
class SchedStat(Serializable):
    ctxt_rate: float = 0.0        # 系统每秒上下文切换次数
    procs_running: int = 0
    procs_blocked: int = 0
    loadavg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    run_delay_ms: float = 0.0     # 系统级平均运行队列等待（近似）


@dataclass
class ScxState(Serializable):
    supported: bool = False
    state: str = "disabled"            # disabled / enabled / enabling / ...
    path: str = ""
    scheduler: str = ""
    events: dict[str, int] = field(default_factory=dict)
    kernel: str = ""


@dataclass
class Snapshot(Serializable):
    """一次完整的工作负载/系统感知快照。"""

    ts: float = 0.0
    cpu: CpuStat = field(default_factory=CpuStat)
    sched: SchedStat = field(default_factory=SchedStat)
    cgroups: list[CgroupInfo] = field(default_factory=list)
    tasks: list[TaskInfo] = field(default_factory=list)
    scx: ScxState = field(default_factory=ScxState)
    target_cgroup: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Features(Serializable):
    """从 Snapshot 提取的分类特征，全部为可解释的标量。"""

    cpu_util: float = 0.0
    iowait_ratio: float = 0.0
    runnable: int = 0
    blocked: int = 0
    ctxt_rate: float = 0.0
    wake_rate: float = 0.0           # 目标 workload 每秒主动唤醒次数
    invol_ratio: float = 0.0         # 被动切换占比
    run_delay_ms: float = 0.0
    threads: int = 0
    target_cpu_pct: float = 0.0
    active_tasks: int = 0
    ebpf_p99_ms: float = 0.0
    ebpf_wakeups: int = 0
    mem_usage_ratio: float = 0.0
    net_hot_port: int = 0
    net_hot_bytes: int = 0


@dataclass
class Classification(Serializable):
    label: str
    confidence: float
    reason: str
    features: Features = field(default_factory=Features)


@dataclass
class Profile(Serializable):
    name: str
    description: str = ""
    scheduler: str = "none"          # scx 调度器可执行名，none 表示不启用 scx
    args: list[str] = field(default_factory=list)
    cgroup_shares: Optional[int] = None
    cgroup_cpuset: str = ""
    task_nice: Optional[int] = None
    task_affinity: str = ""
    task_comm: str = ""              # 只对 comm 前缀匹配的任务生效（如 latprobe）
    net_action: str = ""             # 可选多资源策略：monitor / drop / throttle
    net_port: int = 0
    net_rate_bps: int = 0
    mem_limit_mb: Optional[int] = None
    io_device: str = ""
    io_write_bps: int = 0
    applies_to: list[str] = field(default_factory=list)


@dataclass
class Decision(Serializable):
    profile: Profile
    classification: Classification
    reason: str = ""


@dataclass
class ApplyResult(Serializable):
    ok: bool
    scheduler: str = "none"
    details: dict[str, Any] = field(default_factory=dict)
    error: str = ""


@dataclass
class Measurement(Serializable):
    label: str
    snapshot: Snapshot = field(default_factory=Snapshot)
    features: Features = field(default_factory=Features)
    bench: dict[str, Any] = field(default_factory=dict)
    duration_sec: float = 0.0


@dataclass
class LoopRecord(Serializable):
    iteration: int
    classification: Classification
    applied: ApplyResult
    before: Measurement
    after: Measurement
    score_before: float = 0.0
    score_after: float = 0.0
    kept: bool = False
    note: str = ""
