#!/usr/bin/env python3
"""eBPF LSM 安全策略 hook 的端到端自测。

同时验证 tmpfs（major=0）与物理/虚拟磁盘文件系统（major>0，覆盖 s_dev MKDEV 编码）两类目标文件：
  1. cgroup 外执行 -> 期望成功（rc=0）；
  2. 下发策略后 cgroup 内执行 -> 期望 EPERM；
  3. 清除策略后 cgroup 内执行 -> 期望成功（rc=0）；
  4. 校验拒绝计数。

用法： python3 scripts/test_sec_hook.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from schedagent.extensions.hooks import ensure_cgroup2  # noqa: E402

CG = os.environ.get("SCHEDAGENT_SEC_CG", "/mnt/cgroup2/secdemo")
SOCK = "/run/schedagent-sec.sock"
DAEMON = os.path.join(ROOT, "build/bpf/sec_policy")
TARGET_TMPFS = "/tmp/schedagent-demo/deny_target"
TARGET_DISK = "/var/tmp/schedagent-deny-disk"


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


def test_one(target: str) -> dict:
    shutil.copy("/bin/true", target)
    os.chmod(target, 0o755)
    st = os.stat(target)
    outside = subprocess.run([target], capture_output=True, text=True)
    set_reply = cmd(f"SET {target} {CG} 1")
    inside = run_in_cgroup([target])
    cmd(f"SET {target} {CG} 0")
    inside_after = run_in_cgroup([target])
    return {
        "target": target,
        "st_major": os.major(st.st_dev),
        "st_minor": os.minor(st.st_dev),
        "outside_rc": outside.returncode,
        "set_policy": set_reply,
        "inside_rc": inside.returncode,
        "inside_err": inside.stderr.strip()[-120:],
        "inside_after_clear_rc": inside_after.returncode,
        "ok": (
            outside.returncode == 0
            and inside.returncode != 0
            and "Permission" in inside.stderr
            and inside_after.returncode == 0
        ),
    }


def main() -> int:
    ensure_cgroup2()
    os.makedirs("/tmp/schedagent-demo", exist_ok=True)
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

    result: dict = {}
    try:
        tmpfs_res = test_one(TARGET_TMPFS)
        disk_res = test_one(TARGET_DISK)
        stats = cmd("STATS")
        result = {
            "tmpfs": tmpfs_res,
            "disk": disk_res,
            "denials": stats.get("denials"),
            "ok": bool(tmpfs_res["ok"] and disk_res["ok"] and (stats.get("denials") or 0) >= 2),
        }
        print("RESULT " + json.dumps(result, ensure_ascii=False))
    finally:
        try:
            cmd("STOP")
        except OSError:
            pass
        daemon.wait(timeout=5)
        for path in (TARGET_DISK,):
            try:
                os.unlink(path)
            except OSError:
                pass

    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
