"""Agent 决策脑：规则规划器、上下文 Bandit 学习型路由器、以及带 Safety Gate 的 LLM 规划器。"""

from __future__ import annotations

import json
import math
import os
import urllib.request
from typing import Any, Dict, List, Optional

from ..models import Classification, Decision, Features, Snapshot
from ..policy.router import Router
from ..workload.classifier import Classifier
from ..workload.features import extract


class RulePlanner:
    """可解释的默认决策器：分类 -> 查路由表 -> 得到策略档案。"""

    name = "rule"

    def __init__(self, router: Optional[Router] = None, classifier: Optional[Classifier] = None) -> None:
        self.router = router or Router()
        self.classifier = classifier or Classifier()

    def plan(
        self,
        snapshot: Snapshot,
        window_sec: float = 1.0,
        scx_available: bool = False,
        *,
        features: Optional[Features] = None,
        classification: Optional[Classification] = None,
    ) -> Decision:
        feats = features if features is not None else extract(snapshot, window_sec)
        cls = classification if classification is not None else self.classifier.classify(feats)
        return self.router.pick(cls, scx_available)

    def observe(self, label: str, profile_name: str, reward: float) -> None:
        return None

    def explain(self) -> Dict[str, Any]:
        return {"planner": self.name, "routing": dict(self.router.routing)}


DEFAULT_CANDIDATES: Dict[str, List[str]] = {
    "latency_sensitive": ["latency", "latency_auto", "balanced", "scx_simple"],
    "throughput_bound": ["throughput", "scx_simple", "balanced", "baseline"],
    "io_bound": ["io", "balanced", "baseline"],
    "mixed": ["latency_auto", "balanced", "scx_simple", "baseline"],
    "idle": ["baseline"],
}


