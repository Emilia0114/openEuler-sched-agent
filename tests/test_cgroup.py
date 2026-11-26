import os
import unittest

from schedagent.sensors.cgroup import cgroup_key, controller_dir, cgroup_version, resolve_cgroup, same_cgroup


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


if __name__ == "__main__":
    unittest.main()
