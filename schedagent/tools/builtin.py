"""内置 Tools：感知、分类、scx 控制、cgroup/任务调整、基准运行。"""

from __future__ import annotations

import os
from typing import Any, Dict

from ..bench.runner import BENCHES, run_bench
from ..config import load_config
from ..models import Profile
from ..policy.apply import Applier
from ..policy.profiles import load_profiles
from ..policy.router import Router
from ..runtime import tasks as task_ops
from ..runtime.scx import ScxController
from ..sensors.cgroup import Cgroup
from ..sensors.collector import Collector
from ..util import cpu_total
from ..workload.classifier import Classifier
from ..workload.features import extract, feature_summary
from .base import registry, tool

_EMPTY = {"type": "object", "properties": {}}


# ------------------------------------------------------------------ 系统
@tool(
    "system.status",
    "查看运行环境：内核版本、sched_ext 支持、cgroup 版本、scx 调度器可用性",
    category="system",
    parameters=_EMPTY,
)
def system_status(_: Dict[str, Any]) -> Dict[str, Any]:
    scx = ScxController()
    state = scx.state()
    return {
        "kernel": os.uname().release,
        "cpus": cpu_total(),
        "sched_ext": {
            "supported": state.supported,
            "path": state.path,
            "state": state.state,
            "events": state.events,
        },
        "scx_schedulers": scx.list_schedulers(),
        "tools": len(registry),
    }


@tool(
    "sensor.snapshot",
    "采集一次系统与目标 cgroup 的完整快照",
    category="sensor",
    parameters={
        "type": "object",
        "properties": {
            "target_cgroup": {"type": "string", "description": "目标 cgroup 路径，可选"},
        },
    },
)
def sensor_snapshot(args: Dict[str, Any]) -> Dict[str, Any]:
    collector = Collector(args.get("target_cgroup", ""))
    snap = collector.snapshot()
    return {"snapshot": snap.to_dict()}


@tool(
    "workload.classify",
    "对目标 workload 进行分类（idle/io_bound/latency_sensitive/throughput_bound/mixed）",
    category="workload",
    parameters={
        "type": "object",
        "properties": {"target_cgroup": {"type": "string", "description": "目标 cgroup 路径"}},
    },
)
def workload_classify(args: Dict[str, Any]) -> Dict[str, Any]:
    collector = Collector(args.get("target_cgroup", ""))
    collector.snapshot()
    import time

    time.sleep(1.0)
    snap = collector.snapshot()
    feats = extract(snap, 1.0)
    cls = Classifier().classify(feats)
    return {
        "label": cls.label,
        "confidence": cls.confidence,
        "reason": cls.reason,
        "features": feats.to_dict(),
        "summary": feature_summary(feats),
    }


# ------------------------------------------------------------------ scx
@tool("scx.status", "查看 sched_ext 当前状态与计数", category="scx", parameters=_EMPTY)
def scx_status(_: Dict[str, Any]) -> Dict[str, Any]:
    return ScxController().state().to_dict()


@tool("scx.list", "列出可用的 scx 调度器可执行文件", category="scx", parameters=_EMPTY)
def scx_list(_: Dict[str, Any]) -> Dict[str, Any]:
    ctl = ScxController()
    return {"supported": ctl.supported(), "schedulers": ctl.list_schedulers()}


@tool(
    "scx.load",
    "加载指定 scx 调度器（需要 sched_ext 内核支持）",
    category="scx",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "调度器名称，如 scx_agent"},
            "args": {"type": "array", "items": {"type": "string"}, "description": "额外参数"},
        },
        "required": ["name"],
    },
)
def scx_load(args: Dict[str, Any]) -> Dict[str, Any]:
    res = ScxController().load(args["name"], args.get("args") or [])
    return res.to_dict()


@tool("scx.unload", "卸载当前 scx 调度器", category="scx", requires_root=True, parameters=_EMPTY)
def scx_unload(_: Dict[str, Any]) -> Dict[str, Any]:
    return ScxController().unload().to_dict()


# ------------------------------------------------------------------ cgroup
@tool(
    "cgroup.info",
    "查看 cgroup 的 CPU 权重/配额/cpuset 等信息",
    category="cgroup",
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string", "description": "cgroup 路径"}},
        "required": ["path"],
    },
)
def cgroup_info(args: Dict[str, Any]) -> Dict[str, Any]:
    return {"cgroup": Cgroup().info(args["path"]).to_dict()}


