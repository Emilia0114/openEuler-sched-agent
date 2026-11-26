#!/usr/bin/env python3
"""调度器矩阵对比：在相同 workload 下依次测试不同 scx 调度器配置。

这不是闭环的一部分，而是用于回答「不同专家策略分别适合什么 workload」，
为 Router 的路由表提供数据支撑。

用法::

    sudo python3 scripts/scheduler_matrix.py --bench latency --duration 15
    sudo python3 scripts/scheduler_matrix.py --bench throughput --duration 15

结果写入 results/matrix-<bench>.csv 并打印表格。
"""

from __future__ import annotations

import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from schedagent.bench.runner import run_bench  # noqa: E402
from schedagent.runtime.scx import ScxController  # noqa: E402

CONFIGS = [
    ("baseline", "none", []),
    ("agent_latency_800us", "scx_agent", ["--slice-us", "800", "--boost"]),
    ("agent_balanced_3000us", "scx_agent", ["--slice-us", "3000"]),
    ("agent_throughput_6000us", "scx_agent", ["--slice-us", "6000"]),
    ("scx_simple", "scx_simple", []),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bench", default="latency", choices=["latency", "throughput"])
    parser.add_argument("--duration", type=float, default=15.0)
    parser.add_argument("--out", default="results")
    args = parser.parse_args()

    ctl = ScxController("build/scx")
    rows = []
    for name, scheduler, scx_args in CONFIGS:
        ctl.unload()
        if scheduler != "none":
            res = ctl.load(scheduler, scx_args)
            if not res.ok:
                print(f"[skip] {name}: {res.error}")
                continue
        try:
            result = run_bench(args.bench, args.duration, period_ms=10.0, workers=1, hogs=0)
        finally:
            ctl.unload()
        row = {"config": name, "scheduler": scheduler, **result}
        rows.append(row)
        print(row)

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, f"matrix-{args.bench}.csv")
    if rows:
        keys = sorted({k for r in rows for k in r})
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=keys)
            writer.writeheader()
            writer.writerows(rows)
        print(f"已写出 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
