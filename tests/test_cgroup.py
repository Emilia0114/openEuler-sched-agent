import os
import tempfile
import unittest

from schedagent.sensors.cgroup import Cgroup, cgroup_key, controller_dir, cgroup_version, resolve_cgroup, same_cgroup


class TestCgroupResolve(unittest.TestCase):
    def test_same_cgroup_empty_target(self):
        self.assertTrue(same_cgroup("", ""))
        self.assertTrue(same_cgroup("/foo", ""))

    def test_same_cgroup_missing_task(self):
        self.assertFalse(same_cgroup("", "/sys/fs/cgroup"))

    def test_resolve_absolute_existing(self):
        path = resolve_cgroup("/sys/fs/cgroup")
        self.assertTrue(os.path.isdir(path))

    def test_resolve_relative_name_fallback(self):
        # 不存在的名字原样返回，不抛异常
        self.assertEqual(resolve_cgroup("no_such_group_xyz"), "no_such_group_xyz")

    def test_version(self):
        self.assertIn(cgroup_version(), (1, 2))

    def test_controller_dir_returns_dir_or_none(self):
        path = controller_dir("cpu")
        if path is not None:
            self.assertTrue(os.path.isdir(path))

    def test_cgroup_key(self):
        self.assertEqual(cgroup_key(""), "")
        self.assertTrue(cgroup_key("/sys/fs/cgroup").startswith("/"))

    def test_io_stats_parses_v2_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "io.stat"), "w", encoding="utf-8") as fh:
                fh.write("253:0 rbytes=1024 wbytes=2048 rios=3 wios=4 dbytes=0 dios=0\n")
            stats = Cgroup().io_stats(tmp)
            self.assertEqual(stats["bytes"], 3072)

    def test_procfs_prefers_v1_cpu_over_hybrid_v2_root(self):
        from unittest.mock import patch
        from schedagent.sensors.procfs import Procfs

        fake_stat = "1234 (latprobe) S 1 1 1 0 -1 0 0 0 0 0 10 20 0 0 20 0 1 0 0 0 100 0"
        fake_status = "voluntary_ctxt_switches:\t500\nnonvoluntary_ctxt_switches:\t10\n"
        fake_schedstat = "1000 2000 3"
        fake_cgroup = "7:cpu,cpuacct:/schedagent_demo\n1:name=systemd:/system.slice/sshd.service\n0::/\n"

        def fake_read(path, default=""):
            if path.endswith("/stat"):
                return fake_stat
            if path.endswith("/status"):
                return fake_status
            if path.endswith("/schedstat"):
                return fake_schedstat
            if path.endswith("/cgroup"):
                return fake_cgroup
            return default

        with patch("schedagent.sensors.procfs.read_text", side_effect=fake_read):
            raw = Procfs()._scan_task(1234)
        self.assertIsNotNone(raw)
        self.assertEqual(raw["cgroup"], "/schedagent_demo")


if __name__ == "__main__":
    unittest.main()
