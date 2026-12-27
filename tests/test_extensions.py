import unittest

from schedagent.extensions.hooks import NetPolicyHook, SecPolicyHook, extension_status
from schedagent.sensors.cgroup import Cgroup
from schedagent.sensors.ebpf import EbpfSchedSensor
from schedagent.tools import registry


class TestExtensionTools(unittest.TestCase):
    def test_tools_registered(self):
        for name in (
            "ext.status",
            "net.policy",
            "net.stats",
            "net.stop",
            "sec.policy",
            "sec.stats",
            "sec.stop",
            "cgroup.set_memory",
            "cgroup.memory_stats",
            "cgroup.set_io",
            "cgroup.io_stats",
            "cgroup.set_pids",
        ):
            self.assertIn(name, registry)

    def test_ext_status_shape(self):
        status = extension_status()
        self.assertIn("net", status)
        self.assertIn("sec", status)
        self.assertIn("running", status["net"])

    def test_hook_classes(self):
        self.assertEqual(NetPolicyHook.ACTIONS["drop"], 1)
        self.assertEqual(NetPolicyHook.ACTIONS["throttle"], 2)
        self.assertEqual(NetPolicyHook.ACTIONS["monitor"], 0)
        self.assertTrue(SecPolicyHook.name)

    def test_ebpf_sensor_status_shape(self):
        st = EbpfSchedSensor().status()
        self.assertIn("running", st)
        self.assertIn("socket", st)


class TestCgroupResourceApi(unittest.TestCase):
    def test_methods_exist(self):
        cg = Cgroup()
        for name in ("set_memory_limit", "memory_stats", "set_io_throttle", "io_stats", "set_pids_max"):
            self.assertTrue(callable(getattr(cg, name, None)), name)


if __name__ == "__main__":
    unittest.main()
