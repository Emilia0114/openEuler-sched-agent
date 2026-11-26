"""策略档案（Profile）：Agent 可选择的「专家调度策略」。

每个 profile 描述：
  * 使用哪个 scx 调度器、传什么参数（slice/boost 等）
  * 可选地调整目标 cgroup 的权重/cpuset
  * 可选地调整目标任务的 nice/亲和性

profile 全部可以被 configs/agent.toml 覆盖，方便评审现场调参。
"""

from __future__ import annotations

from typing import Any, Dict

from ..models import Profile


def default_profiles() -> Dict[str, Profile]:
    profiles: Dict[str, Profile] = {
        "baseline": Profile(
            name="baseline",
            description="不启用 sched_ext，保持内核默认调度（对照基线）",
            scheduler="none",
            applies_to=["idle", "mixed"],
        ),
        "latency": Profile(
            name="latency",
            description="scx_agent：短 slice + 提升延迟探针权重，降低唤醒延迟",
            scheduler="scx_agent",
            args=["--slice-us", "800", "--boost"],
            task_nice=-10,
            task_comm="latprobe",
            applies_to=["latency_sensitive"],
        ),
        "throughput": Profile(
            name="throughput",
            description="scx_agent：长 slice，减少上下文切换，提升吞吐",
            scheduler="scx_agent",
            args=["--slice-us", "6000"],
            applies_to=["throughput_bound"],
        ),
        "io": Profile(
            name="io",
            description="scx_agent：中等 slice，减少 IO 任务被计算任务挤压",
            scheduler="scx_agent",
            args=["--slice-us", "2000"],
            cgroup_shares=1024,
            applies_to=["io_bound"],
        ),
        "balanced": Profile(
            name="balanced",
            description="scx_agent：均衡 slice，兼顾延迟与吞吐",
            scheduler="scx_agent",
            args=["--slice-us", "3000"],
            applies_to=["mixed"],
        ),
        # ---------------- 无 sched_ext 内核时的降级策略 ----------------
        "latency_fallback": Profile(
            name="latency_fallback",
            description="降级：提升延迟探针 nice，压低后台任务优先级",
            scheduler="none",
            task_nice=-10,
            task_comm="latprobe",
            applies_to=["latency_sensitive"],
        ),
        "throughput_fallback": Profile(
            name="throughput_fallback",
            description="降级：保持默认 nice，不做额外干预",
            scheduler="none",
            applies_to=["throughput_bound"],
        ),
        "io_fallback": Profile(
            name="io_fallback",
            description="降级：提高 cgroup CPU 权重，缓解 IO 任务被挤压",
            scheduler="none",
            cgroup_shares=2048,
            applies_to=["io_bound"],
        ),
    }
    return profiles


def load_profiles(overrides: Dict[str, Dict[str, Any]]) -> Dict[str, Profile]:
    profiles = default_profiles()
    for name, raw in overrides.items():
        if name in profiles:
            base = profiles[name]
            merged = Profile(
                name=name,
                description=raw.get("description", base.description),
                scheduler=raw.get("scheduler", base.scheduler),
                args=list(raw.get("args", base.args)),
                cgroup_shares=raw.get("cgroup_shares", base.cgroup_shares),
                cgroup_cpuset=raw.get("cgroup_cpuset", base.cgroup_cpuset),
                task_nice=raw.get("task_nice", base.task_nice),
                task_affinity=raw.get("task_affinity", base.task_affinity),
                task_comm=raw.get("task_comm", base.task_comm),
                applies_to=list(raw.get("applies_to", base.applies_to)),
            )
            profiles[name] = merged
        else:
            profiles[name] = Profile(
                name=name,
                description=raw.get("description", ""),
                scheduler=raw.get("scheduler", "none"),
                args=list(raw.get("args", [])),
                cgroup_shares=raw.get("cgroup_shares"),
                cgroup_cpuset=raw.get("cgroup_cpuset", ""),
                task_nice=raw.get("task_nice"),
                task_affinity=raw.get("task_affinity", ""),
                task_comm=raw.get("task_comm", ""),
                applies_to=list(raw.get("applies_to", [])),
            )
    return profiles
