"""eBPF 策略 hook 的用户态控制：网络（cgroup_skb）与安全（LSM）。

每个 hook 是一个独立守护进程（build/bpf/net_policy、sec_policy），
通过 Unix socket 接收策略命令；本模块负责启动/复用/下发/停止。
"""

from __future__ import annotations

import json
import os
import select
import signal
import socket
import subprocess
from typing import Any, Optional

from ..log import get_logger

log = get_logger("hooks")

RUN_DIR = "/run"
NET_BIN = "build/bpf/net_policy"
SEC_BIN = "build/bpf/sec_policy"
NET_SOCK = "/run/schedagent-net.sock"
SEC_SOCK = "/run/schedagent-sec.sock"
NET_STATE = "/run/schedagent-net.json"
SEC_STATE = "/run/schedagent-sec.json"
CGROUP2_MOUNT = "/mnt/cgroup2"


def ensure_cgroup2(mount: str = CGROUP2_MOUNT) -> str:
    """确保 cgroup v2 统一层级已挂载（cgroup_skb hook 需要 v2 cgroup）。"""
    if os.path.ismount(mount):
        return mount
    os.makedirs(mount, exist_ok=True)
    subprocess.run(["mount", "-t", "cgroup2", "none", mount], capture_output=True, text=True, check=False)
    return mount


class HookError(RuntimeError):
    pass


class _Daemon:
    binary = ""
    socket_path = ""
    state_path = ""
    name = "hook"

    # ------------------------------------------------------------ 基元
    def _request(self, line: str, timeout: float = 5.0) -> dict:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(self.socket_path)
            sock.sendall((line + "\n").encode())
            sock.shutdown(socket.SHUT_WR)
            buf = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        finally:
            sock.close()
        if not buf:
            raise HookError(f"{self.name}: 空响应")
        return json.loads(buf.decode())

    def alive(self) -> bool:
        if not os.path.exists(self.socket_path):
            return False
        try:
            self._request("STATS", timeout=1.0)
            return True
        except (OSError, HookError, json.JSONDecodeError):
            return False

    def _read_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_state(self, state: dict) -> None:
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)

    def start(self, argv: list[str], wait_sec: float = 5.0) -> None:
        path = os.path.abspath(self.binary)
        if not os.access(path, os.X_OK):
            raise HookError(f"缺少 {self.binary}，请先运行 scripts/build_bpf.sh")
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass
        proc = subprocess.Popen(
            [path, *argv],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        ready, _, _ = select.select([proc.stdout], [], [], wait_sec)
        line = proc.stdout.readline().strip() if ready else ""
        if line != "READY":
            rest = proc.stdout.read(500) if proc.stdout else ""
            proc.kill()
            raise HookError(f"{self.name} 启动失败: {line} {rest}".strip())
        self._write_state({"pid": proc.pid, "argv": argv})
        log.info("%s 已启动 pid=%s argv=%s", self.name, proc.pid, argv)

    def stop(self) -> dict:
        state = self._read_state()
        if self.alive():
            try:
                self._request("STOP")
            except (OSError, HookError):
                pass
        pid = state.get("pid")
        if isinstance(pid, int):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for path in (self.socket_path, self.state_path):
            try:
                os.unlink(path)
            except OSError:
                pass
        return {"ok": True, "stopped": bool(state)}


class NetPolicyHook(_Daemon):
    """cgroup_skb 网络策略：统计 + drop + 令牌桶限速。"""

    binary = NET_BIN
    socket_path = NET_SOCK
    state_path = NET_STATE
    name = "net_policy"

    ACTIONS = {"monitor": 0, "drop": 1, "throttle": 2}

    def ensure(self, cgroup: str) -> None:
        if cgroup.startswith(CGROUP2_MOUNT):
            ensure_cgroup2()
        state = self._read_state()
        if self.alive() and state.get("cgroup") == cgroup:
            return
        if self.alive():
            self.stop()
        self.start(["--cgroup", cgroup, "--socket", self.socket_path])
        state = self._read_state()
        state["cgroup"] = cgroup
        self._write_state(state)

    def set_policy(self, cgroup: str, action: str, port: int = 0, rate_bps: int = 0) -> dict:
        if action not in self.ACTIONS:
            raise HookError(f"未知 action: {action}")
        self.ensure(cgroup)
        return self._request(f"SET {self.ACTIONS[action]} {port} {rate_bps}")

    def stats(self) -> dict:
        if not self.alive():
            return {"ok": False, "error": "net hook 未运行"}
        return self._request("STATS")

    def status(self) -> dict:
        state = self._read_state()
        return {"running": self.alive(), "cgroup": state.get("cgroup", ""), "pid": state.get("pid")}


class SecPolicyHook(_Daemon):
    """eBPF LSM：拒绝目标 cgroup 执行指定 inode 的程序。"""

    binary = SEC_BIN
    socket_path = SEC_SOCK
    state_path = SEC_STATE
    name = "sec_policy"

    def ensure(self) -> None:
        if self.alive():
            return
        self.start(["--socket", self.socket_path])

    def set_policy(self, target_path: str, cgroup: str, deny: bool) -> dict:
        self.ensure()
        cg = cgroup or "-"
        return self._request(f"SET {target_path} {cg} {1 if deny else 0}")

    def stats(self) -> dict:
        if not self.alive():
            return {"ok": False, "error": "sec hook 未运行"}
        return self._request("STATS")

    def status(self) -> dict:
        state = self._read_state()
        return {"running": self.alive(), "pid": state.get("pid")}


def extension_status() -> dict:
    return {
        "net": NetPolicyHook().status(),
        "sec": SecPolicyHook().status(),
    }
