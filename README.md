# 面向 openEuler 的自适应资源管控 Agent

> 一个运行在用户态的自适应资源管控 Agent：感知 workload 特征，选择并参数化
> sched_ext / scx 调度策略，通过「测量 → 评估 → 保留/回滚」闭环持续优化；
> 同时以 eBPF 作为系统侧 hook，扩展到网络策略、安全策略与 cgroup 资源控制。

## 一、项目目标

设计并实现一个运行在用户态的自适应资源管控 Agent 框架：

1. 感知系统中 workload 的运行特征与资源需求；
2. 根据负载特征动态选择或生成资源管理策略，重点通过 Linux sched_ext / scx
   调整 CPU 调度策略，改善目标 workload 的性能；
3. 以 eBPF 作为系统侧 hook，把策略能力扩展到网络策略、安全策略、cgroup
   资源控制等操作系统资源管理场景；
4. 提供可复现的性能对比数据与完整实验环境。

目标运行环境是 **openEuler 24.03 LTS**（x86_64），代码同样兼容其他现代 Linux 发行版。

## 二、架构与能力

`schedagent` 是一个**纯用户态、零第三方运行时依赖**的自适应资源管控 Agent：

```
                      ┌──────────────────────────────┐
   workload  ────────▶│  sensors   /proc · cgroup ·  │
   (cgroup)           │            sched_ext 计数     │
                      └──────────────┬───────────────┘
                                     │ Snapshot
                      ┌──────────────▼───────────────┐
                      │  workload  特征提取 + 分类    │
                      │  idle/io/latency/throughput  │
                      └──────────────┬───────────────┘
                                     │ Classification
                      ┌──────────────▼───────────────┐
                      │  policy    Router → Profile   │
                      │  (专家策略路由 / fallback)     │
                      └──────────────┬───────────────┘
                                     │ Decision
                      ┌──────────────▼───────────────┐
                      │  runtime  scx 装载/卸载       │
                      │  cgroup 权重 · nice · 亲和性  │
                      └──────────────┬───────────────┘
                                     │ ApplyResult
                      ┌──────────────▼───────────────┐
                      │  loop  测量 → 对比 → 保留/回滚 │
                      └──────────────────────────────┘
```

核心能力与设计目标对应关系：

| 设计目标 | 实现 |
| --- | --- |
| 可扩展的用户态 Agent 框架 | `schedagent/` 分层：sensors / workload / policy / runtime / tools / loop |
| 标准化 Tool / Skills 接口 | `schedagent/tools/`：JSON-Schema 描述 + 注册表 + Skill(TOML) 组合，可被 CLI/脚本/LLM 调用 |
| 感知 workload 并调整 CPU 调度 | `/proc`（CPU、schedstat、上下文切换）+ cgroup 采样，规则分类器输出五类 workload |
| 集成 sched_ext / scx 形成闭环 | `scx/scx_agent.bpf.c` 自定义调度器（BPF struct_ops）+ 用户态装载器；Agent 按分类结果选择调度器与参数 |
| eBPF 作为 hook 扩展 | 网络：`cgroup_skb` 统计/drop/限速；安全：`lsm/bprm_check_security` 拒绝 exec；资源：cgroup 内存/IO/pids（见 `docs/extensions.md`） |
| 性能对比数据与可复现环境 | `schedagent bench`（latency/throughput）+ `scripts/run_experiment.sh` + `results/summary.*` |
| 兼容官方 openEuler 内核 | 官方内核源码重编开启 `CONFIG_SCHED_CLASS_EXT`（见 `docs/kernel.md`）；不支持的机器自动降级到 cgroup/nice 闭环 |

## 三、快速开始

### 1. 环境要求

- openEuler 24.03 LTS（x86_64），root 权限
- 内核开启 `CONFIG_SCHED_CLASS_EXT=y`（**官方内核默认关闭**，需按 `docs/kernel.md` 重编；源码里已回合该特性）
- 工具链：`clang >= 16`、`libbpf`、`bpftool`、`gcc/make`
- Python >= 3.9（仅标准库，可选 matplotlib 画图）

### 2. 一键安装与构建

```bash
sudo bash scripts/bootstrap.sh          # 安装依赖
sudo bash scripts/build_kernel_scx.sh   # 重编内核（仅打开 sched_ext 开关）
sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh   # 安装并 kexec 试启动
sudo reboot                             # 或 kexec 验证后重启

bash scripts/build_scx.sh               # 构建 scx_agent 与示例调度器
bash scripts/verify_sched_ext.sh        # 校验 sched_ext 与装载闭环
```

### 3. 运行

```bash
# 环境自检 / 状态 / 快照 / 分类
python3 -m schedagent env-check
python3 -m schedagent status
python3 -m schedagent classify --cgroup /sys/fs/cgroup/cpu,cpuacct/schedagent_demo

# 单次自适应闭环（感知 → 决策 → 应用 → 评估 → 回滚）
sudo bash scripts/run_demo.sh latency

# 完整对比实验（latency / throughput，多轮，自动汇总）
sudo bash scripts/run_experiment.sh
```

### 4. Tool / Skill 接口

```bash
python3 -m schedagent tools list
python3 -m schedagent tools call system.status
python3 -m schedagent tools call scx.load --args '{"name":"scx_agent","args":["--slice-us","800","--boost"]}'
python3 -m schedagent skill list
python3 -m schedagent skill run inspect --set cgroup=/sys/fs/cgroup/cpu,cpuacct/schedagent_demo
```

