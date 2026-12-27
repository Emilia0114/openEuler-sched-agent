#!/usr/bin/env python3
"""调度器矩阵与消融实验：对比 CFS、CFS+nice、scx_simple、scx_qmap 与 scx_agent。

用于回答「性能提升究竟来自 nice 权重还是 sched_ext/scx_agent 策略」，
为 Router 的路由表与评分说服力提供严谨对照数据。

用法::

    sudo python3 scripts/scheduler_matrix.py --bench latency --reps 3 --duration 12 --hogs 4
    sudo python3 scripts/scheduler_matrix.py --bench mixed --reps 3 --duration 12 --hogs 4
    sudo python3 scripts/scheduler_matrix.py --bench throughput --reps 3 --duration 12 --workers 2

产物：results/matrix-<bench>.csv、results/matrix-<bench>.md、results/matrix_<bench>.svg
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
from html import escape

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from schedagent.bench.runner import run_bench  # noqa: E402
from schedagent.runtime.scx import ScxController  # noqa: E402

LATENCY_CONFIGS = [
    ("cfs_baseline", "none", [], 0),
    ("cfs_nice_only", "none", [], -10),
    ("scx_simple", "scx_simple", [], 0),
    ("scx_qmap", "scx_qmap", [], 0),
    ("scx_agent_auto", "scx_agent", ["--slice-us", "800", "--auto-boost"], 0),
    ("scx_agent_boost", "scx_agent", ["--slice-us", "800", "--boost", "--auto-boost"], -10),
]

THROUGHPUT_CONFIGS = [
    ("cfs_baseline", "none", [], 0),
    ("scx_simple", "scx_simple", [], 0),
    ("scx_qmap", "scx_qmap", [], 0),
    ("scx_agent_balanced", "scx_agent", ["--slice-us", "3000", "--auto-boost"], 0),
    ("scx_agent_throughput", "scx_agent", ["--slice-us", "6000"], 0),
]


def write_bar_svg(path: str, title: str, ylabel: str, labels: list[str], values: list[float], colors: list[str]) -> None:
    if not labels or not values:
        return
    width, height = 760, 360
    left, right, top, bottom = 78, 30, 52, 92
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_val = max(values) * 1.18 if max(values) > 0 else 1.0
    n = len(labels)
    slot = plot_w / n
    bar_w = min(64.0, slot * 0.62)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<style>text{font-family:"DejaVu Sans","PingFang SC","Microsoft YaHei",sans-serif;fill:#1f2937}</style>',
        f'<rect width="{width}" height="{height}" fill="#ffffff" rx="8" stroke="#e5e7eb"/>',
        f'<text x="{width/2:.0f}" y="30" text-anchor="middle" font-size="16" font-weight="700">{escape(title)}</text>',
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
    for i, (label, val, color) in enumerate(zip(labels, values, colors)):
        cx = left + slot * (i + 0.5)
        bh = plot_h * (val / max_val)
        y = top + plot_h - bh
        lines.append(f'<rect x="{cx - bar_w/2:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(1.0, bh):.1f}" rx="4" fill="{color}"/>')
        vtxt = f"{val/1e6:.2f}M" if max_val >= 1e5 else f"{val:.3f}"
        lines.append(f'<text x="{cx:.1f}" y="{y-6:.1f}" text-anchor="middle" font-size="11" font-weight="600">{vtxt}</text>')
        lines.append(
            f'<text x="{cx:.1f}" y="{top+plot_h+18}" text-anchor="end" font-size="11" '
            f'transform="rotate(-22 {cx:.1f} {top+plot_h+18})">{escape(label)}</text>'
        )

    lines.append("</svg>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bench", default="latency", choices=["latency", "mixed", "throughput"])
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--duration", type=float, default=12.0)
    parser.add_argument("--hogs", type=int, default=4)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--out", default="results")
    args = parser.parse_args()

    workers = args.workers or (2 if args.bench == "throughput" else 1)
    configs = THROUGHPUT_CONFIGS if args.bench == "throughput" else LATENCY_CONFIGS
    metric_key = "ops_per_sec" if args.bench == "throughput" else "p99_ms"

    ctl = ScxController("build/scx")
    rows: list[dict] = []
    agg: list[dict] = []

    for name, scheduler, scx_args, probe_nice in configs:
        ctl.unload()
        if scheduler != "none":
            res = ctl.load(scheduler, scx_args)
            if not res.ok:
                print(f"[skip] {name}: {res.error}")
                continue
        vals: list[float] = []
        p50s: list[float] = []
        qps_list: list[float] = []
        try:
            for rep in range(1, args.reps + 1):
                result = run_bench(
                    args.bench,
                    args.duration,
                    period_ms=10.0,
                    workers=workers,
                    hogs=args.hogs,
                    probe_nice=probe_nice,
                )
                row = {
                    "config": name,
                    "scheduler": scheduler,
                    "scx_args": " ".join(scx_args),
                    "probe_nice": probe_nice,
                    "rep": rep,
                    **result,
                }
                rows.append(row)
                vals.append(float(result.get(metric_key, 0.0)))
                if "p50_ms" in result:
                    p50s.append(float(result["p50_ms"]))
                if "qps" in result:
                    qps_list.append(float(result["qps"]))
                print(f"[{name} #{rep}] {metric_key}={result.get(metric_key)} extra={result}")
        finally:
            ctl.unload()

        if vals:
            med = statistics.median(vals)
            entry = {
                "config": name,
                "scheduler": scheduler,
                "scx_args": " ".join(scx_args) or "-",
                "probe_nice": probe_nice,
                "median": med,
                "min": min(vals),
                "max": max(vals),
                "p50_median": statistics.median(p50s) if p50s else None,
                "qps_median": statistics.median(qps_list) if qps_list else None,
                "vals": vals,
            }
            agg.append(entry)

    os.makedirs(args.out, exist_ok=True)
    csv_path = os.path.join(args.out, f"matrix-{args.bench}.csv")
    if rows:
        keys = sorted({k for r in rows for k in r})
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=keys)
            writer.writeheader()
            writer.writerows(rows)
        print(f"已写出 {csv_path}")

    md_path = os.path.join(args.out, f"matrix-{args.bench}.md")
    if agg:
        base_med = next((a["median"] for a in agg if a["config"] == "cfs_baseline"), agg[0]["median"])
        md = [
            f"# 调度器矩阵与消融实验（{args.bench}）",
            "",
            f"- 参数：`reps={args.reps}`, `duration={args.duration}s`, `workers={workers}`, `hogs={args.hogs}`",
            "",
        ]
        if args.bench == "throughput":
            md += [
                "| 配置 | 调度器 | 参数 | 中位数 ops/s | 范围 | 相对基线 |",
                "| --- | --- | --- | ---: | --- | ---: |",
            ]
            for a in agg:
                delta = ((a["median"] - base_med) / base_med * 100.0) if base_med else 0.0
                md.append(
                    f"| `{a['config']}` | `{a['scheduler']}` | `{a['scx_args']}` | "
                    f"{a['median']:,.0f} | {a['min']:,.0f} ~ {a['max']:,.0f} | {delta:+.2f}% |"
                )
        else:
            extra_hdr = " | 中位数 QPS" if args.bench == "mixed" else ""
            extra_sep = " | ---: " if args.bench == "mixed" else ""
            md += [
                f"| 配置 | 调度器 | 参数 | probe_nice | 中位数 p50 (ms) | 中位数 p99 (ms) | 范围 (ms){extra_hdr} | 相对基线 |",
                f"| --- | --- | --- | ---: | ---: | ---: | ---{extra_sep} | ---: |",
            ]
            for a in agg:
                delta = ((base_med - a["median"]) / base_med * 100.0) if base_med else 0.0
                extra_val = f" | {a['qps_median']:.1f}" if (args.bench == "mixed" and a["qps_median"] is not None) else ""
                p50 = f"{a['p50_median']:.4f}" if a["p50_median"] is not None else "-"
                md.append(
                    f"| `{a['config']}` | `{a['scheduler']}` | `{a['scx_args']}` | {a['probe_nice']} | "
                    f"{p50} | {a['median']:.4f} | {a['min']:.4f} ~ {a['max']:.4f}{extra_val} | {delta:+.1f}% |"
                )
        with open(md_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(md) + "\n")
        print(f"已写出 {md_path}")

        palette = {
            "cfs_baseline": "#9ca3af",
            "cfs_nice_only": "#f59e0b",
            "scx_simple": "#60a5fa",
            "scx_qmap": "#818cf8",
            "scx_agent_balanced": "#34d399",
            "scx_agent_throughput": "#10b981",
            "scx_agent_auto": "#059669",
            "scx_agent_boost": "#047857",
        }
        ylabel = "Throughput (ops/s, higher is better)" if args.bench == "throughput" else "p99 Latency (ms, lower is better)"
        title = f"Scheduler Matrix & Ablation ({args.bench}, median of {args.reps} runs)"
        svg_path = os.path.join(args.out, f"matrix_{args.bench}.svg")
        write_bar_svg(
            svg_path,
            title,
            ylabel,
            [a["config"] for a in agg],
            [a["median"] for a in agg],
            [palette.get(a["config"], "#2563eb") for a in agg],
        )
        print(f"已写出 {svg_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
