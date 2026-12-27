import json
import os
import tempfile
import unittest

from schedagent.bench.runner import score_of
from schedagent.tools import registry
from schedagent.tools.base import invoke
from schedagent.tools.skills import load_skills, run_skill


class TestTools(unittest.TestCase):
    def test_registry_has_core_tools(self):
        for name in (
            "system.status",
            "sensor.snapshot",
            "scx.list",
            "bench.run",
            "profile.list",
            "ebpf.sched_lat",
            "planner.explain",
        ):
            self.assertIn(name, registry)

    def test_system_status_runs(self):
        result = invoke("system.status")
        self.assertIn("kernel", result)
        self.assertIn("sched_ext", result)

    def test_unknown_tool_raises(self):
        with self.assertRaises(KeyError):
            invoke("no.such.tool")

    def test_schema_shape(self):
        for schema in registry.schemas():
            self.assertIn("name", schema)
            self.assertIn("parameters", schema)
            json.dumps(schema)


class TestSkills(unittest.TestCase):
    def test_load_and_dry_run(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        skills = load_skills(os.path.join(root, "skills"))
        self.assertIn("inspect", skills)
        results = run_skill(skills["inspect"], {"cgroup": "/demo"}, dry_run=True)
        self.assertEqual(results[0]["tool"], "system.status")
        self.assertEqual(results[1]["args"]["target_cgroup"], "/demo")

        # 省略参数时应解析默认占位值 {{cgroup|}} -> ""
        results_default = run_skill(skills["inspect"], {}, dry_run=True)
        self.assertEqual(results_default[1]["args"]["target_cgroup"], "")
        self.assertIn("low_latency", skills)
        lat_default = run_skill(skills["low_latency"], {}, dry_run=True)
        self.assertEqual(lat_default[1]["args"]["duration"], "10")


class TestScore(unittest.TestCase):
    def test_latency_score(self):
        score, higher_better = score_of({"bench": "latency", "p99_ms": 2.0})
        self.assertEqual(score, -2.0)
        self.assertTrue(higher_better)

    def test_mixed_score(self):
        score, higher_better = score_of({"bench": "mixed", "p99_ms": 3.5})
        self.assertEqual(score, -3.5)
        self.assertTrue(higher_better)

    def test_throughput_score(self):
        score, _ = score_of({"bench": "throughput", "ops_per_sec": 1000.0})
        self.assertEqual(score, 1000.0)


if __name__ == "__main__":
    unittest.main()
