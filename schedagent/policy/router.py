"""策略路由：把 workload 分类结果映射到具体 profile。

路由表可配置；当内核不支持 sched_ext 时自动降级到 *_fallback profile，
保证在 stock openEuler 24.03 SP3 上也能跑出可验证的闭环（只是手段不同）。
"""

from __future__ import annotations

from typing import Dict

from ..models import Classification, Decision, Profile
from .profiles import load_profiles


class Router:
    def __init__(self, profiles: Dict[str, Profile] | None = None, routing: Dict[str, str] | None = None):
        self.profiles = profiles or load_profiles({})
        self.routing = routing or {
            "latency_sensitive": "latency",
            "throughput_bound": "throughput",
            "io_bound": "io",
            "mixed": "balanced",
            "idle": "baseline",
        }

    def pick(self, classification: Classification, scx_available: bool) -> Decision:
        target = self.routing.get(classification.label, "baseline")
        profile = self.profiles.get(target)

        if profile is None:
            profile = self.profiles["baseline"]
            return Decision(profile=profile, classification=classification, reason=f"未知 label={classification.label}，回退 baseline")

        if profile.scheduler not in ("none", "") and not scx_available:
            fallback_name = self.routing.get(classification.label + "_fallback", target + "_fallback")
            fallback = self.profiles.get(fallback_name)
            if fallback is not None:
                return Decision(
                    profile=fallback,
                    classification=classification,
                    reason=f"内核不支持 sched_ext，{target} -> {fallback_name}",
                )
            profile = self.profiles["baseline"]
            return Decision(profile=profile, classification=classification, reason="sched_ext 不可用，回退 baseline")

        return Decision(profile=profile, classification=classification, reason=f"{classification.label} -> {profile.name}")
