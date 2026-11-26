#!/usr/bin/env python3
"""cgroup 块设备 IO 限速自测：对比限速前后的写吞吐。

注意：virtio-blk 上 blkio throttle 需要写整盘 major:minor（如 253:0），
写分区号会返回 ENODEV，脚本会自动从 /proc/partitions 推导。

用法： python3 scripts/test_io_control.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from schedagent.sensors.cgroup import Cgroup  # noqa: E402

CG = os.environ.get("SCHEDAGENT_IO_CG", "/sys/fs/cgroup/blkio/iodemo")
FILE = "/root/iodemo.bin"
SIZE_MB = 32

DD_CODE = r"""
import os, sys
open(os.environ["CG"] + "/cgroup.procs", "w").write(str(os.getpid()))
os.execvp("dd", ["dd", "if=/dev/zero", "of=" + os.environ["TARGET"],
                 "bs=1M", "count=" + os.environ["COUNT"], "oflag=direct", "status=none"])
"""


def root_block_device() -> str:
    """返回根文件系统所在整盘的 major:minor。"""
    src = subprocess.check_output(["findmnt", "-n", "-o", "SOURCE", "/"], text=True).strip()
    name = os.path.basename(src)
    disk = name.rstrip("0123456789")
    rows = [line.split() for line in open("/proc/partitions", encoding="utf-8") if line.strip()]
    for wanted in (disk, name):
        for fields in rows:
            if len(fields) == 4 and fields[3] == wanted:
                return f"{fields[0]}:{fields[1]}"
    return ""


def dd_run() -> tuple[float, bool]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-c", DD_CODE],
        env={**os.environ, "CG": CG, "TARGET": FILE, "COUNT": str(SIZE_MB)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    dt = time.perf_counter() - t0
    return dt, proc.returncode == 0


def main() -> int:
    os.makedirs(CG, exist_ok=True)
    cg = Cgroup()
    device = os.environ.get("SCHEDAGENT_IO_DEV") or root_block_device()
    result: dict = {"device": device}

    # 先清除可能残留的限速，保证基线干净
    cg.set_io_throttle(CG, device, 0, 0)
    time.sleep(0.2)

    base_t, base_ok = dd_run()
    result["baseline_sec"] = round(base_t, 3)
    result["baseline_mb_s"] = round(SIZE_MB / base_t, 1) if base_t else 0

    cg.set_io_throttle(CG, device, write_bps=10 * 1024 * 1024)  # 10 MB/s
    time.sleep(0.2)
    thr_t, thr_ok = dd_run()
    result["throttled_sec"] = round(thr_t, 3)
    result["throttled_mb_s"] = round(SIZE_MB / thr_t, 1) if thr_t else 0

    cg.set_io_throttle(CG, device, 0, 0)  # 清除限速
    time.sleep(0.2)
    free_t, free_ok = dd_run()
    result["cleared_sec"] = round(free_t, 3)
    result["cleared_mb_s"] = round(SIZE_MB / free_t, 1) if free_t else 0

    try:
        os.unlink(FILE)
    except OSError:
        pass

    result["ok"] = (
        base_ok
        and thr_ok
        and free_ok
        and result["baseline_mb_s"] > 20
        and result["throttled_mb_s"] < result["baseline_mb_s"] * 0.5
        and result["cleared_mb_s"] > result["throttled_mb_s"] * 1.5
    )
    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
