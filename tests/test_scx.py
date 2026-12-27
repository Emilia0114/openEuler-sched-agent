import os
import subprocess
import sys
import tempfile
import time
import unittest

from schedagent.runtime.scx import SYSFS_CANDIDATES, ScxController


class TestScxController(unittest.TestCase):
    def test_sysfs_candidates_include_openeuler_backport_path(self):
        self.assertIn("/sys/kernel/sched_ext", SYSFS_CANDIDATES)
        self.assertIn("/sys/sched_ext", SYSFS_CANDIDATES)

    def test_unload_reaps_own_process_without_hanging(self):
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "scx.pid")
            ctl = ScxController(bin_dir=tmp, pidfile=pidfile)
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            ctl._proc = proc
            with open(pidfile, "w", encoding="utf-8") as fh:
                fh.write(str(proc.pid))

            t0 = time.monotonic()
            res = ctl.unload(timeout=5.0)
            elapsed = time.monotonic() - t0
            self.assertTrue(res.ok)
            self.assertLess(elapsed, 3.0)
            self.assertFalse(os.path.exists(pidfile))
            self.assertIsNotNone(proc.returncode)

    def test_pid_alive_detects_missing_pid(self):
        self.assertFalse(ScxController._pid_alive(9999999))


if __name__ == "__main__":
    unittest.main()
