# 拓展能力实测记录

环境：openEuler 24.03 SP3 + 自编译内核 `6.6.0-scx`（`CONFIG_BPF_LSM=y`、`CONFIG_CGROUP_BPF=y`），2 vCPU KVM。

原始输出由 `sudo bash scripts/run_extension_demo.sh` 产生，以下为各脚本的 `RESULT` 行。

## 1. 网络策略 hook（cgroup_skb）

```json
{"baseline_9000_ms": 0.692, "baseline_9001_ms": 0.612,
 "drop_9000": "blocked(TimeoutError)", "after_drop_9001_ms": 0.63,
 "throttled_kib_s": 581.6, "unthrottled_kib_s": 377234.6,
 "stats_ingress_bytes": 6452600,
 "stats_ports": [{"port": 9001, "bytes": 1200, "pkts": 20},
                 {"port": 9000, "bytes": 13924115, "pkts": 424}],
 "ok": true}
```

## 2. 安全策略 hook（eBPF LSM）

```json
{"outside_rc": 0,
 "set_policy": {"ok": true, "inode": 286, "dev": 46, "cgroup_id": 38, "deny": 1},
 "inside_rc": 1,
 "inside_err": "PermissionError: [Errno 1] Operation not permitted",
 "inside_after_clear_rc": 0, "denials": 1, "ok": true}
```

## 3. 内存资源控制

```json
{"tight_rc": -9, "tight_signal": 9, "failcnt_after_oom": 182, "tight_ok": true,
 "raised_rc": 0, "limit_after_mb": 512, "raised_ok": true, "ok": true}
```

## 4. IO 资源控制

```json
{"device": "253:0", "baseline_sec": 0.164, "baseline_mb_s": 195.0,
 "throttled_sec": 3.226, "throttled_mb_s": 9.9,
 "cleared_sec": 0.192, "cleared_mb_s": 167.1, "ok": true}
```

## 5. Agent 自主决策（网络）

```json
{"cgroup": "/mnt/cgroup2/extdemo",
 "before": {"bulk_mb_s": 573.79, "interactive_samples": 474,
            "rtt_p50_ms": 0.71, "rtt_p99_ms": 6.615, "rtt_max_ms": 11.923},
 "after":  {"bulk_mb_s": 0.0, "interactive_samples": 593,
            "rtt_p50_ms": 0.047, "rtt_p99_ms": 0.126, "rtt_max_ms": 0.517},
 "decision": "drop 9000",
 "reason": "检测到 bulk 端口 9000 占用 3614264121 字节，交互端口 9001 仅 53520 字节，对 bulk 端口下发 drop",
 "ok": true}
```
