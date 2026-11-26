#!/usr/bin/env python3
"""汇总闭环实验记录：results/logs/*.jsonl -> summary.csv / summary.md / 图表。"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
from typing import Any


def load_records(logs_dir: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(logs_dir, "loop-*.jsonl"))):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
    return records


def metrics(bench: dict[str, Any]) -> dict[str, Any]:
    if not bench:
        return {}
    if bench.get("bench") == "latency":
        return {
            "p50_ms": bench.get("p50_ms"),
            "p90_ms": bench.get("p90_ms"),
            "p99_ms": bench.get("p99_ms"),
            "max_ms": bench.get("max_ms"),
            "samples": bench.get("samples"),
        }
    return {"ops_per_sec": bench.get("ops_per_sec"), "iterations": bench.get("iterations")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--logs", default="results/logs")
    parser.add_argument("--out", default="results")
    args = parser.parse_args()

    records = load_records(args.logs)
    if not records:
        print("没有找到记录")
        return 1

    os.makedirs(args.out, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for rec in records:
        before = metrics(rec["before"].get("bench") or {})
        after = metrics(rec["after"].get("bench") or {})
        row = {
            "class": rec["classification"]["label"],
            "profile": rec["applied"].get("scheduler", ""),
            "kept": rec.get("kept"),
            "bench": (rec["before"].get("bench") or {}).get("bench", ""),
            "score_before": rec.get("score_before"),
            "score_after": rec.get("score_after"),
        }
        for key in set(before) | set(after):
            row[f"before_{key}"] = before.get(key)
            row[f"after_{key}"] = after.get(key)
        if before.get("p99_ms") and after.get("p99_ms"):
            row["p99_improve_pct"] = round((before["p99_ms"] - after["p99_ms"]) / before["p99_ms"] * 100, 2)
        if before.get("ops_per_sec") and after.get("ops_per_sec"):
            row["throughput_improve_pct"] = round(
                (after["ops_per_sec"] - before["ops_per_sec"]) / before["ops_per_sec"] * 100, 2
            )
        rows.append(row)

    csv_path = os.path.join(args.out, "summary.csv")
    keys = sorted({k for row in rows for k in row})
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)

    md_lines = ["# 实验结果汇总", "", "| bench | class | profile | kept | before | after | 变化 |", "|---|---|---|---|---|---|---|"]
    for row in rows:
        change = ""
        if "p99_improve_pct" in row:
            change = f"p99 {row['p99_improve_pct']:+.2f}%"
        elif "throughput_improve_pct" in row:
            change = f"吞吐 {row['throughput_improve_pct']:+.2f}%"
        md_lines.append(
            f"| {row.get('bench')} | {row.get('class')} | {row.get('profile')} | {row.get('kept')} | "
            f"{row.get('score_before')} | {row.get('score_after')} | {change} |"
        )
    md_path = os.path.join(args.out, "summary.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md_lines) + "\n")

    print(f"已写出 {csv_path} 与 {md_path}（{len(rows)} 条记录）")
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return 0

    lat = [r for r in rows if r.get("bench") == "latency" and r.get("before_p99_ms") and r.get("after_p99_ms")]
    thr = [r for r in rows if r.get("bench") == "throughput" and r.get("before_ops_per_sec") and r.get("after_ops_per_sec")]
    if lat:
        fig, ax = plt.subplots(figsize=(6, 3.5))
        labels = [f"run{i+1}" for i in range(len(lat))]
        ax.bar([f"{l}-before" for l in labels], [r["before_p99_ms"] for r in lat], label="baseline p99")
        ax.bar([f"{l}-after" for l in labels], [r["after_p99_ms"] for r in lat], label="adaptive p99")
        ax.set_ylabel("p99 wakeup latency (ms)")
        ax.legend()
        fig.tight_layout()
        fig.savefig(os.path.join(args.out, "latency_p99.png"), dpi=150)
        plt.close(fig)
    if thr:
        fig, ax = plt.subplots(figsize=(6, 3.5))
        labels = [f"run{i+1}" for i in range(len(thr))]
        ax.bar([f"{l}-before" for l in labels], [r["before_ops_per_sec"] for r in thr], label="baseline")
        ax.bar([f"{l}-after" for l in labels], [r["after_ops_per_sec"] for r in thr], label="adaptive")
        ax.set_ylabel("ops/s")
        ax.legend()
        fig.tight_layout()
        fig.savefig(os.path.join(args.out, "throughput.png"), dpi=150)
        plt.close(fig)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
