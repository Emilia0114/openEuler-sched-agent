"""基准运行器：以子进程方式启动 workload，解析 JSON 结果。"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Optional

BENCHES = {
    "latency": "schedagent.bench.latency",
    "throughput": "schedagent.bench.throughput",
    "mixed": "schedagent.bench.mixed_app",
}


def run_bench(
    name: str,
    duration: float,
    *,
    period_ms: float = 10.0,
    workers: int = 1,
    hogs: int = 0,
    probe_nice: int = 0,
    timeout_extra: float = 60.0,
) -> dict[str, Any]:
    module = BENCHES.get(name)
    if not module:
        raise ValueError(f"未知 benchmark: {name}，可选 {sorted(BENCHES)}")

    argv = [sys.executable, "-m", module, "--duration", str(duration), "--json"]
    if name in ("latency", "mixed"):
        argv += ["--period-ms", str(period_ms), "--workers", str(workers), "--hogs", str(hogs)]
        if probe_nice:
            argv += ["--probe-nice", str(probe_nice)]
    elif name == "throughput":
        argv += ["--workers", str(workers)]

    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=duration + timeout_extra,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"benchmark {name} 失败: {proc.stderr.strip()[-500:]}")
    last = [line for line in proc.stdout.splitlines() if line.strip()][-1]
    return json.loads(last)


def score_of(bench: Optional[dict[str, Any]]) -> tuple[float, bool]:
    """返回 (分数, 是否越大越好)。

    latency / mixed 用 -p99（越小越好，取负后越大越好），throughput 用 ops_per_sec。
    """
    if not bench:
        return 0.0, True
    if bench.get("bench") in ("latency", "mixed"):
        p99 = float(bench.get("p99_ms", 0.0))
        return -p99, True
    if bench.get("bench") == "throughput":
        return float(bench.get("ops_per_sec", 0.0)), True
    return 0.0, True
