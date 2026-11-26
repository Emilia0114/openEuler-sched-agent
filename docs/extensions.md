# 拓展部分：eBPF 作为系统侧 hook

扩展设计目标：除 CPU 调度外，把 eBPF 作为系统侧 hook，由 Agent 负责策略决策，
扩展到 **网络策略、安全策略、cgroup 资源控制**。

本工程实现了一个统一的「eBPF hook 守护进程 + Agent Tool」框架：

```
                    ┌────────────────────────────────────────────────┐
                    │                 schedagent Agent                │
                    │  sensors 采样 → 分类/决策 → Tool 调用           │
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

## 1. 网络策略 hook（cgroup_skb）

- 程序：`bpf/net_policy.bpf.c`，挂到目标 cgroup 的 ingress/egress；
- 能力：
  - 统计入/出向字节、包量，并按**服务端口**聚合；
  - `monitor`：只统计；
  - `drop`：对指定端口丢包；
  - `throttle`：对指定端口做令牌桶限速（bit/s）；
- 兼容 loopback（无以太网头）与普通网卡（带以太头/VLAN）；
- 控制：`bpf/net_policy.c` 守护进程，Unix socket 协议 `SET/STATS/STOP`，
  Agent 通过 `schedagent.extensions.hooks.NetPolicyHook` 调用。

> cgroup_skb 属于 cgroup v2 的 BPF hook；openEuler 默认是 cgroup v1 混合层级，
> 因此脚本会额外挂载一份 cgroup v2 到 `/mnt/cgroup2`，只把演示 workload 放进去，
> CPU 调度仍使用 v1 cgroup（互不影响）。

## 2. 安全策略 hook（LSM）

- 程序：`bpf/sec_policy.bpf.c`，类型 `lsm/bprm_check_security`；
- 策略维度：可执行文件 inode + 设备号 + （可选）cgroup id；
- 命中时返回 `-EPERM` 拒绝 exec，并累加拒绝计数；
- 要求内核开启 `CONFIG_BPF_LSM` 且 `bpf` 出现在 `/sys/kernel/security/lsm`
  （本机已满足，与 AppArmor 共存）；
- 控制：`bpf/sec_policy.c` 守护进程，协议 `SET <path> <cgroup|-> <0|1>`。

## 3. cgroup 资源控制

Agent 直接读写 cgroupfs（不依赖 eBPF），覆盖：

| 资源 | cgroup v1 | cgroup v2 | Tool |
| --- | --- | --- | --- |
| 内存硬/软限制 | `memory.limit_in_bytes` | `memory.max` / `memory.high` | `cgroup.set_memory` |
| 内存统计 | `memory.usage_in_bytes` / `failcnt` | `memory.current` / `memory.events` | `cgroup.memory_stats` |
| 块设备限速 | `blkio.throttle.*_bps_device` | `io.max` | `cgroup.set_io` |
| 进程数 | `pids.max` | `pids.max` | `cgroup.set_pids` |

> 在 virtio-blk 上，`blkio.throttle` 需要写**整盘** major:minor（如 `253:0`），
> 写分区号会返回 `ENODEV`；`scripts/test_io_control.py` 会自动推导。

## 4. 实测结果

环境：openEuler 24.03 SP3 + 自编译 `6.6.0-scx` 内核，2 vCPU KVM。

### 网络策略（`scripts/test_net_hook.py`）

| 指标 | 结果 |
| --- | --- |
| 基线 9000/9001 RTT | 0.692 ms / 0.612 ms |
| `drop 9000` 后连接 | 超时（已阻断） |
| 9001 交互 RTT（drop 期间） | 0.630 ms（不受影响） |
| `throttle 8 Mbps` 后 9000 吞吐 | 581.6 KiB/s |
| 未限速 9000 吞吐 | 377 234.6 KiB/s |

### 安全策略（`scripts/test_sec_hook.py`）

| 场景 | 结果 |
| --- | --- |
| cgroup 外执行目标程序 | 成功（rc=0） |
| cgroup 内执行被保护程序 | `EPERM`（Operation not permitted） |
| 清除策略后再执行 | 成功（rc=0） |
| LSM 拦截计数 | 1 |

### 内存控制（`scripts/test_mem_control.py`）

| 场景 | 结果 |
| --- | --- |
| 128MB 限制下申请 220MB | 被 OOM kill（SIGKILL=9，failcnt=182） |
| Agent 提高限制到 512MB 后 | 申请成功（rc=0） |

### IO 限速（`scripts/test_io_control.py`）

| 场景 | 结果 |
| --- | --- |
| 基线写吞吐 | 195.0 MB/s |
| `blkio` 限速 10MB/s | 9.9 MB/s |
| 清除限速后 | 167.1 MB/s |

### Agent 自主决策（`scripts/ext_adaptive_demo.py`）

目标 cgroup 内同时跑 bulk（9000，持续大流量）与交互请求（9001，每 10ms 一次）：

| 指标 | 决策前 | 决策后 |
| --- | --- | --- |
| bulk 吞吐 | 573.8 MB/s | 0 MB/s（端口被 drop） |
| 交互 p50 RTT | 0.71 ms | 0.047 ms |
| 交互 p99 RTT | 6.615 ms | 0.126 ms |
| Agent 决策 | — | `drop 9000`（bulk 3.61GB vs 交互 53KB） |

说明：Agent 读取 eBPF 端口统计，发现 bulk 端口占用远超交互端口，于是通过
`net.policy` Tool 对 bulk 端口下发 drop；交互流量随后恢复到微秒级延迟。

## 5. 复现命令

```bash
sudo bash scripts/build_bpf.sh          # 构建 eBPF hook
sudo bash scripts/run_extension_demo.sh # 跑全部拓展验证
sudo bash scripts/run_extension_demo.sh # 或单独：
python3 scripts/test_net_hook.py
python3 scripts/test_sec_hook.py
python3 scripts/test_mem_control.py
python3 scripts/test_io_control.py
python3 scripts/ext_adaptive_demo.py
```

也可以用 CLI/Tool：

```bash
python3 -m schedagent ext status
python3 -m schedagent ext net set --cgroup /mnt/cgroup2/demo --action throttle --port 9000 --rate-bps 4000000
python3 -m schedagent ext net stats
python3 -m schedagent ext sec set --path /tmp/target --cgroup /mnt/cgroup2/demo --deny
python3 -m schedagent ext mem set --path /sys/fs/cgroup/memory/demo --limit-mb 256
python3 -m schedagent ext io set --path /sys/fs/cgroup/blkio/demo --device 253:0 --write-bps 10485760
python3 -m schedagent tools call net.policy --args '{"cgroup":"/mnt/cgroup2/demo","action":"monitor"}'
```

## 6. 与 CPU 调度闭环的关系

- CPU 调度闭环（`scx_agent`）与拓展 hook 共用同一套 Tool/决策框架；
- 拓展 hook 是独立守护进程，按需启动，不影响 sched_ext 闭环；
- 后续可以把网络/内存指标纳入分类器，由 Router 同时决定 CPU profile 与 hook 策略，
  形成多资源协同（当前演示已展示该决策链路的可行性）。
