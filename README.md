# 面向 openEuler 的自适应资源管控 Agent

> 一个运行在用户态的自适应资源管控 Agent：融合 /proc、cgroup 与 eBPF sched_lat 感知 workload，
> 通过 RulePlanner / BanditPlanner（UCB1）/ LLMPlanner（Safety Gate）选择并参数化 sched_ext / scx_agent 调度策略，
> 同时以 eBPF 作为系统侧 hook 扩展到网络策略、安全策略与 cgroup 资源控制。
>
> **运行环境**：openEuler 24.03 LTS SP3（6.6.0-scx）　|　**许可证**：源码 [GPL-2.0-only](LICENSE) / 文档 [CC BY-SA 4.0](docs/LICENSE-DOCS.md)

## 一、架构与核心能力

![系统架构图](docs/architecture.svg)

`schedagent` 是一个**纯用户态、零第三方运行时依赖**（Python >= 3.11 标准库）的自适应资源管控 Agent：

| 设计目标 | 实现 |
| --- | --- |
| 可扩展的用户态 Agent 框架 | `schedagent/` 分层：sensors / workload / brain / policy / runtime / tools / loop |
| 标准化 Tool / Skills 接口 | `schedagent/tools/`：JSON-Schema 描述 + 注册表（19+ 工具）+ Skill（TOML，支持 `{{var\|default}}`） |
| 感知 workload 并调整 CPU 调度 | `/proc`（兼容混合 cgroup v1+v2）+ cgroup + **eBPF `sched_lat`**（`tp_btf` 唤醒延迟直方图） |
| 可插拔决策脑与在线学习 | `RulePlanner`（确定性默认）/ **`BanditPlanner`**（UCB1 在线学习）/ **`LLMPlanner`**（OpenAI 兼容 + Safety Gate 回退） |
| 集成 `sched_ext` / `scx` 形成闭环 | 自研 `scx/scx_agent.bpf.c`：支持 `--boost`、`--auto-boost`（免硬编码进程名交互识别）与防饥饿 `demoted` 降级 |
| eBPF 作为 hook 扩展 | 网络 `cgroup_skb`（统计/drop/限速，修复 802.1Q VLAN）+ 闭环联动；安全 LSM `bprm_check_security`（修复 `MKDEV` `s_dev`）；cgroup 内存/IO/pids |
| 性能对比数据与可复现环境 | `latency` / **`mixed`（HTTP+SQLite+批处理）** / `throughput` 闭环 + 三张消融矩阵 + 原始 JSONL 日志 + 零依赖 SVG 图表 |
| 在 openEuler 24.03 SP3 上运行 | 官方 `6.6.0-145` 源码重编开启 `CONFIG_SCHED_CLASS_EXT=y`（`6.6.0-scx`）；不支持的内核自动降级至 `*_fallback` |

## 二、快速开始

### 1. 环境要求

- openEuler 24.03 LTS SP3，root 权限
- 内核开启 `CONFIG_SCHED_CLASS_EXT=y`（**官方内核默认关闭**，需按 [docs/kernel.md](docs/kernel.md) 重编；源码已回合该特性）
- 工具链：`clang >= 16`、`libbpf-devel`、`bpftool`、`gcc/make`
- **Python >= 3.11**（仅标准库，零第三方运行时依赖）

### 2. 一键安装与构建

```bash
sudo bash scripts/bootstrap.sh                          # 安装依赖
sudo bash scripts/build_kernel_scx.sh                   # 重编内核（仅打开 sched_ext 开关）
sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh    # 安装并 kexec 安全试启动
sudo reboot                                             # 重启进入 6.6.0-scx

bash scripts/build_scx.sh                               # 构建 scx_agent 与示例调度器
sudo bash scripts/build_bpf.sh                          # 构建 net_policy / sec_policy / sched_lat
sudo bash scripts/verify_sched_ext.sh                   # 校验 /sys/kernel/sched_ext 与冒烟闭环
```

