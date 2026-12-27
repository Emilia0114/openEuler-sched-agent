"""cgroup 感知与控制，同时兼容 cgroup v1（openEuler 默认混合模式）与 v2。"""

from __future__ import annotations

import os
from typing import Optional

from ..models import CgroupInfo
from ..util import parse_key_value, read_text, now, write_text

CG_ROOT = "/sys/fs/cgroup"


def cgroup_version() -> int:
    return 2 if os.path.exists(os.path.join(CG_ROOT, "cgroup.controllers")) else 1


def controller_dir(controller: str) -> Optional[str]:
    """在 v1 混合挂载中找到包含指定 controller 的目录。"""
    try:
        for name in os.listdir(CG_ROOT):
            if controller in name.split(","):
                path = os.path.join(CG_ROOT, name)
                if os.path.isdir(path):
                    return path
    except OSError:
        return None
    return None


def resolve_cgroup(path: str) -> str:
    """把用户给定的 cgroup 路径解析为绝对目录。

    支持三种写法：
      * 绝对路径（/sys/fs/cgroup/...）
      * 以 "/" 开头的 cgroup 相对路径（v2 语义）
      * 名字，如 "schedagent_demo"（在 cpu controller 下查找）
    """
    if os.path.isabs(path) and os.path.isdir(path):
        return path
    if path.startswith("/"):
        candidate = os.path.join(CG_ROOT, path.lstrip("/"))
        if os.path.isdir(candidate):
            return candidate
    for base in filter(None, [controller_dir("cpu"), controller_dir("cpuacct"), CG_ROOT]):
        candidate = os.path.join(base, path.lstrip("/"))
        if os.path.isdir(candidate):
            return candidate
    return path


def cgroup_key(path: str) -> str:
    """把任意 cgroup 写法归一化为真实路径，用于比较（处理 v1 下的符号链接）。"""
    if not path:
        return ""
    return os.path.realpath(resolve_cgroup(path))


def same_cgroup(task_cgroup: str, target: str) -> bool:
    """判断任务是否属于目标 cgroup（含子 cgroup）。"""
    if not target:
        return True
    if not task_cgroup:
        return False
    task_key = cgroup_key(task_cgroup)
    target_key = os.path.realpath(target)
    return task_key == target_key or task_key.startswith(target_key + os.sep)


