"""轻量、可解释的 workload 分类器。

不依赖模型文件，规则全部由实时指标（含可选 eBPF sched_lat 指标）驱动，
方便在不同机器上复现；输出的 label 同时作为 Rule/Bandit/LLM Planner 的上下文输入。
"""

from __future__ import annotations

from ..models import Classification, Features

LABELS = ("idle", "io_bound", "latency_sensitive", "throughput_bound", "mixed")


class Classifier:
    """基于阈值的打分分类器。

    每条规则给出 0~1 的分数与理由，取得分最高者；分数差距越大置信度越高。
    """

    def __init__(
        self,
        *,
        idle_cpu: float = 0.08,
        io_wait: float = 0.15,
        latency_wake: float = 40.0,
        latency_delay: float = 0.3,
        latency_invol: float = 0.15,
        throughput_cpu: float = 0.60,
    ) -> None:
        self.idle_cpu = idle_cpu
        self.io_wait = io_wait
        self.latency_wake = latency_wake
        self.latency_delay = latency_delay
        self.latency_invol = latency_invol
        self.throughput_cpu = throughput_cpu

    def classify(self, feats: Features) -> Classification:
        scores: dict[str, float] = {}
        reasons: dict[str, list[str]] = {label: [] for label in LABELS}

        # idle：几乎没负载
        idle_score = 0.0
        if feats.cpu_util < self.idle_cpu and feats.target_cpu_pct < 5.0:
            idle_score = 0.9
            reasons["idle"].append("cpu 与目标 workload 均空闲")
        elif feats.cpu_util < self.idle_cpu * 2 and feats.active_tasks <= 1:
            idle_score = 0.6
            reasons["idle"].append("低利用率、活动任务很少")
        scores["idle"] = idle_score

        # io_bound：iowait 或阻塞进程明显
        io_score = 0.0
        if feats.iowait_ratio >= self.io_wait:
            io_score += 0.6
            reasons["io_bound"].append(f"iowait={feats.iowait_ratio:.2f}")
        if feats.blocked >= 2:
            io_score += 0.25
            reasons["io_bound"].append(f"blocked={feats.blocked}")
        if feats.cpu_util < 0.75 and feats.iowait_ratio > 0.05:
            io_score += 0.1
        scores["io_bound"] = min(1.0, io_score)

        # latency_sensitive：高频唤醒是最强信号（即使 CPU 被后台任务打满）
        lat_score = 0.0
        if feats.wake_rate >= self.latency_wake:
            lat_score += 0.60
            reasons["latency_sensitive"].append(f"wake/s={feats.wake_rate:.0f}")
        if feats.run_delay_ms >= self.latency_delay or feats.ebpf_p99_ms >= self.latency_delay:
            lat_score += 0.25
            if feats.ebpf_p99_ms >= self.latency_delay:
                reasons["latency_sensitive"].append(f"ebpf_p99={feats.ebpf_p99_ms:.2f}ms")
            else:
                reasons["latency_sensitive"].append(f"run_delay={feats.run_delay_ms:.2f}ms")
        if feats.invol_ratio >= self.latency_invol:
            lat_score += 0.10
            reasons["latency_sensitive"].append(f"invol={feats.invol_ratio:.2f}")
        if 0 < feats.target_cpu_pct < 150:
            lat_score += 0.05
        scores["latency_sensitive"] = min(1.0, lat_score)

        # throughput_bound：CPU 打满 + 唤醒少（计算型）
        thr_score = 0.0
        if feats.wake_rate < self.latency_wake:
            if feats.cpu_util >= self.throughput_cpu:
                thr_score += 0.50
                reasons["throughput_bound"].append(f"cpu={feats.cpu_util:.2f}")
            if feats.invol_ratio < 0.2:
                thr_score += 0.15
            if feats.active_tasks >= 2:
                thr_score += 0.10
        else:
            # 高频唤醒的工作负载不是纯吞吐型，压低该分支得分
            thr_score = 0.15
        scores["throughput_bound"] = min(1.0, thr_score)

        # mixed：都不极端
        mixed_score = 0.3
        if 0.2 <= feats.cpu_util <= 0.85 and 10 <= feats.wake_rate <= 200:
            mixed_score = 0.55
            reasons["mixed"].append("CPU 与唤醒频率均处于中间区间")
        scores["mixed"] = mixed_score

        # 选择
        ordered = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        label, top = ordered[0]
        second = ordered[1][1] if len(ordered) > 1 else 0.0
        confidence = round(min(1.0, max(0.1, top - second + 0.3 if top > 0 else 0.1)), 3)
        reason = "; ".join(reasons[label]) or "按默认策略处理"
        return Classification(label=label, confidence=confidence, reason=reason, features=feats)
