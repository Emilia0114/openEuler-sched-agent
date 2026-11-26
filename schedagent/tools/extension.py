"""拓展 Tool：eBPF 网络/安全策略 hook 与 cgroup 内存/IO 资源控制。"""

from __future__ import annotations

from typing import Any, Dict

from ..extensions.hooks import NetPolicyHook, SecPolicyHook, extension_status
from ..sensors.cgroup import Cgroup
from .base import tool

_EMPTY = {"type": "object", "properties": {}}


@tool("ext.status", "查看 eBPF 网络/安全 hook 的运行状态", category="extension", parameters=_EMPTY)
def ext_status(_: Dict[str, Any]) -> Dict[str, Any]:
    return extension_status()


# ------------------------------------------------------------------ 网络
@tool(
    "net.policy",
    "对目标 cgroup 下发 eBPF 网络策略：monitor 监控 / drop 丢弃 / throttle 限速（按端口）",
    category="network",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "cgroup": {"type": "string", "description": "目标 cgroup 路径（cgroup v2，如 /mnt/cgroup2/demo）"},
            "action": {"type": "string", "enum": ["monitor", "drop", "throttle"]},
            "port": {"type": "integer", "description": "目标端口，0 表示全部"},
            "rate_bps": {"type": "integer", "description": "throttle 时的限速（bit/s）"},
        },
        "required": ["cgroup", "action"],
    },
)
def net_policy(args: Dict[str, Any]) -> Dict[str, Any]:
    hook = NetPolicyHook()
    result = hook.set_policy(
        args["cgroup"],
        args["action"],
        int(args.get("port", 0)),
        int(args.get("rate_bps", 0)),
    )
    return {"policy": result}


@tool("net.stats", "读取 eBPF 网络 hook 的入/出向与按端口统计", category="network", parameters=_EMPTY)
def net_stats(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"stats": NetPolicyHook().stats()}


@tool("net.stop", "停止 eBPF 网络 hook", category="network", requires_root=True, parameters=_EMPTY)
def net_stop(_: Dict[str, Any]) -> Dict[str, Any]:
    return NetPolicyHook().stop()


# ------------------------------------------------------------------ 安全
@tool(
    "sec.policy",
    "下发 eBPF LSM 策略：拒绝（或恢复）指定 cgroup 执行某个可执行文件",
    category="security",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目标可执行文件路径"},
            "cgroup": {"type": "string", "description": "限定 cgroup 路径；空表示全局"},
            "deny": {"type": "boolean", "description": "true=拒绝执行，false=恢复"},
        },
        "required": ["path", "deny"],
    },
)
def sec_policy(args: Dict[str, Any]) -> Dict[str, Any]:
    hook = SecPolicyHook()
    result = hook.set_policy(args["path"], args.get("cgroup", ""), bool(args["deny"]))
    return {"policy": result}


@tool("sec.stats", "读取 eBPF LSM hook 的拦截计数", category="security", parameters=_EMPTY)
def sec_stats(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"stats": SecPolicyHook().stats()}


@tool("sec.stop", "停止 eBPF LSM hook", category="security", requires_root=True, parameters=_EMPTY)
def sec_stop(_: Dict[str, Any]) -> Dict[str, Any]:
    return SecPolicyHook().stop()


# ------------------------------------------------------------------ cgroup 资源
@tool(
    "cgroup.set_memory",
    "设置 cgroup 内存硬限制/软限制（MB）",
    category="cgroup",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "limit_mb": {"type": "integer", "description": "硬限制 MB，0 表示不限制"},
            "soft_mb": {"type": "integer", "description": "软限制 MB，可选"},
        },
        "required": ["path", "limit_mb"],
    },
)
def cgroup_set_memory(args: Dict[str, Any]) -> Dict[str, Any]:
    limit = int(args["limit_mb"]) * 1024 * 1024
    soft = int(args["soft_mb"]) * 1024 * 1024 if args.get("soft_mb") else None
    ok = Cgroup().set_memory_limit(args["path"], limit, soft)
    return {"ok": ok, "path": args["path"], "limit_mb": args["limit_mb"]}


@tool(
    "cgroup.memory_stats",
    "读取 cgroup 内存使用/峰值/OOM 计数",
    category="cgroup",
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    },
)
def cgroup_memory_stats(args: Dict[str, Any]) -> Dict[str, Any]:
    return {"stats": Cgroup().memory_stats(args["path"])}


@tool(
    "cgroup.set_io",
    "设置 cgroup 块设备 IO 限速（device 形如 253:2，单位 B/s）",
    category="cgroup",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "device": {"type": "string"},
            "read_bps": {"type": "integer"},
            "write_bps": {"type": "integer"},
        },
        "required": ["path", "device"],
    },
)
def cgroup_set_io(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = Cgroup().set_io_throttle(
        args["path"],
        args["device"],
        int(args.get("read_bps", 0)),
        int(args.get("write_bps", 0)),
    )
    return {"ok": ok, "path": args["path"], "device": args["device"]}


@tool(
    "cgroup.io_stats",
    "读取 cgroup 块设备 IO 统计",
    category="cgroup",
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    },
)
def cgroup_io_stats(args: Dict[str, Any]) -> Dict[str, Any]:
    return {"stats": Cgroup().io_stats(args["path"])}


@tool(
    "cgroup.set_pids",
    "设置 cgroup 的最大进程数",
    category="cgroup",
    requires_root=True,
    parameters={
        "type": "object",
        "properties": {"path": {"type": "string"}, "max_pids": {"type": "integer"}},
        "required": ["path", "max_pids"],
    },
)
def cgroup_set_pids(args: Dict[str, Any]) -> Dict[str, Any]:
    ok = Cgroup().set_pids_max(args["path"], int(args["max_pids"]))
    return {"ok": ok, "path": args["path"], "max_pids": args["max_pids"]}