## 四、实测结果

> 数据由 `scripts/run_experiment.sh` 在 openEuler 24.03（自编译 sched_ext 内核，2 vCPU）上生成，
> 原始记录见 `results/logs/`，汇总见 `results/summary.md`、`results/summary.csv`。

**测试环境**：openEuler 24.03 LTS SP3，自编译内核 `6.6.0-scx`（`CONFIG_SCHED_CLASS_EXT=y`，源码基线 `6.6.0-145`），
2 vCPU KVM 虚机；latency 场景 1 个延迟探针（10ms 周期）+ 4 个 nice=19 后台压力进程；每轮 20s，3 轮。

| 场景 | 分类 | 策略 | 基线 p99 | 自适应 p99 | 提升 | 闭环结论 |
|---|---|---|---|---|---|---|
| latency #1 | latency_sensitive | `scx_agent --slice-us 800 --boost` | 1.699 ms | 0.0748 ms | **95.6%** | 保留 |
| latency #2 | latency_sensitive | 同上 | 1.354 ms | 0.0994 ms | **92.7%** | 保留 |
| latency #3 | latency_sensitive | 同上 | 1.943 ms | 0.0752 ms | **96.1%** | 保留 |

| 场景 | 分类 | 基线吞吐 | 自适应吞吐 | 变化 | 闭环结论 |
|---|---|---|---|---|---|
| throughput #1 | throughput_bound | 5.535 M ops/s | 5.610 M ops/s | +1.35% | 未达 5% 阈值，回滚 |
| throughput #2 | throughput_bound | 5.574 M ops/s | 5.567 M ops/s | -0.11% | 回滚 |
| throughput #3 | throughput_bound | 5.580 M ops/s | 5.545 M ops/s | -0.62% | 回滚 |

**解读**：

- 对延迟敏感型 workload，Agent 自动识别 `latency_sensitive`，装载 `scx_agent`、缩短 slice 并把探针提升到
  高优先级队列，p99 唤醒延迟从毫秒级降到 **~75 微秒**；
- 对纯吞吐型 workload，Agent 识别 `throughput_bound` 并切换到长 slice 策略；由于提升未达 5% 阈值，
  闭环**主动回滚**到基线，避免无收益的调度器切换（这正是自适应闭环的预期行为）；
- 云主机存在邻居噪声，每轮数字有波动，原始记录与逐轮数据见 `results/summary.md`、`results/logs/`。

## 五、拓展：eBPF 作为系统侧 hook

在 CPU 调度闭环之外，Agent 通过统一的「hook 守护进程 + Tool」框架扩展到
**网络策略、安全策略、cgroup 资源控制**：

| 方向 | 实现 | 实测 |
| --- | --- | --- |
| 网络策略 | `cgroup_skb` eBPF：按服务端口统计 / drop / 令牌桶限速 | drop 后 bulk 端口被阻断；8Mbps 限速下吞吐 581.6 KiB/s（未限速 377 MB/s） |
| 安全策略 | `lsm/bprm_check_security`：按 inode+设备+cgroup 拒绝 exec | cgroup 内执行被保护程序返回 `EPERM`，cgroup 外正常 |
| 内存控制 | cgroup `memory.limit_in_bytes/soft_limit` | 128MB 限制下 OOM；Agent 提升到 512MB 后申请成功 |
| IO 控制 | cgroup `blkio.throttle.*_bps_device` | 195.0 MB/s → 9.9 MB/s → 清除后 167.1 MB/s |
| Agent 自主决策 | 读取 eBPF 端口统计 → 对 bulk 端口下发 drop | 交互 p99 RTT 6.615ms → 0.126ms，bulk 573.8 MB/s → 0 |

```bash
sudo bash scripts/build_bpf.sh           # 构建网络/安全 eBPF hook
sudo bash scripts/run_extension_demo.sh  # 一键验证全部拓展能力
python3 -m schedagent ext status         # 查看 hook 状态
```

详见 [docs/extensions.md](docs/extensions.md)。

## 六、目录结构

```
schedagent/           Agent 主体（sensors/workload/policy/runtime/tools/brain/loop/bench/extensions）
scx/                  scx_agent 调度器（BPF + 用户态装载器）
bpf/                  eBPF 网络策略(cgroup_skb) / 安全策略(LSM) 程序与守护进程
configs/              agent.toml（闭环参数、profile 覆盖、路由表）
skills/               Skill 组合示例（TOML）
scripts/              环境安装、内核重编、scx/BPF 构建、实验与拓展演示
tests/                单元测试（分类/路由/工具/Skill/cgroup/扩展）
docs/                 设计、内核、拓展与复现说明
results/              实验数据与图表
```

## 七、设计文档

- [设计说明](docs/design.md)：架构、感知指标、分类规则、策略路由、闭环与回滚
- [内核与 sched_ext](docs/kernel.md)：为什么官方内核不支持、如何重编与验证
- [拓展：eBPF 系统侧 hook](docs/extensions.md)：网络/安全/资源控制的设计与实测
- [复现指南](docs/reproduce.md)：从裸机到实验结果的完整步骤

## 八、参考

- sched_ext / scx：<https://github.com/sched-ext/scx>
- *Towards Agentic OS: An LLM Agent Framework for Linux Schedulers*
- *Mixture-of-Schedulers: An Adaptive Scheduling Agent as a Learned Router for Expert Policies*
