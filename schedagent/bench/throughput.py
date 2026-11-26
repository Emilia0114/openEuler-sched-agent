"""吞吐基准：多进程纯计算 workload，统计每秒完成的迭代数。"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import time
from typing import Any


def _set_comm(name: str) -> None:
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(15, ctypes.c_char_p(name.encode()), 0, 0, 0)
    except Exception:
        pass


def _cpu_worker(duration: float, out_q) -> None:
    _set_comm("cpubench")
    deadline = time.perf_counter() + duration
    x = 1
    iters = 0
    while time.perf_counter() < deadline:
        for _ in range(20000):
            x = (x * 1103515245 + 12345) & 0x7FFFFFFF
            iters += 1
    out_q.put(iters)


def run(duration: float, workers: int) -> dict[str, Any]:
    ctx = mp.get_context("fork") if hasattr(mp, "get_context") else mp
    q = ctx.Queue()
    procs = [ctx.Process(target=_cpu_worker, args=(duration, q), daemon=True) for _ in range(workers)]
    start = time.perf_counter()
    for p in procs:
        p.start()
    total = 0
    for _ in procs:
        try:
            total += q.get(timeout=duration + 30)
        except Exception:
            pass
    for p in procs:
        p.join(timeout=5)
    elapsed = time.perf_counter() - start
    return {
        "bench": "throughput",
        "duration_sec": round(elapsed, 2),
        "workers": workers,
        "iterations": total,
        "ops_per_sec": round(total / elapsed, 2) if elapsed else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="throughput benchmark")
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    workers = args.workers or (os.cpu_count() or 1)
    result = run(args.duration, workers)
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