class Cgroup:
    """cgroup 采样与参数设置的薄封装。"""

    def __init__(self) -> None:
        self.version = cgroup_version()
        self._usage_prev: dict[str, tuple[float, float]] = {}

    # ------------------------------------------------------------ 采样
    def _usage_usec(self, path: str) -> float:
        stat = read_text(os.path.join(path, "cpu.stat"))
        for line in stat.splitlines():
            key, _, value = line.partition(" ")
            if key in ("usage_usec",):
                return float(value)
        usage = read_text(os.path.join(path, "cpuacct.usage")).strip()
        return float(usage) / 1000.0 if usage else 0.0

    def cpu_pct(self, path: str) -> float:
        usage = self._usage_usec(path)
        ts = now()
        prev = self._usage_prev.get(path)
        self._usage_prev[path] = (usage, ts)
        if not prev:
            return 0.0
        dt = ts - prev[1]
        if dt <= 0:
            return 0.0
        pct = (usage - prev[0]) / 1e6 / dt * 100.0
        return round(max(0.0, pct), 2)

    def info(self, path: str) -> CgroupInfo:
        raw = resolve_cgroup(path)
        info = CgroupInfo(path=raw, version=self.version)
        info.cpu_pct = self.cpu_pct(raw)
        if self.version == 2:
            weight = read_text(os.path.join(raw, "cpu.weight")).strip()
            info.weight = int(weight) if weight else None
            cpu_max = read_text(os.path.join(raw, "cpu.max")).split()
            if len(cpu_max) == 2 and cpu_max[0] != "max":
                info.quota_us = int(cpu_max[0])
                info.period_us = int(cpu_max[1])
        else:
            shares = read_text(os.path.join(raw, "cpu.shares")).strip()
            info.shares = int(shares) if shares else None
            quota = read_text(os.path.join(raw, "cpu.cfs_quota_us")).strip()
            period = read_text(os.path.join(raw, "cpu.cfs_period_us")).strip()
            if quota and quota != "-1":
                info.quota_us = int(quota)
                info.period_us = int(period) if period else None
        info.cpuset = read_text(os.path.join(raw, "cpuset.cpus")).strip()
        pids = read_text(os.path.join(raw, "pids.current")).strip()
        info.pids = int(pids) if pids else 0
        for name in ("memory.current", "memory.usage_in_bytes"):
            value = read_text(os.path.join(raw, name)).strip()
            if value:
                info.memory_kb = int(value) // 1024
                break
        return info

    # ------------------------------------------------------------ 控制
    def set_shares(self, path: str, shares: int) -> bool:
        raw = resolve_cgroup(path)
        if self.version == 2:
            # v2 权重范围 1..10000，把 v1 的 shares(2..262144) 线性映射到 v2
            weight = max(1, min(10000, int(shares * 10000 / 262144)))
            return write_text(os.path.join(raw, "cpu.weight"), weight)
        return write_text(os.path.join(raw, "cpu.shares"), shares)

    def set_cpuset(self, path: str, cpus: str) -> bool:
        if not cpus:
            return False
        raw = resolve_cgroup(path)
        return write_text(os.path.join(raw, "cpuset.cpus"), cpus)

    def set_quota(self, path: str, quota_us: int, period_us: int = 100000) -> bool:
        raw = resolve_cgroup(path)
        if self.version == 2:
            return write_text(os.path.join(raw, "cpu.max"), f"{quota_us} {period_us}")
        ok = write_text(os.path.join(raw, "cpu.cfs_period_us"), period_us)
        return write_text(os.path.join(raw, "cpu.cfs_quota_us"), quota_us) and ok

    def list_groups(self, base: str = "") -> list[str]:
        root = controller_dir("cpu") if self.version == 1 else CG_ROOT
        root = root or CG_ROOT
        target = resolve_cgroup(base) if base else root
        groups: list[str] = []
        try:
            for name in sorted(os.listdir(target)):
                path = os.path.join(target, name)
                if os.path.isdir(path) and (os.path.exists(os.path.join(path, "cpu.stat")) or self.version == 2):
                    groups.append(path)
        except OSError:
            return []
        return groups

    # ------------------------------------------------------------ 内存/IO 资源控制（拓展）
    def set_memory_limit(self, path: str, limit_bytes: int, soft_bytes: int | None = None) -> bool:
        """cgroup v1: memory.limit_in_bytes / memory.soft_limit_in_bytes；v2: memory.max/high。"""
        raw = resolve_cgroup(path)
        if self.version == 2:
            ok = write_text(os.path.join(raw, "memory.max"), str(limit_bytes) if limit_bytes > 0 else "max")
            if soft_bytes is not None:
                ok = write_text(os.path.join(raw, "memory.high"), str(soft_bytes)) and ok
            return ok
        ok = write_text(os.path.join(raw, "memory.limit_in_bytes"), limit_bytes if limit_bytes > 0 else -1)
        if soft_bytes is not None:
            ok = write_text(os.path.join(raw, "memory.soft_limit_in_bytes"), soft_bytes) and ok
        return ok

    def memory_stats(self, path: str) -> dict:
        raw = resolve_cgroup(path)
        if self.version == 2:
            usage = read_text(os.path.join(raw, "memory.current")).strip()
            peak = read_text(os.path.join(raw, "memory.peak")).strip()
            events = parse_key_value(read_text(os.path.join(raw, "memory.events")))
            return {
                "version": 2,
                "usage_bytes": int(usage) if usage else 0,
                "peak_bytes": int(peak) if peak else 0,
                "oom": int(events.get("oom", 0)),
                "oom_kill": int(events.get("oom_kill", 0)),
                "high": int(events.get("high", 0)),
            }
        def _int(name: str) -> int:
            value = read_text(os.path.join(raw, name)).strip()
            return int(value) if value else 0

        limit = _int("memory.limit_in_bytes")
        return {
            "version": 1,
            "usage_bytes": _int("memory.usage_in_bytes"),
            "peak_bytes": _int("memory.max_usage_in_bytes"),
            "limit_bytes": limit,
            "failcnt": _int("memory.failcnt"),
        }

    def set_io_throttle(self, path: str, device: str, read_bps: int = 0, write_bps: int = 0) -> bool:
        """cgroup v1: blkio.throttle.read_bps_device/write_bps_device，device 形如 253:0。"""
        raw = resolve_cgroup(path)
        ok = True
        if self.version == 2:
            # v2 使用 io.max: "<dev> rbps=<n|max> wbps=<n|max>"
            rbps = str(read_bps) if read_bps else "max"
            wbps = str(write_bps) if write_bps else "max"
            return write_text(os.path.join(raw, "io.max"), f"{device} rbps={rbps} wbps={wbps}")
        if read_bps:
            ok = write_text(os.path.join(raw, "blkio.throttle.read_bps_device"), f"{device} {read_bps}") and ok
        if write_bps:
            ok = write_text(os.path.join(raw, "blkio.throttle.write_bps_device"), f"{device} {write_bps}") and ok
        if not read_bps and not write_bps:
            # 清除限速：写 "<dev> 0"（写空串会被内核拒绝并保持原限速）
            write_text(os.path.join(raw, "blkio.throttle.read_bps_device"), f"{device} 0")
            write_text(os.path.join(raw, "blkio.throttle.write_bps_device"), f"{device} 0")
        return ok

    def io_stats(self, path: str) -> dict:
        raw = resolve_cgroup(path)
        text = read_text(os.path.join(raw, "blkio.throttle.io_service_bytes"))
        if not text:
            text = read_text(os.path.join(raw, "io.stat"))
        total = 0
        for line in text.splitlines():
            parts = line.split()
            if not parts or not parts[0][0].isdigit():
                continue
            if any("=" in p for p in parts[1:]):
                # cgroup v2 io.stat: "253:0 rbytes=123 wbytes=456 rios=1 wios=2"
                for token in parts[1:]:
                    k, sep, v = token.partition("=")
                    if sep and k in ("rbytes", "wbytes") and v.isdigit():
                        total += int(v)
            elif len(parts) >= 3:
                try:
                    total += int(parts[2])
                except (ValueError, IndexError):
                    continue
        return {"bytes": total, "raw": text[-400:]}

    def set_pids_max(self, path: str, max_pids: int) -> bool:
        raw = resolve_cgroup(path)
        name = "pids.max" if self.version == 2 else "pids.max"
        return write_text(os.path.join(raw, name), max_pids if max_pids > 0 else "max")