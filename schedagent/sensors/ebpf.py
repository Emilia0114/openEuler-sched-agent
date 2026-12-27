"""eBPF 调度唤醒延迟感知器客户端（对应 build/bpf/sched_lat）。"""

from __future__ import annotations

import json
import os
import select
import signal
import socket
import subprocess
from typing import Any

from ..log import get_logger

log = get_logger("ebpf")

SCHED_LAT_BIN = os.environ.get("SCHEDAGENT_LAT_BIN", "build/bpf/sched_lat")
SCHED_LAT_SOCK = os.environ.get("SCHEDAGENT_LAT_SOCK", "/run/schedagent-lat.sock")
SCHED_LAT_STATE = os.environ.get("SCHEDAGENT_LAT_STATE", "/run/schedagent-lat.json")


class EbpfSchedSensor:
    """管理 sched_lat 守护进程并读取 tp_btf 唤醒延迟直方图。"""

    def __init__(
        self,
        binary: str = SCHED_LAT_BIN,
        socket_path: str = SCHED_LAT_SOCK,
        state_path: str = SCHED_LAT_STATE,
    ) -> None:
        self.binary = binary
        self.socket_path = socket_path
        self.state_path = state_path

    def _request(self, line: str, timeout: float = 3.0) -> dict[str, Any]:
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
            raise RuntimeError("sched_lat: 空响应")
        return json.loads(buf.decode())

    def alive(self) -> bool:
        if not os.path.exists(self.socket_path):
            return False
        try:
            res = self._request("STATS", timeout=1.0)
            return bool(res.get("ok"))
        except (OSError, RuntimeError, json.JSONDecodeError):
            return False

    def _read_state(self) -> dict[str, Any]:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_state(self, state: dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)

    def ensure(self, wait_sec: float = 5.0) -> dict[str, Any]:
        if self.alive():
            return {"ok": True, "reused": True}
        path = os.path.abspath(self.binary)
        if not os.access(path, os.X_OK):
            return {"ok": False, "error": f"缺少 {self.binary}，请先运行 scripts/build_bpf.sh"}
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass
        try:
            proc = subprocess.Popen(
                [path, "--socket", self.socket_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            return {"ok": False, "error": f"启动 sched_lat 失败: {exc}"}

        ready, _, _ = select.select([proc.stdout], [], [], wait_sec)
        line = proc.stdout.readline().strip() if ready and proc.stdout else ""
        if line != "READY":
            rest = proc.stdout.read(500) if proc.stdout else ""
            proc.kill()
            proc.wait(timeout=3)
            return {"ok": False, "error": f"sched_lat 启动失败: {line} {rest}".strip()}
        self._write_state({"pid": proc.pid, "socket": self.socket_path})
        log.info("sched_lat 已启动 pid=%s", proc.pid)
        return {"ok": True, "pid": proc.pid}

    def stats(self) -> dict[str, Any]:
        if not self.alive():
            return {"ok": False, "error": "sched_lat 未运行"}
        try:
            return self._request("STATS")
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)}

    def reset(self) -> dict[str, Any]:
        if not self.alive():
            return {"ok": False, "error": "sched_lat 未运行"}
        try:
            return self._request("RESET")
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)}

    def stop(self) -> dict[str, Any]:
        state = self._read_state()
        if self.alive():
            try:
                self._request("STOP")
            except (OSError, RuntimeError, json.JSONDecodeError):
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

    def status(self) -> dict[str, Any]:
        state = self._read_state()
        return {
            "running": self.alive(),
            "binary": self.binary,
            "socket": self.socket_path,
            "pid": state.get("pid"),
        }
