"""配置加载：TOML（标准库 tomllib，零第三方依赖）+ 内置默认值。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

try:  # Python >= 3.11
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None  # type: ignore[assignment]


@dataclass
class AgentConfig:
    # 感知与闭环
    target_cgroup: str = ""
    window_sec: float = 5.0
    interval_sec: float = 1.0
    max_iterations: int = 3
    improvement_threshold: float = 0.05
    settle_sec: float = 1.5
    keep_best: bool = False
    dry_run: bool = False
    # 决策脑
    planner: str = "rule"  # rule / bandit / llm
    bandit_state_path: str = "results/bandit_state.json"
    # 后端
    scx_bin_dir: str = "build/scx"
    allow_fallback: bool = True
    enable_ebpf: bool = False
    # 多资源联合管控 cgroup（可选）
    net_cgroup: str = ""
    mem_cgroup: str = ""
    io_cgroup: str = ""
    # 日志与结果
    log_dir: str = "results/logs"
    result_dir: str = "results"
    # 基准
    bench: str = ""
    bench_duration_sec: float = 20.0
    bench_hogs: int = 0        # latency/mixed 基准的后台压力进程数，0=自动(等于 CPU 数)
    bench_workers: int = 1
    # 其他
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    routing: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


DEFAULT_ROUTING = {
    "latency_sensitive": "latency",
    "throughput_bound": "throughput",
    "io_bound": "io",
    "mixed": "balanced",
    "idle": "baseline",
}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | None = None) -> AgentConfig:
    """从 TOML 文件加载配置；缺失字段使用默认值。"""
    cfg = AgentConfig()
    cfg.routing = dict(DEFAULT_ROUTING)
    if not path:
        return cfg
    if tomllib is None:
        raise RuntimeError("需要 Python 3.11+ 才能解析 TOML 配置")
    with open(path, "rb") as fh:
        data = tomllib.load(fh)

    agent = data.get("agent", {})
    for key in (
        "target_cgroup",
        "window_sec",
        "interval_sec",
        "max_iterations",
        "improvement_threshold",
        "settle_sec",
        "keep_best",
        "dry_run",
        "planner",
        "bandit_state_path",
        "scx_bin_dir",
        "allow_fallback",
        "enable_ebpf",
        "net_cgroup",
        "mem_cgroup",
        "io_cgroup",
        "log_dir",
        "result_dir",
        "bench",
        "bench_duration_sec",
        "bench_hogs",
        "bench_workers",
    ):
        if key in agent:
            setattr(cfg, key, agent[key])

    if "routing" in data:
        cfg.routing = _merge(cfg.routing, data["routing"])

    profiles: dict[str, dict[str, Any]] = {}
    for name, raw in data.get("profiles", {}).items():
        profiles[name] = dict(raw)
    cfg.profiles = profiles

    cfg.extra = {k: v for k, v in data.items() if k not in ("agent", "profiles", "routing")}
    return cfg


def resolve_path(path: str, base: str | None = None) -> str:
    """把相对路径解析为相对于仓库根目录的绝对路径。"""
    if os.path.isabs(path):
        return path
    root = base or os.environ.get("SCHEDAGENT_ROOT") or os.getcwd()
    return os.path.normpath(os.path.join(root, path))