@tool(
    "cgroup.set_shares",
    "设置 cgroup 的 CPU 权重（v1: cpu.shares / v2: cpu.weight）",
    category="cgroup",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "shares": {"type": "integer", "minimum": 2, "maximum": 262144},
        },
        "required": ["path", "shares"],
    },
)
def cgroup_set_shares(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = Cgroup().set_shares(args["path"], int(args["shares"]))
    return {"ok": ok, "path": args["path"], "shares": args["shares"]}


@tool(
    "cgroup.set_cpuset",
    "设置 cgroup 允许运行的 CPU 列表（如 '0-1'）",
    category="cgroup",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}, "cpus": {"type": "string"}},
        "required": ["path", "cpus"],
    },
)
def cgroup_set_cpuset(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = Cgroup().set_cpuset(args["path"], args["cpus"])
    return {"ok": ok, "path": args["path"], "cpus": args["cpus"]}


# ------------------------------------------------------------------ 任务
@tool(
    "task.set_nice",
    "调整进程 nice 值（需要 root 才能降低 nice）",
    category="task",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {"pid": {"type": "integer"}, "nice": {"type": "integer", "minimum": -20, "maximum": 19}},
        "required": ["pid", "nice"],
    },
)
def task_set_nice(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = task_ops.set_nice(int(args["pid"]), int(args["nice"]))
    return {"ok": ok, "pid": args["pid"], "nice": args["nice"]}


@tool(
    "task.set_affinity",
    "设置进程 CPU 亲和性（如 '0-1'）",
    category="task",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {"pid": {"type": "integer"}, "cpus": {"type": "string"}},
        "required": ["pid", "cpus"],
    },
)
def task_set_affinity(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = task_ops.set_affinity(int(args["pid"]), args["cpus"])
    return {"ok": ok, "pid": args["pid"], "cpus": args["cpus"]}


def _load_default_profiles():
    path = "configs/agent.toml"
    cfg = load_config(path if os.path.isfile(path) else None)
    return load_profiles(cfg.profiles)


# ------------------------------------------------------------------ profile
@tool("profile.list", "列出所有可用策略档案", category="policy", parameters=_EMPTY)
def profile_list(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"profiles": {k: v.to_dict() for k, v in _load_default_profiles().items()}}


@tool(
    "profile.apply",
    "应用某个策略档案（可能加载 scx 调度器或调整 cgroup）",
    category="policy",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {"name": {"type": "string"}, "target_cgroup": {"type": "string"}},
        "required": ["name"],
    },
)
def profile_apply(args: Dict[str, Any]) -> Dict[str, Any]:
    profiles = _load_default_profiles()
    profile = profiles.get(args["name"])
    if profile is None:
        return {"ok": False, "error": f"未知 profile: {args['name']}"}
    applier = Applier(ScxController(), args.get("target_cgroup", ""))
    return applier.apply(profile).to_dict()


# ------------------------------------------------------------------ eBPF 感知与决策脑
@tool(
    "ebpf.sched_lat",
    "读取 eBPF sched_lat 内核级唤醒延迟直方图（avg/p50/p90/p99/max，微秒）",
    category="sensor",
    parameters=_EMPTY,
)
def ebpf_sched_lat(_: Dict[str, Any]) -> Dict[str, Any]:
    from ..sensors.ebpf import EbpfSchedSensor

    return EbpfSchedSensor().stats()


@tool(
    "planner.explain",
    "查看决策脑（rule/bandit/llm）当前路由表或已学到的策略收益统计",
    category="policy",
    parameters={
        "type": "object",
        "properties": {
            "planner": {"type": "string", "enum": ["rule", "bandit", "llm"]},
            "state_path": {"type": "string"},
        },
    },
)
def planner_explain(args: Dict[str, Any]) -> Dict[str, Any]:
    from ..brain.planner import create_planner

    cfg = load_config("configs/agent.toml" if os.path.isfile("configs/agent.toml") else None)
    kind = args.get("planner") or cfg.planner
    state_path = args.get("state_path") or cfg.bandit_state_path
    planner = create_planner(kind, Router(_load_default_profiles(), cfg.routing), Classifier(), bandit_state_path=state_path)
    return planner.explain()


# ------------------------------------------------------------------ 基准
@tool(
    "bench.run",
    "运行内置基准 workload 并返回统计结果",
    category="bench",
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "enum": sorted(BENCHES)},
            "duration": {"type": "number", "minimum": 1, "maximum": 600},
            "workers": {"type": "integer", "minimum": 1},
            "period_ms": {"type": "number"},
            "hogs": {"type": "integer"},
        },
        "required": ["name"],
    },
)
def bench_run(args: Dict[str, Any]) -> Dict[str, Any]:
    result = run_bench(
        args["name"],
        float(args.get("duration", 10.0)),
        period_ms=float(args.get("period_ms", 10.0)),
        workers=int(args.get("workers", 1)),
        hogs=int(args.get("hogs", 0)),
    )
    return {"bench": result}


def register_all() -> None:
    """导入本模块即完成注册；保留函数用于显式调用。"""
    return None
