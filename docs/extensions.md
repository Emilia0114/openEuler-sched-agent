# 拓展部分：eBPF 作为系统侧 hook 与感知器

扩展方向：除 CPU 调度外，把 eBPF 作为系统侧 hook，由 Agent 负责策略决策，
扩展到 **网络策略、安全策略、cgroup 资源控制**；同时我们补充了基于 `tp_btf` 的 **eBPF 内核级唤醒延迟感知器**（`sched_lat`）。

```
                    ┌────────────────────────────────────────────────┐
                    │                 schedagent Agent                │
                    │  sensors(/proc+cgroup+sched_lat) → brain → Tool │
                    └───────┬───────────────────┬────────────────────┘
                            │                   │
              net.policy / net.stats      sec.policy / sec.stats
                            │                   │
                 ┌──────────▼─────────┐  ┌──────▼──────────────┐
                 │ net_policy 守护进程 │  │ sec_policy 守护进程  │
                 │ (Unix socket 控制)  │  │ (Unix socket 控制)   │
                 └──────────┬─────────┘  └──────┬──────────────┘
                            │                   │
                 ┌──────────▼─────────┐  ┌──────▼──────────────┐
                 │ eBPF cgroup_skb    │  │ eBPF LSM            │
                 │ 统计/drop/限速     │  │ bprm_check_security │
                 └────────────────────┘  └─────────────────────┘
                            │
                 ┌──────────▼─────────┐
                 │ cgroup 内存/IO/pids │  （Agent 直接写 cgroupfs）
                 └────────────────────┘
```

## 1. 网络策略 hook（`cgroup_skb`）

- 程序：`bpf/net_policy.bpf.c`，挂到目标 cgroup v2 的 ingress/egress；
- 能力：
  - 统计入/出向字节、包量，并按**服务端口**聚合；
  - `monitor`：只统计；`drop`：按端口丢包；`throttle`：令牌桶限速（bit/s）；
  - 兼容 loopback（无以太网头）与普通以太网卡/802.1Q VLAN（已修复内层 EtherType 偏移 `off + 2` 解析）；
- 控制：`bpf/net_policy.c` 守护进程，Unix socket 协议 `SET/STATS/STOP`；
- 已接入主闭环 `AdaptiveLoop`：当配置 `net_cgroup` 且观测到热点端口字节数 > 1 MB 时自动联动下发 `drop`。

> cgroup_skb 属于 cgroup v2 的 BPF hook；openEuler 默认是 cgroup v1 混合层级，
> `ensure_cgroup2()` 会自动按需挂载一份 cgroup v2 到 `/mnt/cgroup2`，只把演示 workload 放进去，
> CPU 调度仍使用 v1 cgroup（同时 `procfs.py` 已修复混合层级下优先读取 `cpu` 控制器路径，避免被 `0::/` 覆盖）。

## 2. 安全策略 hook（eBPF LSM）

- 程序：`bpf/sec_policy.bpf.c`，类型 `lsm/bprm_check_security`；
- 策略维度：可执行文件 `inode` + 内核 `s_dev` 设备号 + （可选）`cgroup_id`；
- **关键修复**：用户态 `stat(2)` 的 `st_dev` 编码不同于内核 `inode->i_sb->s_dev`，已修复为 `MKDEV(major(st.st_dev), minor(st.st_dev)) = (major << 20) | minor`，确保不仅对 `tmpfs`（`major=0`）生效，对 ext4/xfs 等真实块设备文件（如 `major=253`）同样精确拦截；
- 命中时返回 `-EPERM` 拒绝 exec，并累加拒绝计数；
- 要求内核开启 `CONFIG_BPF_LSM` 且 `bpf` 出现在 `/sys/kernel/security/lsm`（本机为 `lockdown,capability,yama,apparmor,bpf`）。

## 3. eBPF 内核级唤醒延迟感知器（`sched_lat`）

- 程序：`bpf/sched_lat.bpf.c`，挂载 `tp_btf/sched_wakeup`、`tp_btf/sched_wakeup_new`、`tp_btf/sched_switch`（适配 openEuler 6.6 四参数 `sched_switch` BTF 签名）；
- 输出 per-CPU log2 直方图（32 个微秒桶）以及 `wakeups`/`switches`/`avg_us`/`p50_us`/`p90_us`/`p99_us`/`max_us`；
- Agent 可通过 `schedagent ebpf start|stats|reset|stop`、`ebpf.sched_lat` Tool 或 `schedagent run --ebpf` 接入分类特征。