### 3. 运行与测试

```bash
# 单元测试（44 项）
python3 -m unittest discover -s tests -v

# 环境自检 / 工具与 Skill / eBPF 唤醒延迟感知器
python3 -m schedagent env-check
python3 -m schedagent tools list
python3 -m schedagent skill run inspect
sudo python3 -m schedagent ebpf start && sudo python3 -m schedagent ebpf stats

# 单次自适应闭环（latency / mixed / throughput）与干跑演练
sudo bash scripts/run_demo.sh latency
sudo bash scripts/run_demo.sh mixed
python3 -m schedagent run --config configs/agent.toml --bench latency --duration 4 --dry-run

# 在线学习决策脑（BanditPlanner）
sudo python3 -m schedagent run --config configs/agent.toml --planner bandit --ebpf --iterations 5 --duration 8

# 完整三负载闭环实验 + 消融与调度器矩阵 + eBPF 拓展全景验证
sudo REPS=3 DURATION=15 bash scripts/run_experiment.sh
sudo python3 scripts/scheduler_matrix.py --bench latency --reps 3 --duration 12 --hogs 4
sudo python3 scripts/scheduler_matrix.py --bench mixed --reps 3 --duration 12 --hogs 4
sudo bash scripts/run_extension_demo.sh
```

## 三、实测结果

> 所有数据均在 **openEuler 24.03 LTS SP3**（自编译 `6.6.0-scx`，2 vCPU KVM）实测生成；
> 原始逐轮记录见 `results/logs/loop-*.jsonl`，汇总见 [results/summary.md](results/summary.md)、[results/summary.csv](results/summary.csv)。

### 3.1 三负载自适应闭环（各 3 轮 × 15s）

| 场景 | 分类 | 策略 | 基线中位/范围 | 策略后 | 提升 | 闭环结论 |
| --- | --- | --- | --- | --- | --- | --- |
| `latency` | `latency_sensitive` | `scx_agent --slice-us 800 --boost --auto-boost` | p99 `1.598~2.167 ms` | p99 `0.073~0.093 ms` | **+94.55%~+96.62%** | 3/3 保留 |
| `mixed`（HTTP+SQLite+批处理） | `latency_sensitive` | 同上 | p99 `6.886~7.451 ms` | p99 `3.866~4.471 ms` | **+39.92%~+45.76%** | 3/3 保留 |
| `throughput` | `throughput_bound` | `scx_agent --slice-us 6000` | `5.55~5.59 M ops/s` | `5.57~5.61 M ops/s` | `-0.34%~+1.14%` | 3/3 未达 5%，回滚 |

![Latency p99](results/latency_p99.svg)
![Mixed p99](results/mixed_p99.svg)

### 3.2 消融实验与调度器对比亮点（3 轮中位数）

完整表格见 [results/matrix-latency.md](results/matrix-latency.md)、[results/matrix-mixed.md](results/matrix-mixed.md)、[results/matrix-throughput.md](results/matrix-throughput.md)。

| 配置 | `probe_nice` | `latency` p99 中位数 | `mixed` HTTP p99 中位数 | 相对 `cfs_baseline` |
| --- | ---: | ---: | ---: | --- |
| `cfs_baseline` | 0 | `15.3287 ms` | `18.2432 ms` | +0.0% / +0.0% |
| `cfs_nice_only` | -10 | `19.3346 ms` | `24.1562 ms` | -26.1% / -32.4% |
| `scx_simple` | 0 | `14.5394 ms` | `6.6886 ms` | +5.1% / +63.3% |
| `scx_qmap` | 0 | `10.4906 ms` | `8.9972 ms`（max `50.99 ms`） | +31.6% / +50.7% |
| **`scx_agent_auto`** | **0** | **`1.4089 ms`** | **`6.9154 ms`（`5.04~9.01 ms`）** | **+90.8% / +62.1%** |

