import unittest

from schedagent.models import Classification, Features
from schedagent.policy.profiles import default_profiles
from schedagent.policy.router import Router


def cls(label: str) -> Classification:
    return Classification(label=label, confidence=0.9, reason="test")


class TestRouter(unittest.TestCase):
    def test_routes_with_scx(self):
        router = Router()
        self.assertEqual(router.pick(cls("latency_sensitive"), True).profile.name, "latency")
        self.assertEqual(router.pick(cls("throughput_bound"), True).profile.name, "throughput")
        self.assertEqual(router.pick(cls("idle"), True).profile.name, "baseline")

    def test_fallback_without_scx(self):
        router = Router()
        decision = router.pick(cls("latency_sensitive"), False)
        self.assertEqual(decision.profile.name, "latency_fallback")
        self.assertEqual(decision.profile.scheduler, "none")

    def test_unknown_label(self):
        router = Router()
        decision = router.pick(cls("no_such_label"), True)
        self.assertEqual(decision.profile.name, "baseline")

    def test_profiles_have_unique_names(self):
        profiles = default_profiles()
        for name, profile in profiles.items():
            self.assertEqual(name, profile.name)

    def test_latency_profile_boosts_probe(self):
        profile = default_profiles()["latency"]
        self.assertIn("--boost", profile.args)
        self.assertEqual(profile.task_comm, "latprobe")


if __name__ == "__main__":
    unittest.main()
