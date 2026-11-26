"""闭环控制器：感知 -> 分类 -> 决策 -> 执行 -> 评估 -> 保留/回滚。"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Optional

from ..bench.runner import run_bench, score_of
from ..config import AgentConfig
from ..log import JsonlRecorder, get_logger
from ..models import (
    Classification,
    Features,
    LoopRecord,
    Measurement,
    Profile,
    Snapshot,
)
from ..policy.apply import Applier
from ..policy.profiles import load_profiles
from ..policy.router import Router
from ..runtime.scx import ScxController
from ..sensors.collector import Collector
from ..workload.classifier import Classifier
from ..workload.features import extract

log = get_logger("loop")


def _average_features(items: list[Features]) -> Features:
    if not items:
        return Features()
    fields = Features.__dataclass_fields__.keys()
    out: dict[str, Any] = {}
    for name in fields:
        values = [getattr(it, name) for it in items]
        if isinstance(values[0], int):
            out[name] = int(round(sum(values) / len(values)))
        else:
            out[name] = round(sum(values) / len(values), 4)
    return Features(**out)


class AdaptiveLoop:
    def __init__(self, cfg: AgentConfig, *, classifier: Optional[Classifier] = None) -> None:
        self.cfg = cfg
        self.collector = Collector(cfg.target_cgroup)
        self.scx = ScxController(cfg.scx_bin_dir)
        self.applier = Applier(self.scx, cfg.target_cgroup)
        self.classifier = classifier or Classifier()
        self.profiles = load_profiles(cfg.profiles)
        self.router = Router(self.profiles, cfg.routing)
        self.records: list[LoopRecord] = []

    # ------------------------------------------------------------ 测量
    def measure(self, label: str, duration: float, bench: str = "", **bench_kwargs: Any) -> Measurement:
        """在 duration 秒内持续采样，同时可选地运行基准 workload。"""
        self.collector.snapshot()  # 预热，避免首个增量失真
        bench_result: dict[str, Any] = {}
        bench_error = ""
        thread: Optional[threading.Thread] = None

        if bench:
            def _run() -> None:
                nonlocal bench_result, bench_error
                try:
                    kwargs = dict(bench_kwargs)
                    current = self.applier.current
                    if current is not None and current.task_nice is not None:
                        kwargs["probe_nice"] = current.task_nice
                    bench_result = run_bench(bench, duration, **kwargs)
                except Exception as exc:  # 基准失败不应中断闭环
                    bench_error = str(exc)

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()

        time.sleep(self.cfg.settle_sec)
        features: list[Features] = []
        snapshots: list[Snapshot] = []
        deadline = time.time() + max(1.0, duration)
        last_ts = time.time()
        while time.time() < deadline:
            time.sleep(self.cfg.interval_sec)
            snap = self.collector.snapshot()
            window = max(1e-3, time.time() - last_ts)
            last_ts = time.time()
            features.append(extract(snap, window))
            snapshots.append(snap)
            # 对测量期间新出现的进程持续应用任务级策略
            self.applier.enforce(snap)

        if thread is not None:
            thread.join(timeout=duration + 60)

        avg = _average_features(features)
        if bench_error:
            avg.__dict__["bench_error"] = bench_error  # type: ignore[attr-defined]
        return Measurement(
            label=label,
            snapshot=snapshots[-1] if snapshots else Snapshot(),
            features=avg,
            bench=bench_result,
            duration_sec=duration,
        )

    # ------------------------------------------------------------ 闭环
    def run_once(self, iteration: int, duration: Optional[float] = None) -> LoopRecord:
        duration = duration or self.cfg.window_sec
        bench = self.cfg.bench

        # 保证从干净基线开始
        self.applier.apply(self.profiles["baseline"])

        before = self.measure(
            "baseline",
            duration,
            bench,
            period_ms=10.0,
            workers=self.cfg.bench_workers,
            hogs=self.cfg.bench_hogs,
        )
        classification = self.classifier.classify(before.features)
        decision = self.router.pick(classification, self.scx.available())
        applied = self.applier.apply(decision.profile, before.snapshot)

        after = self.measure(
            "after",
            duration,
            bench,
            period_ms=10.0,
            workers=self.cfg.bench_workers,
            hogs=self.cfg.bench_hogs,
        )

        score_before, _ = score_of(before.bench)
        score_after, _ = score_of(after.bench)
        kept = False
        note = decision.reason
        if applied.ok and after.bench:
            base = abs(score_before)
            gain = (score_after - score_before) / base if base > 1e-9 else (1.0 if score_after > 0 else 0.0)
            kept = gain >= self.cfg.improvement_threshold
            note += f"；相对提升 {gain*100:.1f}%（阈值 {self.cfg.improvement_threshold*100:.0f}%）"
        if not kept and applied.ok:
            note += "；未达阈值，回滚基线"
            self.applier.apply(self.profiles["baseline"])
        self.applier.reset()

        record = LoopRecord(
            iteration=iteration,
            classification=classification,
            applied=applied,
            before=before,
            after=after,
            score_before=round(score_before, 4),
            score_after=round(score_after, 4),
            kept=kept,
            note=note,
        )
        self.records.append(record)
        log.info(
            "iteration=%d class=%s(%s) profile=%s kept=%s score %.3f -> %.3f",
            iteration,
            classification.label,
            classification.confidence,
            decision.profile.name,
            kept,
            score_before,
            score_after,
        )
        return record

    def run(self, iterations: int = 0, duration: Optional[float] = None) -> list[LoopRecord]:
        total = iterations or self.cfg.max_iterations
        logdir = self.cfg.log_dir
        path = f"{logdir}/loop-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        with JsonlRecorder(path) as recorder:
            for i in range(1, total + 1):
                record = self.run_once(i, duration)
                recorder.write(record)
        return self.records
