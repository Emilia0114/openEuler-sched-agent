import unittest

from schedagent.models import Features
from schedagent.workload.classifier import Classifier


class TestClassifier(unittest.TestCase):
    def setUp(self):
        self.clf = Classifier()

    def test_idle(self):
        feats = Features(cpu_util=0.02, iowait_ratio=0.0, wake_rate=2, target_cpu_pct=0.5, active_tasks=1)
        self.assertEqual(self.clf.classify(feats).label, "idle")

    def test_latency(self):
        feats = Features(
            cpu_util=0.7,
            iowait_ratio=0.0,
            wake_rate=300,
            run_delay_ms=2.5,
            invol_ratio=0.6,
            target_cpu_pct=90,
            active_tasks=3,
        )
        self.assertEqual(self.clf.classify(feats).label, "latency_sensitive")

    def test_throughput(self):
        feats = Features(
            cpu_util=0.95,
            iowait_ratio=0.0,
            wake_rate=3,
            run_delay_ms=0.1,
            invol_ratio=0.05,
            target_cpu_pct=190,
            active_tasks=2,
        )
        self.assertEqual(self.clf.classify(feats).label, "throughput_bound")

    def test_io(self):
        feats = Features(cpu_util=0.4, iowait_ratio=0.35, blocked=4, wake_rate=50, active_tasks=2)
        self.assertEqual(self.clf.classify(feats).label, "io_bound")

    def test_confidence_range(self):
        feats = Features(cpu_util=0.5, wake_rate=50, active_tasks=2)
        cls = self.clf.classify(feats)
        self.assertGreaterEqual(cls.confidence, 0.0)
        self.assertLessEqual(cls.confidence, 1.0)

    def test_custom_thresholds_are_respected(self):
        strict = Classifier(latency_delay=5.0, latency_invol=0.9)
        feats = Features(cpu_util=0.5, wake_rate=10, run_delay_ms=1.0, invol_ratio=0.5, active_tasks=1)
        cls = strict.classify(feats)
        self.assertNotIn("run_delay=", cls.reason)
        self.assertNotIn("invol=", cls.reason)

    def test_ebpf_p99_contributes_to_latency(self):
        feats = Features(cpu_util=0.6, wake_rate=50, ebpf_p99_ms=2.0, active_tasks=2)
        cls = self.clf.classify(feats)
        self.assertEqual(cls.label, "latency_sensitive")
        self.assertIn("ebpf_p99=", cls.reason)


if __name__ == "__main__":
    unittest.main()
