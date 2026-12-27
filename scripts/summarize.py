#!/usr/bin/env python3
"""汇总闭环实验记录：results/logs/*.jsonl -> summary.csv / summary.md / SVG 图表。"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
from html import escape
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
    if bench.get("bench") in ("latency", "mixed"):
        out = {
            "p50_ms": bench.get("p50_ms"),
            "p90_ms": bench.get("p90_ms"),
            "p99_ms": bench.get("p99_ms"),
            "max_ms": bench.get("max_ms"),
            "samples": bench.get("samples"),
        }
        if "qps" in bench:
            out["qps"] = bench.get("qps")
        if "batch_mb_s" in bench:
            out["batch_mb_s"] = bench.get("batch_mb_s")
        return out
    return {"ops_per_sec": bench.get("ops_per_sec"), "iterations": bench.get("iterations")}


def write_grouped_bar_svg(
    path: str,
    title: str,
    ylabel: str,
    groups: list[str],
    before_vals: list[float],
    after_vals: list[float],
    *,
    before_label: str = "Baseline (CFS)",
    after_label: str = "Adaptive (scx_agent)",
) -> None:
    if not groups:
        return
    width, height = 720, 340
    left, right, top, bottom = 78, 30, 56, 62
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_val = max(max(before_vals), max(after_vals)) * 1.18
    if max_val <= 0:
        max_val = 1.0
    n = len(groups)
    slot = plot_w / n
    bar_w = min(46.0, slot * 0.30)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<style>text{font-family:"DejaVu Sans","PingFang SC","Microsoft YaHei",sans-serif;fill:#1f2937}</style>',
        f'<rect width="{width}" height="{height}" fill="#ffffff" rx="8" stroke="#e5e7eb"/>',
        f'<text x="{width/2:.0f}" y="28" text-anchor="middle" font-size="16" font-weight="700">{escape(title)}</text>',
        f'<rect x="{width-290}" y="38" width="12" height="12" rx="2" fill="#9ca3af"/>',
        f'<text x="{width-273}" y="48" font-size="11">{escape(before_label)}</text>',
        f'<rect x="{width-160}" y="38" width="12" height="12" rx="2" fill="#059669"/>',
        f'<text x="{width-143}" y="48" font-size="11">{escape(after_label)}</text>',
        f'<text x="20" y="{top + plot_h/2:.0f}" text-anchor="middle" font-size="12" transform="rotate(-90 20 {top + plot_h/2:.0f})">{escape(ylabel)}</text>',
    ]
    for k in range(5):
        frac = k / 4.0
        y = top + plot_h * (1.0 - frac)
        val = max_val * frac
        lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" stroke="#e5e7eb" stroke-dasharray="3,3"/>')
        lbl = f"{val/1e6:.2f}M" if max_val >= 1e5 else f"{val:.2f}"
        lines.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-size="11" fill="#6b7280">{lbl}</text>')

    lines.append(f'<line x1="{left}" y1="{top+plot_h}" x2="{width-right}" y2="{top+plot_h}" stroke="#374151" stroke-width="1.2"/>')
    for i, (grp, bv, av) in enumerate(zip(groups, before_vals, after_vals)):
        cx = left + slot * (i + 0.5)
        bh = plot_h * (bv / max_val)
        ah = plot_h * (av / max_val)
        by = top + plot_h - bh
        ay = top + plot_h - ah
        lines.append(f'<rect x="{cx - bar_w - 3:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{max(1.0, bh):.1f}" rx="3" fill="#9ca3af"/>')
        lines.append(f'<rect x="{cx + 3:.1f}" y="{ay:.1f}" width="{bar_w:.1f}" height="{max(1.0, ah):.1f}" rx="3" fill="#059669"/>')
        btxt = f"{bv/1e6:.2f}M" if max_val >= 1e5 else f"{bv:.3f}"
        atxt = f"{av/1e6:.2f}M" if max_val >= 1e5 else f"{av:.3f}"
        lines.append(f'<text x="{cx - bar_w/2 - 3:.1f}" y="{by-5:.1f}" text-anchor="middle" font-size="10">{btxt}</text>')
        lines.append(f'<text x="{cx + bar_w/2 + 3:.1f}" y="{ay-5:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="#047857">{atxt}</text>')
        lines.append(f'<text x="{cx:.1f}" y="{top+plot_h+20}" text-anchor="middle" font-size="12">{escape(grp)}</text>')

    lines.append("</svg>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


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
        details = rec["applied"].get("details") or {}
        profile_name = details.get("profile") or rec["applied"].get("scheduler", "")
        row = {
            "class": rec["classification"]["label"],
            "profile": profile_name,
            "scheduler": rec["applied"].get("scheduler", ""),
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

    md_lines = [
        "# 实验结果汇总",
        "",
        "| bench | class | profile | scheduler | kept | before | after | 变化 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        change = ""
        if "p99_improve_pct" in row:
            change = f"p99 {row['p99_improve_pct']:+.2f}%"
        elif "throughput_improve_pct" in row:
            change = f"吞吐 {row['throughput_improve_pct']:+.2f}%"
        md_lines.append(
            f"| {row.get('bench')} | {row.get('class')} | {row.get('profile')} | {row.get('scheduler')} | "
            f"{row.get('kept')} | {row.get('score_before')} | {row.get('score_after')} | {change} |"
        )
    md_path = os.path.join(args.out, "summary.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md_lines) + "\n")

    print(f"已写出 {csv_path} 与 {md_path}（{len(rows)} 条记录）")

    # 零依赖生成 SVG 对比图
    lat = [r for r in rows if r.get("bench") == "latency" and r.get("before_p99_ms") and r.get("after_p99_ms")]
    mix = [r for r in rows if r.get("bench") == "mixed" and r.get("before_p99_ms") and r.get("after_p99_ms")]
    thr = [r for r in rows if r.get("bench") == "throughput" and r.get("before_ops_per_sec") and r.get("after_ops_per_sec")]

    if lat:
        write_grouped_bar_svg(
            os.path.join(args.out, "latency_p99.svg"),
            "Latency Benchmark: Baseline vs Adaptive p99 Wakeup Latency",
            "p99 latency (ms, lower is better)",
            [f"Run #{i+1}" for i in range(len(lat))],
            [float(r["before_p99_ms"]) for r in lat],
            [float(r["after_p99_ms"]) for r in lat],
        )
    if mix:
        write_grouped_bar_svg(
            os.path.join(args.out, "mixed_p99.svg"),
            "Mixed App (HTTP+SQLite + Batch): Baseline vs Adaptive p99 Latency",
            "HTTP p99 latency (ms, lower is better)",
            [f"Run #{i+1}" for i in range(len(mix))],
            [float(r["before_p99_ms"]) for r in mix],
            [float(r["after_p99_ms"]) for r in mix],
        )
    if thr:
        write_grouped_bar_svg(
            os.path.join(args.out, "throughput.svg"),
            "Throughput Benchmark: Baseline vs Adaptive ops/s",
            "ops/s (higher is better)",
            [f"Run #{i+1}" for i in range(len(thr))],
            [float(r["before_ops_per_sec"]) for r in thr],
            [float(r["after_ops_per_sec"]) for r in thr],
        )

    # 若环境安装了 matplotlib，则同时导出 PNG
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return 0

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
