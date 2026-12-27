# 拓展能力与 eBPF 感知实测记录

环境：openEuler 24.03 LTS SP3 + 自编译内核 `6.6.0-scx`（`CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_BPF_LSM=y`、`CONFIG_CGROUP_BPF=y`），2 vCPU KVM。

原始输出由 `sudo bash scripts/run_extension_demo.sh` 与 `python3 -m schedagent ebpf` 在线实测产生，以下为各模块的真实输出记录。

## 0. eBPF 调度唤醒延迟感知器（`sched_lat`）

执行 `schedagent ebpf start` + `reset` + 运行 4s `latency` 基准（2 hogs）后读取 `schedagent ebpf stats`：

```json
{
  "ok": true,
  "wakeups": 781,
  "switches": 781,
  "samples": 781,
  "avg_us": 38.25,
  "p50_us": 3,
  "p90_us": 31,
  "p99_us": 1023,
  "max_us": 1979.9
}
```

## 1. 网络策略 hook（`cgroup_skb`）

```json
{"baseline_9000_ms": 0.731, "baseline_9001_ms": 0.589,
 "drop_9000": "blocked(TimeoutError)", "after_drop_9001_ms": 0.751,
 "throttled_kib_s": 607.1, "unthrottled_kib_s": 301956.6,
 "stats_ingress_bytes": 6757984,
 "stats_ports": [{"port": 9000, "bytes": 13943374, "pkts": 415},
                 {"port": 9001, "bytes": 1200, "pkts": 20}],
 "ok": true}
```

## 2. 安全策略 hook（eBPF LSM，同时覆盖 tmpfs 与 ext4 磁盘文件）

已修复 `s_dev` 编码差异（`MKDEV(major, minor) = (major << 20) | minor`），`tmpfs`（`major=0, minor=46, dev=46`）与 `/dev/vda2` ext4 磁盘文件（`major=253, minor=2, dev=265289730`）均成功拦截：

```json
{
  "tmpfs": {
    "target": "/tmp/schedagent-demo/deny_target",
    "st_major": 0, "st_minor": 46,
    "outside_rc": 0,
    "set_policy": {"ok": true, "inode": 5848, "dev": 46, "cgroup_id": 38, "deny": 1},
    "inside_rc": 1,
    "inside_err": "PermissionError: [Errno 1] Operation not permitted",
    "inside_after_clear_rc": 0,
    "ok": true
  },
  "disk": {
    "target": "/var/tmp/schedagent-deny-disk",
    "st_major": 253, "st_minor": 2,
    "outside_rc": 0,
    "set_policy": {"ok": true, "inode": 786654, "dev": 265289730, "cgroup_id": 38, "deny": 1},
    "inside_rc": 1,
    "inside_err": "PermissionError: [Errno 1] Operation not permitted",
    "inside_after_clear_rc": 0,
    "ok": true
  },
  "denials": 2,
  "ok": true
}
```

## 3. 内存资源控制

```json
{"tight_rc": -9, "tight_signal": 9, "failcnt_after_oom": 289, "tight_ok": true,
 "raised_rc": 0, "limit_after_mb": 512, "raised_ok": true, "ok": true}
```

## 4. IO 资源控制

```json
{"device": "253:0", "baseline_sec": 0.193, "baseline_mb_s": 166.0,
 "throttled_sec": 3.236, "throttled_mb_s": 9.9,
 "cleared_sec": 0.179, "cleared_mb_s": 178.5, "ok": true}
```

## 5. Agent 自主决策（网络）

```json
{"cgroup": "/mnt/cgroup2/extdemo",
 "before": {"duration_sec": 6.0, "bulk_mb_s": 572.33, "interactive_samples": 445,
            "rtt_p50_ms": 2.062, "rtt_p99_ms": 7.47, "rtt_max_ms": 11.783},
 "after": {"duration_sec": 6.0, "bulk_mb_s": 0.0, "interactive_samples": 587,
           "rtt_p50_ms": 0.134, "rtt_p99_ms": 0.499, "rtt_max_ms": 1.036},
 "decision": "drop 9000",
 "reason": "检测到 bulk 端口 9000 占用 3604728240 字节，交互端口 9001 仅 50272 字节，对 bulk 端口下发 drop",
 "stats_before": {"ingress": {"bytes": 3604119512, "pkts": 56684}, "egress": {"bytes": 659000, "pkts": 12637}},
 "stats_after": {"ingress": {"bytes": 3604152996, "pkts": 57282}, "egress": {"bytes": 692088, "pkts": 13228}},
 "ok": true}
```
