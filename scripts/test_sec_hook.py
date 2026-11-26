#!/usr/bin/env python3
"""eBPF LSM 安全策略 hook 的端到端自测。

流程：
  1. 准备被保护的可执行文件（/tmp/schedagent-demo/deny_target）；
  2. 下发策略：只拒绝目标 cgroup 内进程 exec 该文件；
  3. cgroup 内执行 -> 期望 EPERM；
  4. cgroup 外执行 -> 期望成功；
  5. 清除策略后 cgroup 内执行 -> 期望成功；
  6. 读取拒绝计数。

用法： python3 scripts/test_sec_hook.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CG = os.environ.get("SCHEDAGENT_SEC_CG", "/mnt/cgroup2/secdemo")
SOCK = "/run/schedagent-sec.sock"
DAEMON = os.path.join(ROOT, "build/bpf/sec_policy")
TARGET = "/tmp/schedagent-demo/deny_target"


def cmd(line: str) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(SOCK)
    s.sendall((line + "\n").encode())
    s.shutdown(socket.SHUT_WR)
    buf = b""
    while True:
        chunk = s.recv(4096)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf.decode())


def run_in_cgroup(argv: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    """启动子进程并先把它放进 cgroup，再 exec 目标程序。"""
    launcher = (
        "import os,sys\n"
        f"open({CG!r} + '/cgroup.procs','w').write(str(os.getpid()))\n"
        "os.execv(sys.argv[1], sys.argv[1:])\n"
    )
    return subprocess.run([sys.executable, "-c", launcher, *argv], capture_output=True, text=True, timeout=timeout)


def main() -> int:
    os.makedirs("/tmp/schedagent-demo", exist_ok=True)
    shutil.copy("/bin/true", TARGET)
    os.chmod(TARGET, 0o755)
    os.makedirs(CG, exist_ok=True)
    if os.path.exists(SOCK):
        os.unlink(SOCK)

    if not os.access(DAEMON, os.X_OK):
        print(f"缺少 {DAEMON}，请先运行 scripts/build_bpf.sh")
        return 1

    daemon = subprocess.Popen(
        [DAEMON, "--socket", SOCK],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    line = daemon.stdout.readline().strip()
    if line != "READY":
        print("sec_policy 启动失败:", line)
        daemon.kill()
        return 1

    result = {}
    try:
        outside = subprocess.run([TARGET], capture_output=True, text=True)
        result["outside_rc"] = outside.returncode

        set_reply = cmd(f"SET {TARGET} {CG} 1")
        result["set_policy"] = set_reply
        inside = run_in_cgroup([TARGET])
        result["inside_rc"] = inside.returncode
        result["inside_err"] = inside.stderr.strip()[-120:]

        # 清除策略后可执行
        cmd(f"SET {TARGET} {CG} 0")
        inside2 = run_in_cgroup([TARGET])
        result["inside_after_clear_rc"] = inside2.returncode

        stats = cmd("STATS")
        result["denials"] = stats.get("denials")
        result["ok"] = (
            result["outside_rc"] == 0
            and result["inside_rc"] != 0
            and "Permission" in result["inside_err"]
            and result["inside_after_clear_rc"] == 0
            and (result["denials"] or 0) >= 1
        )
        print("RESULT " + json.dumps(result, ensure_ascii=False))
    finally:
        try:
            cmd("STOP")
        except OSError:
            pass
        daemon.wait(timeout=5)

    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
