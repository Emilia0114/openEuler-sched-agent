import os
import tempfile
import unittest
from unittest.mock import patch

from schedagent.brain.planner import BanditPlanner, LLMPlanner, create_planner
from schedagent.config import AgentConfig
from schedagent.loop.controller import AdaptiveLoop
from schedagent.models import ApplyResult, Classification, Features, Measurement, Snapshot
from schedagent.policy.router import Router


class _FakeScx:
    def __init__(self, available: bool = True):
        self._avail = available
        self.loaded = []
        self.unloaded = 0

    def available(self):
        return self._avail

    def load(self, name, args=None):
        self.loaded.append((name, list(args or [])))
        return ApplyResult(ok=True, scheduler=name, details={"args": list(args or [])})

    def unload(self):
        self.unloaded += 1
        return ApplyResult(ok=True, scheduler="none", details={"stopped": True})

    def state(self):
        from schedagent.models import ScxState

        return ScxState(supported=self._avail, state="disabled")


class TestPlanners(unittest.TestCase):
    def test_bandit_explores_then_exploits_and_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "bandit.json")
            p1 = BanditPlanner(Router(), state_path=state_path)
            cls = Classification(label="latency_sensitive", confidence=0.9, reason="test")
            snap = Snapshot()

            first = p1.plan(snap, scx_available=True, classification=cls)
            self.assertIn("explore", first.reason)
            p1.observe("latency_sensitive", first.profile.name, 0.9)

            # 把其余候选都记为低收益
            for name in ("latency", "latency_auto", "balanced", "scx_simple"):
                if name != first.profile.name:
                    p1.observe("latency_sensitive", name, 0.05)

            # 重新加载后应仍保留统计并偏向高收益策略
            p2 = BanditPlanner(Router(), state_path=state_path)
            chosen = p2.plan(snap, scx_available=True, classification=cls)
            self.assertEqual(chosen.profile.name, first.profile.name)
            self.assertIn("ucb", chosen.reason)

    def test_llm_fallback_without_api_key(self):
        llm = LLMPlanner(Router(), api_key="")
        cls = Classification(label="latency_sensitive", confidence=0.9, reason="test")
        dec = llm.plan(Snapshot(), scx_available=True, classification=cls)
        self.assertEqual(dec.profile.name, "latency")
        self.assertIn("回退规则", dec.reason)

    def test_llm_safety_gate_blocks_illegal_profile(self):
        llm = LLMPlanner(Router(), api_key="dummy-key")
        cls = Classification(label="latency_sensitive", confidence=0.9, reason="test")
        fake_resp = {
            "ok": True,
            "response": {
                "choices": [{"message": {"content": '{"profile": "rm_rf_invalid", "reason": "bad"}'}}]
            },
        }
        with patch.object(llm, "ask", return_value=fake_resp):
            dec = llm.plan(Snapshot(), scx_available=True, classification=cls)
        self.assertEqual(dec.profile.name, "latency")
        self.assertIn("Safety Gate", dec.reason)

    def test_create_planner_factory(self):
        self.assertEqual(create_planner("rule").name, "rule")
        self.assertEqual(create_planner("bandit").name, "bandit")
        self.assertEqual(create_planner("llm").name, "llm")


class TestAdaptiveLoop(unittest.TestCase):
    def _make_loop(self, tmp: str, *, keep_best: bool = False, dry_run: bool = False, planner: str = "rule"):
        cfg = AgentConfig(
            log_dir=tmp,
            result_dir=tmp,
            bench="latency",
            window_sec=1.0,
            bench_duration_sec=1.0,
            settle_sec=0.0,
            interval_sec=0.1,
            improvement_threshold=0.05,
            keep_best=keep_best,
            dry_run=dry_run,
            planner=planner,
            bandit_state_path=os.path.join(tmp, "bandit.json"),
        )
        loop = AdaptiveLoop(cfg)
        fake_scx = _FakeScx(available=True)
        loop.scx = fake_scx
        loop.applier.scx = fake_scx
        return loop, fake_scx

    def test_kept_and_keep_best_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            lat_feats = Features(cpu_util=0.7, wake_rate=120.0, run_delay_ms=1.5, invol_ratio=0.4, active_tasks=2)
            m_before = Measurement("baseline", Snapshot(), lat_feats, {"bench": "latency", "p99_ms": 2.0}, 1.0)
            m_after = Measurement("after", Snapshot(), lat_feats, {"bench": "latency", "p99_ms": 0.2}, 1.0)

            loop1, scx1 = self._make_loop(tmp, keep_best=True)
            with patch.object(loop1, "measure", side_effect=[m_before, m_after]):
                rec = loop1.run_once(1, duration=1.0)
            self.assertTrue(rec.kept)
            self.assertIn("已保留最优策略", rec.note)
            # 仅启动前 baseline unload 一次，轮末保留不卸载
            self.assertEqual(scx1.unloaded, 1)

            loop2, scx2 = self._make_loop(tmp, keep_best=False)
            with patch.object(loop2, "measure", side_effect=[m_before, m_after]):
                rec2 = loop2.run_once(1, duration=1.0)
            self.assertTrue(rec2.kept)
            # 批处理模式轮末会清理卸载
            self.assertGreaterEqual(scx2.unloaded, 2)

    def test_rollback_when_below_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            thr_feats = Features(cpu_util=0.95, wake_rate=2.0, invol_ratio=0.05, active_tasks=2)
            m_before = Measurement("baseline", Snapshot(), thr_feats, {"bench": "throughput", "ops_per_sec": 100.0}, 1.0)
            m_after = Measurement("after", Snapshot(), thr_feats, {"bench": "throughput", "ops_per_sec": 101.0}, 1.0)

            loop, _scx = self._make_loop(tmp, keep_best=True)
            with patch.object(loop, "measure", side_effect=[m_before, m_after]):
                rec = loop.run_once(1, duration=1.0)
            self.assertFalse(rec.kept)
            self.assertIn("回滚", rec.note)

    def test_dry_run_does_not_mutate_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            lat_feats = Features(cpu_util=0.7, wake_rate=120.0, run_delay_ms=1.5, invol_ratio=0.4, active_tasks=2)
            m_before = Measurement("baseline", Snapshot(), lat_feats, {"bench": "latency", "p99_ms": 2.0}, 1.0)

            loop, scx = self._make_loop(tmp, dry_run=True)
            with patch.object(loop, "measure", return_value=m_before):
                rec = loop.run_once(1, duration=1.0)
            self.assertEqual(scx.loaded, [])
            self.assertEqual(scx.unloaded, 0)
            self.assertTrue(rec.applied.details.get("dry_run"))
            self.assertIn("dry-run", rec.note)


if __name__ == "__main__":
    unittest.main()
