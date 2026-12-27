"""命令行入口：schedagent status / snapshot / classify / scx / tools / run ..."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any

from . import __version__
from .bench.runner import BENCHES, run_bench
from .config import load_config, resolve_path
from .log import setup_logging
from .loop.controller import AdaptiveLoop
from .policy.profiles import load_profiles
from .runtime import tasks as task_ops
from .runtime.scx import ScxController
from .sensors.collector import Collector
from .tools import registry
from .tools.base import invoke
from .tools.skills import load_skills, run_skill
from .workload.classifier import Classifier
from .workload.features import extract, feature_summary


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _collect(cgroup: str = "") -> dict[str, Any]:
    collector = Collector(cgroup)
    snap = collector.snapshot()
    return {"snapshot": snap.to_dict()}


# ------------------------------------------------------------------ 命令
def cmd_status(_args: argparse.Namespace) -> int:
    _print(invoke("system.status"))
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    collector = Collector(args.cgroup)
    snap = collector.snapshot()
    data = snap.to_dict()
    data["tasks"] = data["tasks"][: args.top]
    _print(data)
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    collector = Collector(args.cgroup)
    collector.snapshot()
    import time

    time.sleep(max(1.0, args.window))
    snap = collector.snapshot()
    feats = extract(snap, args.window)
    cls = Classifier().classify(feats)
    _print(
        {
            "label": cls.label,
            "confidence": cls.confidence,
            "reason": cls.reason,
            "summary": feature_summary(feats),
            "features": feats.to_dict(),
            "scx": snap.scx.to_dict(),
        }
    )
    return 0


def cmd_scx(args: argparse.Namespace) -> int:
    ctl = ScxController(args.bin_dir)
    if args.action == "status":
        _print(ctl.state().to_dict())
    elif args.action == "list":
        _print({"supported": ctl.supported(), "schedulers": ctl.list_schedulers()})
    elif args.action == "load":
        res = ctl.load(args.name, args.extra)
        _print(res.to_dict())
        return 0 if res.ok else 1
    elif args.action == "unload":
        res = ctl.unload()
        _print(res.to_dict())
        return 0 if res.ok else 1
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    if args.action == "list":
        _print({"count": len(registry), "tools": registry.schemas()})
    else:
        payload = json.loads(args.args) if args.args else {}
        _print(invoke(args.name, payload))
    return 0


def cmd_profiles(_args: argparse.Namespace) -> int:
    cfg = load_config()
    profiles = load_profiles(cfg.profiles)
    _print({name: p.to_dict() for name, p in profiles.items()})
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    result = run_bench(
        args.name,
        args.duration,
        period_ms=args.period_ms,
        workers=args.workers,
        hogs=args.hogs,
    )
    _print(result)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.cgroup:
        cfg.target_cgroup = args.cgroup
    if args.bench:
        cfg.bench = args.bench
    if args.duration:
        cfg.bench_duration_sec = args.duration
    if args.planner:
        cfg.planner = args.planner
    if args.keep:
        cfg.keep_best = True
    if args.dry_run:
        cfg.dry_run = True
    if args.ebpf:
        cfg.enable_ebpf = True
    cfg.log_dir = resolve_path(cfg.log_dir)
    setup_logging("INFO", os.path.join(cfg.log_dir, "agent.log"))

    loop = AdaptiveLoop(cfg)
    duration = cfg.bench_duration_sec if cfg.bench else cfg.window_sec
    records = loop.run(iterations=args.iterations, duration=duration)
    summary = [
        {
            "iteration": r.iteration,
            "planner": loop.planner.name,
            "class": r.classification.label,
            "profile": r.applied.details.get("profile", r.applied.scheduler),
            "scheduler": r.applied.scheduler,
            "applied_ok": r.applied.ok,
            "score_before": r.score_before,
            "score_after": r.score_after,
            "kept": r.kept,
            "note": r.note,
            "before": r.before.bench,
            "after": r.after.bench,
        }
        for r in records
    ]
    _print({"records": summary})
    return 0


def cmd_skill(args: argparse.Namespace) -> int:
    skills = load_skills(resolve_path(args.dir))
    if args.action == "list":
        _print({name: s.description for name, s in skills.items()})
        return 0
    skill = skills.get(args.name)
    if skill is None:
        print(f"未知 skill: {args.name}（可用: {sorted(skills)}）", file=sys.stderr)
        return 2
    params = {}
    for item in args.set or []:
        key, _, value = item.partition("=")
        params[key] = value
    _print({"skill": skill.name, "results": run_skill(skill, params, dry_run=args.dry_run)})
    return 0


def cmd_ebpf(args: argparse.Namespace) -> int:
    """eBPF 内核级唤醒延迟感知器（sched_lat）。"""
    from .sensors.ebpf import EbpfSchedSensor

    sensor = EbpfSchedSensor()
    sub = args.ebpf_action
    if sub == "start":
        res = sensor.ensure()
        _print(res)
        return 0 if res.get("ok") else 1
    if sub == "stats":
        res = sensor.stats()
        _print(res)
        return 0 if res.get("ok") else 1
    if sub == "reset":
        res = sensor.reset()
        _print(res)
        return 0 if res.get("ok") else 1
    if sub == "stop":
        _print(sensor.stop())
        return 0
    _print(sensor.status())
    return 0


def cmd_envcheck(_args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    release = os.uname().release
    add("os", "openEuler" in _os_release(), _os_release().strip())
    add("kernel", True, release)

    config_path = f"/boot/config-{release}"
    text = ""
    if os.path.exists(config_path):
        with open(config_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    if "CONFIG_SCHED_CLASS_EXT=y" in text:
        add("sched_ext", True, "CONFIG_SCHED_CLASS_EXT=y")
    else:
        add("sched_ext", False, "内核未启用 CONFIG_SCHED_CLASS_EXT")

    ctl = ScxController()
    add("sysfs", ctl.supported(), ctl.sysfs or "缺少 /sys/sched_ext")
    add("scx_schedulers", bool(ctl.list_schedulers()), f"{len(ctl.list_schedulers())} 个可用")
    add("cgroup", os.path.isdir("/sys/fs/cgroup"), "cgroup 已挂载")
    add("root", os.geteuid() == 0, "需要 root 才能加载 sched_ext/调整 nice")

    _print({"ok": all(c["ok"] for c in checks), "checks": checks})
    return 0 if all(c["ok"] for c in checks) else 1


def _os_release() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


# ------------------------------------------------------------------ 入口
def cmd_ext(args: argparse.Namespace) -> int:
    """拓展能力：eBPF 网络/安全 hook 与 cgroup 内存/IO 控制。"""
    from .extensions import hooks
    from .sensors.cgroup import Cgroup

    action = args.ext_action
    if action == "status":
        _print(hooks.extension_status())
        return 0

    if action == "net":
        hook = hooks.NetPolicyHook()
        sub = args.net_action
        if sub == "status":
            _print(hook.status())
        elif sub == "stats":
            _print(hook.stats())
        elif sub == "stop":
            _print(hook.stop())
        elif sub == "set":
            _print(hook.set_policy(args.cgroup, args.policy_action, args.port, args.rate_bps))
        return 0

    if action == "sec":
        hook = hooks.SecPolicyHook()
        sub = args.sec_action
        if sub == "status":
            _print(hook.status())
        elif sub == "stats":
            _print(hook.stats())
        elif sub == "stop":
            _print(hook.stop())
        elif sub == "set":
            _print(hook.set_policy(args.path, args.cgroup, not args.allow))
        return 0

    if action == "mem":
        cg = Cgroup()
        if args.mem_action == "stats":
            _print(cg.memory_stats(args.path))
        else:
            limit = int(args.limit_mb) * 1024 * 1024
            soft = int(args.soft_mb) * 1024 * 1024 if args.soft_mb else None
            _print({"ok": cg.set_memory_limit(args.path, limit, soft), "path": args.path})
        return 0

    if action == "io":
        cg = Cgroup()
        if args.io_action == "stats":
            _print(cg.io_stats(args.path))
        else:
            _print(
                {
                    "ok": cg.set_io_throttle(args.path, args.device, args.read_bps, args.write_bps),
                    "path": args.path,
                    "device": args.device,
                }
            )
        return 0

    if action == "demo":
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        scripts = [
            "scripts/test_net_hook.py",
            "scripts/test_sec_hook.py",
            "scripts/test_mem_control.py",
            "scripts/test_io_control.py",
            "scripts/ext_adaptive_demo.py",
        ]
        results = {}
        for script in scripts:
            full = os.path.join(root, script)
            proc = subprocess.run([sys.executable, full], capture_output=True, text=True, timeout=300)
            line = next((x[7:] for x in proc.stdout.splitlines() if x.startswith("RESULT ")), "")
            results[os.path.basename(script)] = {
                "rc": proc.returncode,
                "result": json.loads(line) if line else {},
            }
        _print(results)
        return 0 if all(v["rc"] == 0 for v in results.values()) else 1

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="schedagent", description="自适应资源管控 Agent")
    parser.add_argument("--version", action="version", version=f"schedagent {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="查看运行环境").set_defaults(func=cmd_status)
    sub.add_parser("env-check", help="环境自检（内核 sched_ext / scx / root）").set_defaults(func=cmd_envcheck)

    p = sub.add_parser("snapshot", help="采集一次快照")
    p.add_argument("--cgroup", default="")
    p.add_argument("--top", type=int, default=15)
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("classify", help="对目标 workload 分类")
    p.add_argument("--cgroup", default="")
    p.add_argument("--window", type=float, default=2.0)
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("scx", help="sched_ext/scx 控制")
    p.add_argument("--bin-dir", default="build/scx")
    ssub = p.add_subparsers(dest="action", required=True)
    ssub.add_parser("status").set_defaults(func=cmd_scx)
    ssub.add_parser("list").set_defaults(func=cmd_scx)
    load = ssub.add_parser("load")
    load.add_argument("name")
    load.add_argument("extra", nargs="*", help="传给调度器的参数")
    load.set_defaults(func=cmd_scx)
    ssub.add_parser("unload").set_defaults(func=cmd_scx)

    p = sub.add_parser("tools", help="Tool 接口")
    tsub = p.add_subparsers(dest="action", required=True)
    tsub.add_parser("list").set_defaults(func=cmd_tools)
    call = tsub.add_parser("call")
    call.add_argument("name")
    call.add_argument("--args", default="")
    call.set_defaults(func=cmd_tools)

    sub.add_parser("profiles", help="列出策略档案").set_defaults(func=cmd_profiles)

    p = sub.add_parser("bench", help="运行基准 workload")
    p.add_argument("name", choices=sorted(BENCHES))
    p.add_argument("--duration", type=float, default=20.0)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--period-ms", type=float, default=10.0)
    p.add_argument("--hogs", type=int, default=0)
    p.set_defaults(func=cmd_bench)

    p = sub.add_parser("run", help="运行自适应闭环")
    p.add_argument("--config", default="configs/agent.toml")
    p.add_argument("--cgroup", default="")
    p.add_argument("--bench", default="", choices=["", *sorted(BENCHES)])
    p.add_argument("--iterations", type=int, default=0, help="0 表示沿用配置文件 max_iterations")
    p.add_argument("--duration", type=float, default=0.0)
    p.add_argument("--planner", default="", choices=["", "rule", "bandit", "llm"])
    p.add_argument("--keep", action="store_true", help="策略有收益时保持生效，不在轮末卸载")
    p.add_argument("--dry-run", action="store_true", help="只感知与决策，不修改系统状态")
    p.add_argument("--ebpf", action="store_true", help="启用 eBPF sched_lat 唤醒延迟指标")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("ebpf", help="eBPF sched_lat 唤醒延迟感知器")
    ebsub = p.add_subparsers(dest="ebpf_action", required=True)
    ebsub.add_parser("status").set_defaults(func=cmd_ebpf)
    ebsub.add_parser("start").set_defaults(func=cmd_ebpf)
    ebsub.add_parser("stats").set_defaults(func=cmd_ebpf)
    ebsub.add_parser("reset").set_defaults(func=cmd_ebpf)
    ebsub.add_parser("stop").set_defaults(func=cmd_ebpf)

    p = sub.add_parser("skill", help="Skill 组合能力")
    add = p.add_subparsers(dest="action", required=True)
    add.add_parser("list").set_defaults(func=cmd_skill, dir="skills", name="", set=[], dry_run=False)
    run_p = add.add_parser("run")
    run_p.add_argument("name")
    run_p.add_argument("--set", action="append", default=[])
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--dir", default="skills")
    run_p.set_defaults(func=cmd_skill)

    p = sub.add_parser("ext", help="拓展能力：eBPF 网络/安全策略、cgroup 资源控制")
    esub = p.add_subparsers(dest="ext_action", required=True)
    esub.add_parser("status").set_defaults(func=cmd_ext)

    net = esub.add_parser("net")
    nsub = net.add_subparsers(dest="net_action", required=True)
    nsub.add_parser("status").set_defaults(func=cmd_ext, port=0, rate_bps=0)
    nsub.add_parser("stats").set_defaults(func=cmd_ext)
    nsub.add_parser("stop").set_defaults(func=cmd_ext)
    nset = nsub.add_parser("set")
    nset.add_argument("--cgroup", required=True)
    nset.add_argument("--action", dest="policy_action", choices=["monitor", "drop", "throttle"], required=True)
    nset.add_argument("--port", type=int, default=0)
    nset.add_argument("--rate-bps", type=int, default=0)
    nset.set_defaults(func=cmd_ext)

    sec = esub.add_parser("sec")
    ssub2 = sec.add_subparsers(dest="sec_action", required=True)
    ssub2.add_parser("status").set_defaults(func=cmd_ext)
    ssub2.add_parser("stats").set_defaults(func=cmd_ext)
    ssub2.add_parser("stop").set_defaults(func=cmd_ext)
    sset = ssub2.add_parser("set")
    sset.add_argument("--path", required=True)
    sset.add_argument("--cgroup", default="")
    group = sset.add_mutually_exclusive_group()
    group.add_argument("--deny", action="store_true", default=True)
    group.add_argument("--allow", action="store_true")
    sset.set_defaults(func=cmd_ext)

    mem = esub.add_parser("mem")
    msub = mem.add_subparsers(dest="mem_action", required=True)
    mstat = msub.add_parser("stats")
    mstat.add_argument("--path", required=True)
    mstat.set_defaults(func=cmd_ext)
    mset = msub.add_parser("set")
    mset.add_argument("--path", required=True)
    mset.add_argument("--limit-mb", type=int, required=True)
    mset.add_argument("--soft-mb", type=int, default=0)
    mset.set_defaults(func=cmd_ext)

    io = esub.add_parser("io")
    isub = io.add_subparsers(dest="io_action", required=True)
    istat = isub.add_parser("stats")
    istat.add_argument("--path", required=True)
    istat.set_defaults(func=cmd_ext)
    iset = isub.add_parser("set")
    iset.add_argument("--path", required=True)
    iset.add_argument("--device", required=True)
    iset.add_argument("--read-bps", type=int, default=0)
    iset.add_argument("--write-bps", type=int, default=0)
    iset.set_defaults(func=cmd_ext)

    esub.add_parser("demo").set_defaults(func=cmd_ext)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging("INFO")
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
