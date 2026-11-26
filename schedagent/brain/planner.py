"""Agent 决策脑：规则规划器（默认）与可选的 LLM 规划器。"""

from __future__ import annotations

from typing import Any, Dict, Optional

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

    def plan(self, snapshot: Snapshot, window_sec: float = 1.0, scx_available: bool = False) -> Decision:
        feats = extract(snapshot, window_sec)
        classification = self.classifier.classify(feats)
        return self.router.pick(classification, scx_available)

    def explain(self) -> Dict[str, Any]:
        return {"planner": self.name, "routing": self.router.routing}


class LLMPlanner:
    """OpenAI 兼容接口的 LLM 规划器（可选）。

    只需要标准库 urllib，不引入额外依赖。未配置 API 时 :meth:`available` 返回 False，
    上层应回退到 RulePlanner，保证离线环境可复现。
    """

    name = "llm"

    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "gpt-4o-mini",
        timeout: float = 30.0,
    ) -> None:
        import os

        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model or os.environ.get("SCHEDAGENT_LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.api_key)

    def plan(self, snapshot: Snapshot, window_sec: float = 1.0, scx_available: bool = False) -> Decision:
        raise NotImplementedError("LLM 规划器不做自动决策，由 ask() 提供工具调用建议")

    def ask(self, question: str, state: Dict[str, Any], tools: list[Dict[str, Any]]) -> Dict[str, Any]:
        """向 LLM 提问并返回原始响应（供演示/交互使用）。"""
        import json
        import urllib.request

        if not self.available():
            return {"ok": False, "error": "未配置 OPENAI_API_KEY"}

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是运行在 openEuler 上的资源管控 Agent，只能通过给定 tools 操作 sched_ext/"
                        "cgroup/进程。请用 JSON 返回 {reason, tool_calls:[{name, arguments}]}。"
                    ),
                },
                {"role": "user", "content": json.dumps({"question": question, "state": state}, ensure_ascii=False)},
            ],
            "tools": [{"type": "function", "function": t} for t in tools],
            "temperature": 0.2,
        }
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
