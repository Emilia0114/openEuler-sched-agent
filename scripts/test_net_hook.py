#!/usr/bin/env python3
"""eBPF 网络策略 hook 的端到端自测。

流程：
  1. 在目标 cgroup 内启动 TCP echo 服务（9000/9001）；
  2. 基线：两个端口都能正常收发；
  3. 下发 drop 9000：9000 连接失败/超时，9001 仍正常；
  4. 下发 throttle 9000（限速）：9000 传输速率明显下降；
  5. 读取 STATS 校验 eBPF 统计。

用法： python3 scripts/test_net_hook.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from schedagent.extensions.hooks import ensure_cgroup2  # noqa: E402

CG = os.environ.get("SCHEDAGENT_NET_CG", "/mnt/cgroup2/netdemo")
SOCK = "/run/schedagent-net.sock"
DAEMON = os.path.join(ROOT, "build/bpf/net_policy")

SERVER_CODE = r"""
import os, socket, threading, sys
# 先把自己放进 cgroup v2，保证后续创建的 socket 归属该 cgroup
with open(os.environ["SCHEDAGENT_NET_CG"] + "/cgroup.procs", "w") as _fh:
    _fh.write(str(os.getpid()))

def serve(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(16)
    while True:
        c, _ = s.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()

def handle(c):
    try:
        while True:
            data = c.recv(65536)
            if not data:
                break
            c.sendall(data)
    except OSError:
        pass
    finally:
        c.close()

for p in (9000, 9001):
    threading.Thread(target=serve, args=(p,), daemon=True).start()
threading.Event().wait()
"""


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


def tcp_roundtrip(port: int, size: int = 32, timeout: float = 2.0) -> float:
    s = socket.socket()
    s.settimeout(timeout)
    t0 = time.perf_counter()
    s.connect(("127.0.0.1", port))
    s.sendall(b"x" * size)
    got = 0
    while got < size:
        data = s.recv(65536)
        if not data:
            raise RuntimeError("connection closed")
        got += len(data)
    dt = time.perf_counter() - t0
    s.close()
    return dt


def throughput(port: int, size: int = 2 * 1024 * 1024) -> float:
    s = socket.socket()
    s.settimeout(10)
    s.connect(("127.0.0.1", port))
    payload = b"y" * 65536
    sent = 0
    t0 = time.perf_counter()
    while sent < size:
        n = min(len(payload), size - sent)
        s.sendall(payload[:n])
        sent += n
    # 等待服务端回显完
    got = 0
    while got < sent:
        data = s.recv(65536)
        if not data:
            break
        got += len(data)
    dt = time.perf_counter() - t0
    s.close()
    return sent / dt / 1024  # KiB/s


def main() -> int:
    ensure_cgroup2()
    os.makedirs(CG, exist_ok=True)
    os.makedirs("/run", exist_ok=True)
    if os.path.exists(SOCK):
        os.unlink(SOCK)

    if not os.access(DAEMON, os.X_OK):
        print(f"缺少 {DAEMON}，请先运行 scripts/build_bpf.sh")
        return 1

    daemon = subprocess.Popen(
        [DAEMON, "--cgroup", CG, "--socket", SOCK],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    if daemon.stdout.readline().strip() != "READY":
        print("net_policy 启动失败")
        daemon.kill()
        return 1

    server = subprocess.Popen(
        [sys.executable, "-c", SERVER_CODE],
        env={**os.environ, "SCHEDAGENT_NET_CG": CG},
    )
    time.sleep(0.5)

    result = {}
    try:
        result["baseline_9000_ms"] = round(tcp_roundtrip(9000) * 1000, 3)
        result["baseline_9001_ms"] = round(tcp_roundtrip(9001) * 1000, 3)

        print("apply drop 9000:", cmd("SET 1 9000 0"))
        try:
            tcp_roundtrip(9000, timeout=1.5)
            result["drop_9000"] = "NOT_BLOCKED"
        except (socket.timeout, ConnectionError, OSError) as exc:
            result["drop_9000"] = f"blocked({type(exc).__name__})"
        result["after_drop_9001_ms"] = round(tcp_roundtrip(9001) * 1000, 3)

        print("apply throttle 9000:", cmd("SET 2 9000 8000000"))
        time.sleep(0.2)
        result["throttled_kib_s"] = round(throughput(9000), 1)
        print("reset monitor:", cmd("SET 0 0 0"))
        time.sleep(0.2)
        result["unthrottled_kib_s"] = round(throughput(9000), 1)

        stats = cmd("STATS")
        result["stats_ingress_bytes"] = stats.get("ingress", {}).get("bytes")
        result["stats_ports"] = stats.get("ports")
        result["ok"] = (
            result["baseline_9000_ms"] < 200
            and result["drop_9000"].startswith("blocked")
            and result["throttled_kib_s"] < result["unthrottled_kib_s"] * 0.8
        )
    finally:
        try:
            cmd("STOP")
        except OSError:
            pass
        daemon.wait(timeout=5)
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()

    print("RESULT " + json.dumps(result, ensure_ascii=False))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
