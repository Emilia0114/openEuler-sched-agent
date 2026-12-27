"""/proc 感知：CPU、调度统计、进程级指标。"""

from __future__ import annotations

import os
from typing import Any, Optional

from ..models import CpuStat, SchedStat, TaskInfo
from ..util import read_text, now

CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024 if hasattr(os, "sysconf") else 4


def _num(value: str, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Procfs:
    """带增量计算的 /proc 采样器。

    CPU 利用率、上下文切换速率、任务 CPU/等待时间都需要两次采样之差，
    因此该对象是有状态的，按固定间隔调用 :meth:`cpu` / :meth:`sched` / :meth:`tasks`。
    """

    def __init__(self) -> None:
        self._cpu_prev: Optional[list[int]] = None
        self._cpu_prev_ts: float = 0.0
        self._per_cpu_prev: Optional[list[list[int]]] = None
        self._ctxt_prev: int = 0
        self._ctxt_prev_ts: float = 0.0
        self._task_prev: dict[int, tuple[float, int, int, float]] = {}
        self._task_prev_ts: float = 0.0

    # ------------------------------------------------------------------ CPU
    @staticmethod
    def _read_cpu_line(line: str) -> list[int]:
        return [int(p) for p in line.split()[1:]]

    def cpu(self) -> CpuStat:
        text = read_text("/proc/stat")
        total_line = ""
        per_cpu: list[list[int]] = []
        for line in text.splitlines():
            if line.startswith("cpu "):
                total_line = line
            elif line.startswith("cpu") and line[3].isdigit():
                per_cpu.append(self._read_cpu_line(line))
        if not total_line:
            return CpuStat()

        cur = self._read_cpu_line(total_line)
        ts = now()
        if self._cpu_prev is None:
            self._cpu_prev, self._cpu_prev_ts = cur, ts
            self._per_cpu_prev = per_cpu
            return CpuStat()

        prev = self._cpu_prev
        self._cpu_prev, self._cpu_prev_ts = cur, ts
        n = min(len(cur), len(prev))
        diffs = [max(0, cur[i] - prev[i]) for i in range(n)]
        total = float(sum(diffs)) or 1.0
        idle = float(diffs[3]) if n > 3 else 0.0
        iowait = float(diffs[4]) if n > 4 else 0.0
        steal = float(diffs[7]) if n > 7 else 0.0
        busy = total - idle - iowait

        per_cpu_util: list[float] = []
        if self._per_cpu_prev and len(per_cpu) == len(self._per_cpu_prev):
            for c, p in zip(per_cpu, self._per_cpu_prev):
                d = [max(0, c[i] - p[i]) for i in range(min(len(c), len(p)))]
                t = float(sum(d)) or 1.0
                idle_i = float(d[3] + (d[4] if len(d) > 4 else 0))
                per_cpu_util.append(round(1.0 - idle_i / t, 4))
        self._per_cpu_prev = per_cpu

        return CpuStat(
            util=round(busy / total, 4),
            user=round((diffs[0] + (diffs[1] if n > 1 else 0)) / total, 4),
            system=round(((diffs[2] if n > 2 else 0) + (diffs[5] if n > 5 else 0) + (diffs[6] if n > 6 else 0)) / total, 4),
            iowait=round(iowait / total, 4),
            idle=round(idle / total, 4),
            steal=round(steal / total, 4),
            per_cpu=per_cpu_util,
        )

    # -------------------------------------------------------------- 系统调度
    def sched(self) -> SchedStat:
        ctxt = running = blocked = 0
        for line in read_text("/proc/stat").splitlines():
            if line.startswith("ctxt "):
                ctxt = int(line.split()[1])
            elif line.startswith("procs_running "):
                running = int(line.split()[1])
            elif line.startswith("procs_blocked "):
                blocked = int(line.split()[1])

        load = read_text("/proc/loadavg").split()
        loadavg = tuple(float(x) for x in load[:3]) if len(load) >= 3 else (0.0, 0.0, 0.0)  # type: ignore[assignment]

        ts = now()
        if not self._ctxt_prev:
            self._ctxt_prev, self._ctxt_prev_ts = ctxt, ts
            return SchedStat(procs_running=running, procs_blocked=blocked, loadavg=loadavg)

        dt = max(1e-6, ts - self._ctxt_prev_ts)
        rate = (ctxt - self._ctxt_prev) / dt
        self._ctxt_prev, self._ctxt_prev_ts = ctxt, ts
        return SchedStat(ctxt_rate=round(rate, 2), procs_running=running, procs_blocked=blocked, loadavg=loadavg)

    # -------------------------------------------------------------- 进程级
    def _scan_task(self, pid: int) -> Optional[dict[str, Any]]:
        stat = read_text(f"/proc/{pid}/stat")
        if not stat:
            return None
        l = stat.rfind(")")
        if l < 0:
            return None
        comm = stat[stat.find("(") + 1 : l]
        fields = stat[l + 2 :].split()
        if len(fields) < 22:
            return None

        status = read_text(f"/proc/{pid}/status")
        vcs = ivcs = 0
        for line in status.splitlines():
            if line.startswith("voluntary_ctxt_switches:"):
                vcs = int(line.split()[1])
            elif line.startswith("nonvoluntary_ctxt_switches:"):
                ivcs = int(line.split()[1])

        schedstat = read_text(f"/proc/{pid}/schedstat").split()
        wait_ns = _num(schedstat[1]) if len(schedstat) > 1 else 0.0

        cgroup = ""
        v2_cgroup = ""
        for line in read_text(f"/proc/{pid}/cgroup").splitlines():
            parts = line.split(":", 2)
            if len(parts) != 3:
                continue
            controllers, path = parts[1], parts[2].strip()
            if "cpu" in controllers.split(","):
                cgroup = path
                break
            if parts[0] == "0":
                v2_cgroup = path
        if not cgroup:
            cgroup = v2_cgroup

        return {
            "pid": pid,
            "comm": comm,
            "state": fields[0],
            "nice": int(fields[16]),
            "threads": int(fields[17]),
            "rss_kb": int(fields[21]) * PAGE_KB,
            "cpu_ticks": int(fields[11]) + int(fields[12]),
            "vcs": vcs,
            "ivcs": ivcs,
            "wait_ns": wait_ns,
            "cgroup": cgroup,
        }

    def tasks(self, pids: list[int] | None = None) -> list[TaskInfo]:
        if pids is None:
            try:
                pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
            except OSError:
                return []

        ts = now()
        dt = ts - self._task_prev_ts if self._task_prev_ts else 0.0
        result: list[TaskInfo] = []
        new_prev: dict[int, tuple[float, int, int, float]] = {}

        for pid in pids:
            raw = self._scan_task(pid)
            if raw is None:
                continue
            prev = self._task_prev.get(pid)
            info = TaskInfo(
                pid=pid,
                comm=raw["comm"],
                state=raw["state"],
                nice=raw["nice"],
                threads=raw["threads"],
                cgroup=raw["cgroup"],
                rss_kb=raw["rss_kb"],
            )
            if prev and dt > 0:
                info.cpu_pct = round(100.0 * (raw["cpu_ticks"] - prev[0]) / CLK_TCK / dt, 2)
                info.vcs_delta = max(0, raw["vcs"] - prev[1])
                info.ivcs_delta = max(0, raw["ivcs"] - prev[2])
                info.run_delay_ms = round(max(0.0, raw["wait_ns"] - prev[3]) / 1e6, 3)
            new_prev[pid] = (float(raw["cpu_ticks"]), raw["vcs"], raw["ivcs"], raw["wait_ns"])
            result.append(info)

        self._task_prev = new_prev
        self._task_prev_ts = ts
        result.sort(key=lambda t: t.cpu_pct, reverse=True)
        return result
