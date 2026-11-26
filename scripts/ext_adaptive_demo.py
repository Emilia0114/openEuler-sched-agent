#!/usr/bin/env python3
"""拓展自适应演示：Agent 感知网络流量 -> 用 eBPF cgroup_skb hook 下发策略。

场景：目标 cgroup 内同时运行
  - 9000 端口：bulk 传输（两个持续发送的客户端）
  - 9001 端口：交互式请求（每 10ms 一次小请求，测量 RTT）

Agent 读取 eBPF 统计，发现 bulk 端口占用远超交互端口后，决策对 bulk 端口
下发 drop 策略；随后对比交互 RTT 与 bulk 吞吐，验证策略效果。

用法： python3 scripts/ext_adaptive_demo.py
"""

from __future__ import annotations

import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from schedagent.extensions.hooks import NetPolicyHook  # noqa: E402

CG = os.environ.get("SCHEDAGENT_EXT_CG", "/mnt/cgroup2/extdemo")
DURATION = float(os.environ.get("SCHEDAGENT_EXT_DURATION", "6"))

SERVER_CODE = r"""
import os, socket, threading
with open(os.environ["CG"] + "/cgroup.procs", "w") as f:
    f.write(str(os.getpid()))

def sink():
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 9000)); s.listen(32)
    while True:
        c, _ = s.accept()
        threading.Thread(target=lambda c=c: _drain(c), daemon=True).start()

def _drain(c):
    try:
        while c.recv(262144):
            pass
    except OSError:
        pass
    finally:
        c.close()

def echo():
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 9001)); s.listen(32)
    while True:
        c, _ = s.accept()
        threading.Thread(target=lambda c=c: _echo(c), daemon=True).start()

def _echo(c):
    try:
        while True:
            d = c.recv(65536)
            if not d:
                break
            c.sendall(d)
    except OSError:
        pass
    finally:
        c.close()

threading.Thread(target=sink, daemon=True).start()
threading.Thread(target=echo, daemon=True).start()
threading.Event().wait()
"""


class Phase:
    def __init__(self, duration: float):
        self.duration = duration
        self.stop = threading.Event()
        self.bulk_bytes = 0
        self.bulk_lock = threading.Lock()
        self.rtts: list[float] = []

    def bulk(self) -> None:
        payload = b"z" * 262144
        s = socket.socket()
        s.settimeout(2)
        try:
            s.connect(("127.0.0.1", 9000))
            while not self.stop.is_set():
                try:
                    s.sendall(payload)
                    with self.bulk_lock:
                        self.bulk_bytes += len(payload)
                except OSError:
                    break
        finally:
            s.close()

    def interactive(self) -> None:
        s = socket.socket()
        s.settimeout(2)
        try:
            s.connect(("127.0.0.1", 9001))
            while not self.stop.is_set():
                t0 = time.perf_counter()
                try:
                    s.sendall(b"ping")
                    if s.recv(16):
                        self.rtts.append((time.perf_counter() - t0) * 1000)
                except OSError:
                    break
                time.sleep(0.01)
        finally:
            s.close()

    def run(self) -> dict:
        threads = [threading.Thread(target=self.bulk) for _ in range(2)]
        threads.append(threading.Thread(target=self.interactive))
        for t in threads:
            t.start()
        time.sleep(self.duration)
        self.stop.set()
        for t in threads:
            t.join(timeout=3)
        rtts = sorted(self.rtts)
        return {
            "duration_sec": self.duration,
            "bulk_mb_s": round(self.bulk_bytes / self.duration / 1024 / 1024, 2),
            "interactive_samples": len(rtts),
            "rtt_p50_ms": round(statistics.median(rtts), 3) if rtts else 0,
            "rtt_p99_ms": round(rtts[int(len(rtts) * 0.99)] if rtts else 0, 3),
            "rtt_max_ms": round(max(rtts), 3) if rtts else 0,
        }


def main() -> int:
    os.makedirs(CG, exist_ok=True)
    server = subprocess.Popen([sys.executable, "-c", SERVER_CODE], env={**os.environ, "CG": CG})
    time.sleep(0.5)

    hook = NetPolicyHook()
    hook.set_policy(CG, "monitor")
    result: dict = {}

    try:
        before = Phase(DURATION).run()
        stats_before = hook.stats()
        ports = {p["port"]: p for p in stats_before.get("ports", [])}
        bulk_bytes = ports.get(9000, {}).get("bytes", 0)
        interactive_bytes = ports.get(9001, {}).get("bytes", 0)

        decision = "monitor"
        reason = "bulk 流量未显著超过交互流量"
        if bulk_bytes > max(interactive_bytes * 5, 1024 * 1024):
            decision = "drop 9000"
            reason = (
                f"检测到 bulk 端口 9000 占用 {bulk_bytes} 字节，"
                f"交互端口 9001 仅 {interactive_bytes} 字节，对 bulk 端口下发 drop"
            )
            hook.set_policy(CG, "drop", port=9000)

        after = Phase(DURATION).run()
        stats_after = hook.stats()

        result.update(
            {
                "cgroup": CG,
                "before": before,
                "after": after,
                "decision": decision,
                "reason": reason,
                "stats_before": {"ingress": stats_before.get("ingress"), "egress": stats_before.get("egress")},
                "stats_after": {"ingress": stats_after.get("ingress"), "egress": stats_after.get("egress")},
            }
        )
        improved = after["rtt_p99_ms"] < before["rtt_p99_ms"] * 1.1
        bulk_cut = after["bulk_mb_s"] < before["bulk_mb_s"] * 0.5
        result["ok"] = decision != "monitor" and improved and bulk_cut
    finally:
        hook.stop()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()

    print("RESULT " + json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
