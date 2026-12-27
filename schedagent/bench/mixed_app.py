"""真实混合应用基准：HTTP + SQLite 在线查询服务 + 后台批处理压缩任务。

纯 Python 标准库实现（零第三方依赖），模拟典型的在线/离线混部场景：
  - websvc：ThreadingHTTPServer + 内存 SQLite（2000 行索引表），响应 GET /query?id=N
  - batchjob：nice=19 的后台 zlib 压缩计算进程，竞争同一批 CPU
  - 客户端每 period_ms 发起一次真实 HTTP 查询，统计端到端延迟 p50/p90/p99/max 与 QPS

用法::

    python3 -m schedagent.bench.mixed_app --duration 15 --period-ms 10 --hogs 4 --json
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import multiprocessing as mp
import os
import sqlite3
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _set_comm(name: str) -> None:
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(15, ctypes.c_char_p(name.encode()), 0, 0, 0)
    except Exception:
        pass


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def _server_proc(port_q: Any, stop: Any, probe_nice: int = 0) -> None:
    _set_comm("websvc")
    if probe_nice:
        try:
            os.nice(probe_nice)
        except OSError:
            pass

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, score INTEGER, payload TEXT)")
    rows = [(i, f"item-{i}", (i * 37) % 1000, f"payload-{i:04d}-" + ("x" * 32)) for i in range(1, 2001)]
    conn.executemany("INSERT INTO items VALUES (?, ?, ?, ?)", rows)
    conn.commit()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                item_id = int(qs.get("id", ["1"])[0])
            except ValueError:
                item_id = 1
            row = conn.execute(
                "SELECT id, name, score FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            body = json.dumps({"row": row}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 0.2
    port_q.put(server.server_address[1])
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()
        conn.close()


def _batch_proc(stop: Any, out_bytes: Any, slot: int) -> None:
    _set_comm("batchjob")
    try:
        os.nice(19)
    except OSError:
        pass
    blob = (b"openEuler-sched-agent-batch-workload-" * 2048)[:65536]
    total = 0
    while not stop.is_set():
        _ = zlib.compress(blob, level=3)
        total += len(blob)
    out_bytes[slot] = total


def run(duration: float, period_ms: float, workers: int, hogs: int, probe_nice: int = 0) -> dict[str, Any]:
    ctx = mp.get_context("fork") if hasattr(mp, "get_context") else mp
    stop = ctx.Event()
    port_q = ctx.Queue()
    hogs = max(0, hogs)
    batch_bytes = ctx.RawArray("q", max(1, hogs))

    srv = ctx.Process(target=_server_proc, args=(port_q, stop, probe_nice), daemon=True)
    srv.start()
    port = port_q.get(timeout=10)

    hog_procs = [ctx.Process(target=_batch_proc, args=(stop, batch_bytes, i), daemon=True) for i in range(hogs)]
    for p in hog_procs:
        p.start()

    # 短暂预热让连接与页缓存就绪
    warmup = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    for k in range(1, 6):
        warmup.request("GET", f"/query?id={k}")
        warmup.getresponse().read()
    warmup.close()

    period_s = max(0.002, period_ms / 1000.0)
    latencies: list[float] = []
    errors = 0
    deadline = time.perf_counter() + duration
    start = time.perf_counter()
    req_id = 1
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    while time.perf_counter() < deadline:
        t0 = time.perf_counter()
        try:
            conn.request("GET", f"/query?id={(req_id % 2000) + 1}")
            resp = conn.getresponse()
            resp.read()
            if resp.status == 200:
                latencies.append((time.perf_counter() - t0) * 1000.0)
            else:
                errors += 1
        except Exception:
            errors += 1
            try:
                conn.close()
            except Exception:
                pass
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        req_id += 1
        sleep_s = (start + req_id * period_s) - time.perf_counter()
        if sleep_s > 0:
            time.sleep(sleep_s)
    elapsed = max(1e-6, time.perf_counter() - start)
    try:
        conn.close()
    except Exception:
        pass

    stop.set()
    for p in hog_procs:
        p.join(timeout=3)
        if p.is_alive():
            p.terminate()
    srv.join(timeout=3)
    if srv.is_alive():
        srv.terminate()

    total_batch = sum(batch_bytes[i] for i in range(hogs)) if hogs else 0
    return {
        "bench": "mixed",
        "duration_sec": round(elapsed, 2),
        "workers": workers,
        "hogs": hogs,
        "probe_nice": probe_nice,
        "period_ms": period_ms,
        "samples": len(latencies),
        "errors": errors,
        "qps": round(len(latencies) / elapsed, 2),
        "batch_mb_s": round(total_batch / elapsed / (1024 * 1024), 2),
        "mean_ms": round(sum(latencies) / len(latencies), 4) if latencies else 0.0,
        "p50_ms": round(_percentile(latencies, 50), 4),
        "p90_ms": round(_percentile(latencies, 90), 4),
        "p99_ms": round(_percentile(latencies, 99), 4),
        "max_ms": round(max(latencies), 4) if latencies else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mixed HTTP+SQLite+batch benchmark")
    parser.add_argument("--duration", type=float, default=15.0)
    parser.add_argument("--period-ms", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--hogs", type=int, default=0)
    parser.add_argument("--probe-nice", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    hogs = args.hogs if args.hogs else max(1, (os.cpu_count() or 1))
    result = run(args.duration, args.period_ms, args.workers, hogs, args.probe_nice)
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
