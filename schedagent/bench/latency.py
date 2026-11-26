"""延迟基准：探针进程按固定周期自我唤醒，测量「实际唤醒时刻 - 预期时刻」。

探针进程在每个周期执行 ``sleep`` 到下一个目标时刻，随后记录实际与预期的偏差；
该偏差包含定时器精度与调度器唤醒延迟，不依赖父进程调度，测量更干净。
同时启动若干 nice=19 的后台 CPU 压力进程制造运行队列竞争。

用法::

    python3 -m schedagent.bench.latency --duration 20 --period-ms 10 --hogs 2 --json
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import time
from typing import Any


def _set_comm(name: str) -> None:
    """把进程 comm 改成固定名字，Agent 才能按名字识别延迟探针。"""
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(15, ctypes.c_char_p(name.encode()), 0, 0, 0)  # PR_SET_NAME
    except Exception:
        pass


def _probe(slot: int, period_s: float, samples: Any, counts: Any, stop: Any, probe_nice: int = 0) -> None:
    _set_comm("latprobe")
    if probe_nice:
        os.nice(probe_nice)
    base = time.perf_counter()
    idx = 0
    capacity = len(samples) // max(1, len(counts))
    offset = slot * capacity
    i = 1
    while not stop.is_set():
        target = base + i * period_s
        now = time.perf_counter()
        if now < target:
            time.sleep(target - now)
        actual = time.perf_counter()
        if idx < capacity:
            samples[offset + idx] = int((actual - target) * 1e9)
            idx += 1
        i += 1
    counts[slot] = idx


def _hog(stop: Any) -> None:
    _set_comm("schedhog")
    os.nice(19)
    x = 1
    while not stop.is_set():
        for _ in range(100000):
            x = (x * 1103515245 + 12345) & 0x7FFFFFFF


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def run(duration: float, period_ms: float, workers: int, hogs: int, probe_nice: int = 0) -> dict[str, Any]:
    ctx = mp.get_context("fork") if hasattr(mp, "get_context") else mp
    stop = ctx.Event()
    period_s = max(0.001, period_ms / 1000.0)
    per_worker = int(duration / period_s) + 16

    samples = ctx.RawArray("q", per_worker * workers)
    counts = ctx.RawArray("i", workers)

    hogs = max(0, hogs)
    hog_procs = [ctx.Process(target=_hog, args=(stop,), daemon=True) for _ in range(hogs)]
    for p in hog_procs:
        p.start()

    probes = [
        ctx.Process(target=_probe, args=(i, period_s, samples, counts, stop, probe_nice), daemon=True)
        for i in range(workers)
    ]
    for p in probes:
        p.start()

    time.sleep(duration + 0.5)
    stop.set()
    for p in probes:
        p.join(timeout=2)
    for p in hog_procs:
        p.terminate()

    latencies: list[float] = []
    for w in range(workers):
        n = min(counts[w], per_worker)
        for k in range(n):
            latencies.append(samples[w * per_worker + k] / 1e6)

    return {
        "bench": "latency",
        "duration_sec": round(duration, 2),
        "workers": workers,
        "hogs": hogs,
        "probe_nice": probe_nice,
        "period_ms": period_ms,
        "samples": len(latencies),
        "mean_ms": round(sum(latencies) / len(latencies), 4) if latencies else 0.0,
        "p50_ms": round(_percentile(latencies, 50), 4),
        "p90_ms": round(_percentile(latencies, 90), 4),
        "p99_ms": round(_percentile(latencies, 99), 4),
        "max_ms": round(max(latencies), 4) if latencies else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="latency benchmark")
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--period-ms", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--hogs", type=int, default=0)
    parser.add_argument("--probe-nice", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    hogs = args.hogs if args.hogs else max(0, (os.cpu_count() or 1))
    result = run(args.duration, args.period_ms, args.workers, hogs, args.probe_nice)
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