> 消融证明核心收益来自 **`scx_agent --auto-boost`** 而非单纯 `nice=-10`；在 `throughput` 同台矩阵中五种调度器均在 `5.56~5.59 M ops/s`（差距 `< 0.4%`），印证闭环主动回滚设计的合理性。`BanditPlanner` 5 轮在线学习状态见 [results/bandit_state.json](results/bandit_state.json)（探索识别 `scx_simple` 负收益 `-10.98` 并于第 5 轮通过 UCB1 选中 `balanced`，`+95.9%`）。

## 四、拓展：eBPF 作为系统侧 hook 与感知器

| 方向 | 实现 | 最新实测（详见 [results/extensions.md](results/extensions.md)） |
| --- | --- | --- |
| eBPF 延迟感知 | `bpf/sched_lat`（`tp_btf/sched_wakeup` + `sched_switch`） | 4s 采集 781 次切换：`avg=38.25μs, p50=3μs, p99=1023μs` |
| 网络策略 | `cgroup_skb`：按服务端口统计/drop/限速（修复 VLAN） | `drop 9000` 阻断超时，9001 正常；8Mbps 限速 `607.1 KiB/s` vs `301,956.6 KiB/s` |
| 安全策略 | `lsm/bprm_check_security`（修复 `MKDEV` `s_dev`） | `tmpfs`（`major=0`）与 `/dev/vda2` ext4 磁盘（`major=253, minor=2`）均 `EPERM` 拦截，`denials=2` |
| 内存控制 | cgroup `memory.limit_in_bytes` / `soft_limit` | 128MB 限制触发 OOM（`SIGKILL=9, failcnt=289`）；升至 512MB 成功 |
| IO 控制 | cgroup `blkio.throttle` / `io.max` | 整盘 `253:0`：`166.0 MB/s → 9.9 MB/s → 178.5 MB/s` |
| Agent 网络自主决策 | 读 eBPF 端口统计 → 对 bulk 端口下发 `drop` | 交互 p99 RTT `7.47 ms → 0.499 ms`，bulk `572.33 → 0 MB/s` |

## 五、目录结构

```text
schedagent/           Agent 主体（sensors/workload/brain/policy/runtime/tools/loop/bench/extensions）
scx/                  scx_agent 调度器（BPF + 用户态装载器，含 --auto-boost 与防饥饿）
bpf/                  eBPF 网络策略(cgroup_skb) / 安全策略(LSM) / 延迟感知(sched_lat)
configs/              agent.toml（闭环参数、决策脑、路由表、profile 覆盖）
skills/               Skill 组合示例（TOML，支持默认值模板）
scripts/              环境安装、内核重编、scx/BPF 构建、实验、消融矩阵、SVG 汇总与拓展脚本
tests/                44 项单元测试（分类/路由/决策脑/闭环/防僵尸/cgroup/工具/扩展）
docs/                 架构图、设计、内核、实验、拓展、复现与文档许可证
results/              实验原始 JSONL、汇总 CSV/MD、消融矩阵与 SVG 图表
```

## 六、完整文档导航

- [架构设计说明](docs/design.md)
- [openEuler 内核与 sched_ext](docs/kernel.md)
- [实验方法、消融分析与完整图表](docs/experiments.md)
- [拓展：eBPF 系统侧 hook 与感知器](docs/extensions.md)
- [复现指南与已知限制](docs/reproduce.md)
- [文档许可证（CC BY-SA 4.0）](docs/LICENSE-DOCS.md)

## 七、参考

- sched_ext / scx：<https://github.com/sched-ext/scx>
- 《Linux 内核可编程与 AI 驱动的资源控制或成为未来的主流》：<https://mp.weixin.qq.com/s/ewC8gTMRvm2NO6ywoproAA>
- *Towards Agentic OS: An LLM Agent Framework for Linux Schedulers*
- *Mixture-of-Schedulers: An Adaptive Scheduling Agent as a Learned Router for Expert Policies*
