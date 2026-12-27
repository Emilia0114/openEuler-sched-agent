"""sched_ext / scx 控制后端。

负责：
  * 探测内核是否支持 sched_ext（sysfs 存在且能读到 state）
  * 启动/停止 scx 调度器进程（可执行文件为独立用户态加载器）
  * 读取 sched_ext 运行状态与计数
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import Iterable, Optional

from ..models import ApplyResult, ScxState
from ..util import read_text, run, which

SYSFS_CANDIDATES = (
    "/sys/kernel/sched_ext",     # openEuler 6.6 backport / 6.12+
    "/sys/sched_ext",            # 部分 6.12 版本
    "/sys/kernel/debug/sched/ext",  # 早期实现
)
PIDFILE = "/run/schedagent-scx.pid"


class ScxController:
    def __init__(self, bin_dir: str = "build/scx", pidfile: str = PIDFILE) -> None:
        self.bin_dir = bin_dir
        self.pidfile = pidfile
        self._proc: Optional[subprocess.Popen] = None

    # ------------------------------------------------------------ 探测
    @property
    def sysfs(self) -> str:
        for path in SYSFS_CANDIDATES:
            if os.path.isdir(path):
                return path
        return ""

    def supported(self) -> bool:
        return bool(self.sysfs)

    def kernel_release(self) -> str:
        return os.uname().release

    def state(self) -> ScxState:
        st = ScxState(supported=self.supported(), kernel=self.kernel_release())
        if not st.supported:
            return st
        st.path = self.sysfs
        st.state = read_text(os.path.join(st.path, "state")).strip() or "unknown"
        for name in sorted(self._iter_stat_files()):
            value = read_text(name).strip()
            try:
                st.events[os.path.basename(os.path.dirname(name)) + "/" + os.path.basename(name)] = int(value)
            except ValueError:
                continue
        pid = self.running_pid()
        if pid:
            st.scheduler = os.path.basename(read_text(f"/proc/{pid}/comm").strip()) or f"pid:{pid}"
        return st

    def _iter_stat_files(self) -> Iterable[str]:
        """遍历 sysfs 下的计数文件（尽力而为，不同内核版本布局略有差异）。"""
        base = self.sysfs
        if not base:
            return []
        found: list[str] = []
        try:
            for root, _dirs, files in os.walk(base):
                depth = root[len(base):].count(os.sep)
                if depth > 3:
                    continue
                for name in files:
                    path = os.path.join(root, name)
                    if name in ("state", "enable_seq"):
                        continue
                    try:
                        read_text(path).strip()
                    except OSError:
                        continue
                    found.append(path)
        except OSError:
            pass
        return found

    # ------------------------------------------------------------ 进程管理
    def running_pid(self) -> Optional[int]:
        text = read_text(self.pidfile).strip()
        if not text:
            return None
        try:
            pid = int(text)
        except ValueError:
            return None
        if os.path.isdir(f"/proc/{pid}"):
            return pid
        return None

    def scheduler_path(self, name: str) -> Optional[str]:
        if os.path.isabs(name) and os.path.isfile(name):
            return name
        candidate = os.path.join(self.bin_dir, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
        found = which(name)
        return found

    def list_schedulers(self) -> list[dict]:
        out: list[dict] = []
        if os.path.isdir(self.bin_dir):
            for name in sorted(os.listdir(self.bin_dir)):
                path = os.path.join(self.bin_dir, name)
                if os.path.isfile(path) and os.access(path, os.X_OK):
                    out.append({"name": name, "path": path, "source": "local"})
        for name in ("scx_simple", "scx_qmap", "scx_central", "scx_flatcg", "scx_lavd", "scx_bpfland"):
            if any(item["name"] == name for item in out):
                continue
            found = which(name)
            if found:
                out.append({"name": name, "path": found, "source": "PATH"})
        return out

    # ------------------------------------------------------------ 装载
    def load(
        self,
        name: str,
        args: Optional[list[str]] = None,
        *,
        wait_sec: float = 8.0,
        detach: bool = True,
    ) -> ApplyResult:
        args = list(args or [])
        if not self.supported():
            return ApplyResult(
                ok=False,
                error=f"当前内核 {self.kernel_release()} 未启用 sched_ext（需要 CONFIG_SCHED_CLASS_EXT=y）",
            )
        if self.running_pid():
            self.unload()

        binary = self.scheduler_path(name)
        if not binary:
            return ApplyResult(ok=False, scheduler=name, error=f"找不到调度器可执行文件: {name}")

        try:
            with open("/tmp/schedagent-scx.log", "ab") as log:
                proc = subprocess.Popen(
                    [binary, *args],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=detach,
                )
        except OSError as exc:
            return ApplyResult(ok=False, scheduler=name, error=f"启动失败: {exc}")

        deadline = time.time() + wait_sec
        state = ""
        while time.time() < deadline:
            state = read_text(os.path.join(self.sysfs, "state")).strip()
            if state == "enabled":
                break
            if proc.poll() is not None:
                return ApplyResult(
                    ok=False,
                    scheduler=name,
                    error=f"调度器进程已退出(code={proc.returncode})，见 /tmp/schedagent-scx.log",
                )
            time.sleep(0.1)

        if state != "enabled":
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
            return ApplyResult(ok=False, scheduler=name, error=f"sched_ext 未进入 enabled 状态（当前 {state!r}）")

        self._proc = proc
        with open(self.pidfile, "w", encoding="utf-8") as fh:
            fh.write(str(proc.pid))
        return ApplyResult(
            ok=True,
            scheduler=name,
            details={"pid": proc.pid, "binary": binary, "args": args, "state": state},
        )

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """判断进程是否存活且非僵尸状态（避免同进程未 wait 时白等超时）。"""
        stat_path = f"/proc/{pid}/stat"
        if not os.path.exists(stat_path):
            return False
        raw = read_text(stat_path)
        rparen = raw.rfind(")")
        if rparen >= 0:
            fields = raw[rparen + 2 :].split()
            if fields and fields[0] == "Z":
                return False
        return True

    def unload(self, timeout: float = 8.0) -> ApplyResult:
        pid = self.running_pid()
        if not pid and self._proc is not None and self._proc.poll() is None:
            pid = self._proc.pid
        if not pid:
            self._proc = None
            return ApplyResult(ok=True, details={"note": "没有正在运行的调度器"})
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as exc:
            if not self._pid_alive(pid):
                if self._proc is not None and self._proc.pid == pid:
                    self._proc.poll()
                    self._proc = None
                try:
                    os.unlink(self.pidfile)
                except OSError:
                    pass
                return ApplyResult(ok=True, details={"stopped_pid": pid, "note": "进程已退出"})
            return ApplyResult(ok=False, error=f"发送 SIGTERM 失败: {exc}")

        if self._proc is not None and self._proc.pid == pid:
            try:
                self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self._proc = None
        else:
            deadline = time.time() + timeout
            while time.time() < deadline:
                if not self._pid_alive(pid):
                    break
                time.sleep(0.1)
            else:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

        try:
            os.unlink(self.pidfile)
        except OSError:
            pass
        return ApplyResult(ok=True, details={"stopped_pid": pid})

    # ------------------------------------------------------------ 便捷
    def available(self) -> bool:
        return self.supported() and bool(self.list_schedulers())
