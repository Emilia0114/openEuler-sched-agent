"""通用工具函数：文件读取、数值统计、子进程封装。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import Any, Iterable, Sequence


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def read_int(path: str, default: int = 0) -> int:
    raw = read_text(path).strip()
    if not raw:
        return default
    try:
        return int(raw.split()[0])
    except (ValueError, IndexError):
        return default


def write_text(path: str, value: Any) -> bool:
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(value))
        return True
    except OSError:
        return False


def which(name: str) -> str | None:
    return shutil.which(name)


def run(
    argv: Sequence[str],
    *,
    timeout: float | None = 10.0,
    check: bool = False,
    stdin_data: str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """运行外部命令并捕获输出，恒不抛 CalledProcessError（除非 check=True）。"""
    proc_env = dict(os.environ)
    if env:
        proc_env.update(env)
    return subprocess.run(
        list(argv),
        input=stdin_data,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
        env=proc_env,
    )


def parse_key_value(text: str, sep: str = ":") -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if sep not in line:
            continue
        key, _, value = line.partition(sep)
        out[key.strip()] = value.strip()
    return out


def percentile(values: Sequence[float], q: float) -> float:
    """线性插值分位数，q 取 0~100。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * (q / 100.0)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return float(ordered[low] * (1 - frac) + ordered[high] * frac)


def summarize(values: Iterable[float]) -> dict[str, float]:
    data = [float(v) for v in values]
    if not data:
        return {"count": 0, "mean": 0.0, "p50": 0.0, "p90": 0.0, "p99": 0.0, "max": 0.0}
    return {
        "count": len(data),
        "mean": sum(data) / len(data),
        "p50": percentile(data, 50),
        "p90": percentile(data, 90),
        "p99": percentile(data, 99),
        "max": max(data),
    }


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def now() -> float:
    return time.time()


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def jdump(obj: Any, **kwargs: Any) -> str:
    kwargs.setdefault("ensure_ascii", False)
    kwargs.setdefault("sort_keys", False)
    return json.dumps(obj, **kwargs)


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    for line in read_text("/proc/meminfo").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts:
            try:
                info[key.strip()] = int(parts[0])
            except ValueError:
                continue
    return info


def cpu_total() -> int:
    return os.cpu_count() or 1
