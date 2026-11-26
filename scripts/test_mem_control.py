#!/usr/bin/env python3
"""cgroup 内存资源控制自测：先触发 OOM，再由 Agent 提高限制后让负载成功运行。

用法： python3 scripts/test_mem_control.py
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

CG = os.environ.get("SCHEDAGENT_MEM_CG", "/sys/fs/cgroup/memory/memdemo")
MB = 1024 * 1024

ALLOC_CODE = r"""
import os, sys, time
open(os.environ["CG"] + "/cgroup.procs", "w").write(str(os.getpid()))
size = int(sys.argv[1]) * 1024 * 1024
buf = bytearray(size)
for i in range(0, size, 4096):
    buf[i] = 1
time.sleep(2)
print("ok", size)
"""


def run_alloc(size_mb: int, timeout: float = 15.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", ALLOC_CODE, str(size_mb)],
        env={**os.environ, "CG": CG},
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def main() -> int:
    os.makedirs(CG, exist_ok=True)
    cg = Cgroup()
    result = {}

    # 1) 128MB 限制下申请 220MB -> 应被 OOM kill
    cg.set_memory_limit(CG, 128 * MB)
    time.sleep(0.2)
    proc = run_alloc(220)
    stats = cg.memory_stats(CG)
    result["tight_rc"] = proc.returncode
    result["tight_signal"] = -proc.returncode if proc.returncode < 0 else 0
    result["failcnt_after_oom"] = stats.get("failcnt", 0)
    result["tight_ok"] = proc.returncode != 0

    # 2) Agent 依据内存压力提高限制 -> 应成功
    cg.set_memory_limit(CG, 512 * MB, soft_bytes=384 * MB)
    time.sleep(0.2)
    proc2 = run_alloc(220)
    stats2 = cg.memory_stats(CG)
    result["raised_rc"] = proc2.returncode
    result["limit_after_mb"] = round(stats2.get("limit_bytes", 0) / MB)
    result["raised_ok"] = proc2.returncode == 0
    result["ok"] = result["tight_ok"] and result["raised_ok"]

    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