class BanditPlanner:
    """基于上下文 UCB1 的在线学习路由器（呼应 Mixture-of-Schedulers 思路）。

    以 workload 分类 label 为上下文，在多个专家策略档案之间在线探索与利用，
    依据闭环实测相对收益更新动作估计值，并可持久化到 JSON 状态文件。
    """

    name = "bandit"

    def __init__(
        self,
        router: Optional[Router] = None,
        classifier: Optional[Classifier] = None,
        *,
        exploration: float = 0.5,
        state_path: str = "",
        candidates: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        self.router = router or Router()
        self.classifier = classifier or Classifier()
        self.exploration = exploration
        self.state_path = state_path
        self.candidates = dict(candidates or DEFAULT_CANDIDATES)
        # {label: {profile_name: {"count": int, "mean_reward": float}}}
        self.stats: Dict[str, Dict[str, Dict[str, float]]] = {}
        self._load()

    def _load(self) -> None:
        if not self.state_path or not os.path.isfile(self.state_path):
            return
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self.stats = data
        except (OSError, json.JSONDecodeError):
            self.stats = {}

    def _save(self) -> None:
        if not self.state_path:
            return
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as fh:
                json.dump(self.stats, fh, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _eligible(self, label: str, scx_available: bool) -> List[str]:
        pool = self.candidates.get(label, ["baseline"])
        if scx_available:
            return [name for name in pool if name in self.router.profiles]
        # 无 sched_ext 内核时仅允许不依赖 scx 的策略档案
        out: List[str] = []
        for name in pool:
            prof = self.router.profiles.get(name)
            if prof and prof.scheduler in ("none", ""):
                out.append(name)
            else:
                fb = name + "_fallback"
                if fb in self.router.profiles and fb not in out:
                    out.append(fb)
        if "baseline" in self.router.profiles and "baseline" not in out:
            out.append("baseline")
        return out or ["baseline"]

    def plan(
        self,
        snapshot: Snapshot,
        window_sec: float = 1.0,
        scx_available: bool = False,
        *,
        features: Optional[Features] = None,
        classification: Optional[Classification] = None,
    ) -> Decision:
        feats = features if features is not None else extract(snapshot, window_sec)
        cls = classification if classification is not None else self.classifier.classify(feats)
        eligible = self._eligible(cls.label, scx_available)
        ctx_stats = self.stats.setdefault(cls.label, {})

        # 优先探索尚未尝试过的候选策略
        for name in eligible:
            if ctx_stats.get(name, {}).get("count", 0) == 0:
                return Decision(
                    profile=self.router.profiles[name],
                    classification=cls,
                    reason=f"[bandit:explore] {cls.label} -> {name}",
                )

        total_pulls = sum(int(ctx_stats[n]["count"]) for n in eligible)
        best_name = eligible[0]
        best_ucb = float("-inf")
        for name in eligible:
            entry = ctx_stats[name]
            count = float(entry["count"])
            mean = float(entry["mean_reward"])
            ucb = mean + self.exploration * math.sqrt(math.log(max(1, total_pulls)) / count)
            if ucb > best_ucb:
                best_ucb = ucb
                best_name = name

        entry = ctx_stats[best_name]
        return Decision(
            profile=self.router.profiles[best_name],
            classification=cls,
            reason=(
                f"[bandit:ucb] {cls.label} -> {best_name} "
                f"(mean={entry['mean_reward']:.3f}, n={int(entry['count'])}, ucb={best_ucb:.3f})"
            ),
        )

    def observe(self, label: str, profile_name: str, reward: float) -> None:
        ctx_stats = self.stats.setdefault(label, {})
        entry = ctx_stats.get(profile_name)
        if not entry:
            ctx_stats[profile_name] = {"count": 1, "mean_reward": round(float(reward), 6)}
        else:
            n = int(entry["count"]) + 1
            mean = float(entry["mean_reward"])
            entry["count"] = n
            entry["mean_reward"] = round(mean + (float(reward) - mean) / n, 6)
        self._save()

    def explain(self) -> Dict[str, Any]:
        return {
            "planner": self.name,
            "exploration": self.exploration,
            "state_path": self.state_path,
            "stats": self.stats,
        }


class LLMPlanner:
    """OpenAI 兼容接口的 LLM 规划器（可选，内置 Safety Gate 与确定性回退）。

    只需要标准库 urllib，不引入额外依赖。未配置 API 或模型输出未通过白名单校验时，
    自动回退到 RulePlanner，保证离线环境绝对可复现、可控。
    """

    name = "llm"

    def __init__(
        self,
        router: Optional[Router] = None,
        classifier: Optional[Classifier] = None,
        *,
        base_url: str = "",
        api_key: str = "",
        model: str = "gpt-4o-mini",
        timeout: float = 30.0,
    ) -> None:
        self.router = router or Router()
        self.classifier = classifier or Classifier()
        self.fallback = RulePlanner(self.router, self.classifier)
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model or os.environ.get("SCHEDAGENT_LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.api_key)

    def _allowed_profiles(self, scx_available: bool) -> List[str]:
        if scx_available:
            return sorted(self.router.profiles.keys())
        return sorted(
            name for name, prof in self.router.profiles.items() if prof.scheduler in ("none", "")
        )

    def plan(
        self,
        snapshot: Snapshot,
        window_sec: float = 1.0,
        scx_available: bool = False,
        *,
        features: Optional[Features] = None,
        classification: Optional[Classification] = None,
    ) -> Decision:
        feats = features if features is not None else extract(snapshot, window_sec)
        cls = classification if classification is not None else self.classifier.classify(feats)
        fb = self.fallback.plan(snapshot, window_sec, scx_available, features=feats, classification=cls)

        if not self.available():
            return Decision(
                profile=fb.profile,
                classification=cls,
                reason=f"[LLM 未配置 OPENAI_API_KEY，回退规则] {fb.reason}",
            )

        allowed = self._allowed_profiles(scx_available)
        state = {
            "label": cls.label,
            "confidence": cls.confidence,
            "features": feats.to_dict(),
            "scx_available": scx_available,
            "allowed_profiles": allowed,
        }
        prompt = (
            "请从 allowed_profiles 中选择一个最适合当前 workload 的策略档案，"
            '严格只返回 JSON 对象：{"profile": "<name>", "reason": "<brief reason>"}。'
        )
        res = self.ask(prompt, state, [])
        if not res.get("ok"):
            return Decision(
                profile=fb.profile,
                classification=cls,
                reason=f"[LLM 调用失败，回退规则: {res.get('error', '')}] {fb.reason}",
            )

        try:
            content = res["response"]["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            chosen = str(parsed.get("profile", "")).strip()
            reason = str(parsed.get("reason", "LLM 选择")).strip()
        except Exception as exc:
            return Decision(
                profile=fb.profile,
                classification=cls,
                reason=f"[LLM 输出解析失败，回退规则: {exc}] {fb.reason}",
            )

        # Safety Gate：必须命中白名单且符合当前内核能力
        if chosen not in allowed or chosen not in self.router.profiles:
            return Decision(
                profile=fb.profile,
                classification=cls,
                reason=f"[Safety Gate 拦截非法策略 {chosen!r}，回退规则] {fb.reason}",
            )

        return Decision(
            profile=self.router.profiles[chosen],
            classification=cls,
            reason=f"[llm] {reason}",
        )

    def observe(self, label: str, profile_name: str, reward: float) -> None:
        return None

    def explain(self) -> Dict[str, Any]:
        return {
            "planner": self.name,
            "available": self.available(),
            "model": self.model,
            "base_url": self.base_url,
        }

    def ask(self, question: str, state: Dict[str, Any], tools: list[Dict[str, Any]]) -> Dict[str, Any]:
        """向 LLM 提问并返回原始响应（供决策与交互演示使用）。"""
        if not self.available():
            return {"ok": False, "error": "未配置 OPENAI_API_KEY"}

        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是运行在 openEuler 上的资源管控 Agent，只能通过给定 tools 或白名单 profile "
                        "操作 sched_ext/cgroup/进程。"
                    ),
                },
                {"role": "user", "content": json.dumps({"question": question, "state": state}, ensure_ascii=False)},
            ],
            "temperature": 0.2,
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return {"ok": True, "response": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def create_planner(
    kind: str,
    router: Optional[Router] = None,
    classifier: Optional[Classifier] = None,
    *,
    bandit_state_path: str = "",
):
    normalized = (kind or "rule").lower()
    if normalized == "bandit":
        return BanditPlanner(router, classifier, state_path=bandit_state_path)
    if normalized == "llm":
        return LLMPlanner(router, classifier)
    return RulePlanner(router, classifier)