## 4. cgroup 资源控制

Agent 直接读写 cgroupfs，同时兼容 v1 与 v2（已补全 v2 `io.max` 的 `rbps=max wbps=max` 清除语法及 `io.stat` 解析）：

| 资源 | cgroup v1 | cgroup v2 | Tool |
| --- | --- | --- | --- |
| 内存硬/软限制 | `memory.limit_in_bytes` | `memory.max` / `memory.high` | `cgroup.set_memory` |
| 内存统计 | `memory.usage_in_bytes` / `failcnt` | `memory.current` / `memory.events` | `cgroup.memory_stats` |
| 块设备限速 | `blkio.throttle.*_bps_device` | `io.max` | `cgroup.set_io` |
| IO 统计 | `blkio.throttle.io_service_bytes` | `io.stat` | `cgroup.io_stats` |
| 进程数 | `pids.max` | `pids.max` | `cgroup.set_pids` |

> 在 virtio-blk 上，`blkio.throttle` 需要写**整盘** `major:minor`（如 `253:0`），写分区号会返回 `ENODEV`；`scripts/test_io_control.py` 会自动推导。

## 5. 最新实测结果

环境：openEuler 24.03 LTS SP3 + 自编译 `6.6.0-scx` 内核，2 vCPU KVM（完整 JSON 见 [results/extensions.md](../results/extensions.md)）。

| 模块 | 关键实测指标 | 结果 |
| --- | --- | --- |
| eBPF `sched_lat` | 4s latency 基准采集 781 次唤醒→切换：`avg=38.25μs`、`p50=3μs`、`p90=31μs`、`p99=1023μs`、`max=1979.9μs` | PASS |
| 网络策略 `cgroup_skb` | 基线 9000/9001 RTT `0.731/0.589ms`；`drop 9000` 阻断超时，9001 保持 `0.751ms`；8Mbps 限速 `607.1 KiB/s` vs 未限速 `301,956.6 KiB/s` | PASS |
| 安全策略 eBPF LSM | `tmpfs`（`major=0, minor=46`）与 `/dev/vda2` ext4 磁盘文件（`major=253, minor=2, s_dev=265289730`）在 cgroup 内均返回 `EPERM`，cgroup 外与清除后均 `rc=0`，`denials=2` | PASS |
| 内存控制 | 128MB 限制下申请 220MB 触发 OOM（`SIGKILL=9`，`failcnt=289`）；提高到 512MB 后运行成功（`rc=0`） | PASS |
| IO 限速 | 基线 `166.0 MB/s` → `blkio` 10MB/s 限速后 `9.9 MB/s` → 清除后恢复 `178.5 MB/s` | PASS |
| Agent 网络自主决策 | bulk 吞吐 `572.33 MB/s → 0 MB/s`（`drop 9000`）；交互 p50 RTT `2.062 → 0.134ms`，p99 `7.47 → 0.499ms` | PASS |

## 6. 复现命令

```bash
sudo bash scripts/build_bpf.sh          # 构建 net_policy / sec_policy / sched_lat
sudo bash scripts/run_extension_demo.sh # 一键跑全部 5 项拓展验证
sudo python3 -m schedagent ext demo     # 经由 CLI 跑全部 5 项验证

# 单独验证或命令行交互
python3 -m schedagent ebpf start
python3 -m schedagent ebpf stats
python3 -m schedagent ebpf stop
python3 -m schedagent ext status
python3 -m schedagent ext net set --cgroup /mnt/cgroup2/demo --action throttle --port 9000 --rate-bps 4000000
python3 -m schedagent ext sec set --path /var/tmp/target --cgroup /mnt/cgroup2/demo --deny
python3 -m schedagent ext mem set --path /sys/fs/cgroup/memory/demo --limit-mb 256
python3 -m schedagent ext io set --path /sys/fs/cgroup/blkio/demo --device 253:0 --write-bps 10485760
```
