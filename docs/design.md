# 设计说明

## 1. 目标

在 openEuler 24.03 LTS SP3 上构建一个**用户态自适应资源管控 Agent**：融合 `/proc`、cgroup 与 eBPF `sched_lat` 感知目标 workload 的运行特征，通过可插拔的决策脑（`RulePlanner` / `BanditPlanner` / `LLMPlanner` + Safety Gate）动态选择并参数化 `sched_ext`（scx）调度策略及多资源 hook，形成「感知 → 分类 → 决策 → 执行 → 评估 → 保留/回滚 → 奖励反馈」的闭环。

系统架构图见 [architecture.svg](architecture.svg)。

## 2. 分层架构

| 层 | 模块 | 职责 |
| --- | --- | --- |
| 感知 | `sensors/procfs.py` | `/proc/stat`、`/proc/loadavg`、`/proc/<pid>/schedstat`，兼容混合 cgroup v1+v2 解析（优先 `cpu` 控制器） |
| 感知 | `sensors/cgroup.py` | cgroup v1/v2 的 CPU 权重/配额/cpuset/内存/IO/pids 采样与控制 |
| 感知 | `sensors/ebpf.py` + `bpf/sched_lat.*` | 基于 `tp_btf/sched_wakeup`、`sched_wakeup_new`、`sched_switch` 的内核级唤醒延迟 per-CPU log2 直方图 |
| 感知 | `runtime/scx.py` | `sched_ext` sysfs 探测（兼容 `/sys/kernel/sched_ext`）、装载/卸载、防僵尸进程回收 |
| 认知 | `workload/features.py` | 提取可解释标量特征（`wake_rate`、`run_delay_ms`、`invol_ratio`、`ebpf_p99_ms`、`mem_usage_ratio`、`net_hot_port/bytes`），过滤 Agent 自身与守护进程 |
| 认知 | `workload/classifier.py` | 可配置阈值打分分类：idle / io_bound / latency_sensitive / throughput_bound / mixed |
| 决策脑 | `brain/planner.py` | `RulePlanner`（确定性默认）、`BanditPlanner`（上下文 UCB1 在线学习路由器）、`LLMPlanner`（OpenAI 兼容 API + 白名单 Safety Gate + 自动回退） |
| 策略 | `policy/profiles.py`、`policy/router.py` | 专家策略档案（含 `latency_auto`、`scx_simple` 与 `*_fallback`）与多资源字段 |
| 执行 | `policy/apply.py` | 装载 scx、调整 cgroup CPU/内存/IO 与任务 nice/亲和性、联动 `net_policy` hook；支持 `dry_run` 与测量期间持续 `enforce()` |
| 接口 | `tools/` + `skills/` | JSON-Schema Tool 注册表（19+ 个工具）+ TOML Skill 编排（支持 `{{var\|default}}` 默认占位符） |
| 闭环 | `loop/controller.py` | 基线对照测量 → 决策脑规划 → 多资源联动执行 → 再测量 → 评分 → 保留/回滚 → 奖励反馈，JSONL 记录 |

## 3. 感知指标

| 指标 | 来源 | 用途 |
| --- | --- | --- |
| CPU 利用率 / iowait | `/proc/stat` 增量 | 区分计算密集、IO 密集、空闲 |
| 运行/阻塞队列 | `procs_running` / `procs_blocked` | 负载压力与 IO 阻塞 |
| 上下文切换速率 | `ctxt` 增量 | 唤醒频率 |
| 进程 CPU% | `/proc/<pid>/stat` utime+stime 增量 | 目标 workload 负载 |
| 运行队列等待 | `/proc/<pid>/schedstat` wait 增量 | 调度延迟直接证据 |
| 主动/被动切换 | `/proc/<pid>/status` ctxt switches | 延迟敏感性、抢占程度 |
| 内核级唤醒延迟直方图 | `bpf/sched_lat`（`tp_btf`） | 无采样盲区的全局 wakeup→switch 延迟 p50/p90/p99/max |
| 内存压力 / 网络热点端口 | cgroup `memory.*` / `net_policy` `port_stats` | 支撑多资源联动管控决策 |
| sched_ext 状态 | `/sys/kernel/sched_ext/*` | 调度器是否生效及计数器 |

## 4. 分类规则（可解释、可配置）

对每类给出 0~1 分数，取最高者；阈值全部通过 `Classifier.__init__` 注入（`idle_cpu=0.08`、`io_wait=0.15`、`latency_wake=40.0`、`latency_delay=0.3`、`latency_invol=0.15`、`throughput_cpu=0.60`）：

- **latency_sensitive**：`wake_rate ≥ 40/s`、`run_delay_ms ≥ 0.3ms` 或 `ebpf_p99_ms ≥ 0.3ms`、`invol_ratio ≥ 0.15`
- **throughput_bound**：`wake_rate < 40/s` 且 `CPU ≥ 0.60`、被动切换少
- **io_bound**：`iowait ≥ 0.15` 或 `blocked ≥ 2`
- **idle**：CPU 与目标 workload 均空闲
- **mixed**：处于中间区间，不极端

分类结果连同特征一起写入 `results/logs/loop-*.jsonl`，便于复盘与在线学习。

## 5. 策略档案（专家调度器）

| profile | 调度器与参数 | 任务级调整 | 适用 |
| --- | --- | --- | --- |
| `latency` | `scx_agent --slice-us 800 --boost --auto-boost` | 目标延迟探针 `nice=-10`（`task_comm="latprobe"`） | 高频唤醒、强延迟保障场景 |
| `latency_auto` | `scx_agent --slice-us 800 --auto-boost` | **无**（不改 nice、不依赖进程名） | 任意交互/Web/数据库混部负载 |
| `throughput` | `scx_agent --slice-us 6000` | 无 | 纯计算、低唤醒吞吐负载 |
| `io` | `scx_agent --slice-us 2000` + cgroup shares | 无 | IO 等待较多负载 |
| `balanced` | `scx_agent --slice-us 3000 --auto-boost` | 无 | 混合负载 |
| `scx_simple` | `scx_simple`（内核自带） | 无 | 专家候选与对照基线 |
| `*_fallback` | 不启用 scx | 按策略调整 nice / cgroup shares | 内核不支持 `sched_ext` 时自动降级 |

`scx_agent` 内核态机制见 [scx/README.md](../scx/README.md)：
- 普通任务走 `SHARED_DSQ`（weighted vtime 公平队列）；
- `--boost`（`nice < 0`）或 `--auto-boost`（主动睡眠且仅消耗 < 0.5 slice 的短突发交互任务）进入 `BOOST_DSQ` 队首并触发 `SCX_KICK_PREEMPT` 立即抢占；
- **防饥饿保护**：若任务耗尽整个 slice 仍处于 `runnable` 状态，自动置 `demoted=1` 回落至 `SHARED_DSQ` 公平调度一轮并累加 `demoted` 计数。

## 6. 三种可插拔决策脑（呼应参考论文）

1. **`RulePlanner`**（默认）：确定性、可离线复现，保证离线环境零外部依赖稳定运行；
2. **`BanditPlanner`**（`--planner bandit`，受 *Mixture-of-Schedulers* 启发）：以上下文（workload `label`）维护 UCB1 收益估计，在多个专家策略档案（`latency` / `latency_auto` / `balanced` / `scx_simple` / `throughput`）之间在线探索与利用，实测收益 `gain` 经 `observe()` 实时回写并持久化至 `results/bandit_state.json`；
3. **`LLMPlanner`**（`--planner llm`，受 *Towards Agentic OS* 启发）：接入 OpenAI 兼容接口（纯标准库 `urllib`），返回结果必须通过 **Safety Gate** 白名单与内核能力校验；未配置 `OPENAI_API_KEY`、超时或返回非法策略时自动回退 `RulePlanner`。

## 7. 闭环与多资源协同

1. 应用 `baseline`（非 `dry_run` 模式），运行基线测量窗口；
2. 提取特征（若开启 `--ebpf` 或挂载 `net_cgroup`/`mem_cgroup` 则自动并入）并分类；
3. 由 `planner.plan()` 给出决策；若 `net_cgroup` 下 eBPF 观测到热点端口流量超过 1 MB，自动在本次 `Profile` 中联动挂载 `net_action="drop"`，实现 CPU + 网络协同管控；
4. 应用策略（支持 `--dry-run` 只演练不改系统状态），测量期间每秒 `enforce()`；
5. 评分：延迟/混合应用用 `-p99_ms`，吞吐用 `ops/s`；相对提升达阈值（默认 5%）才判定 `kept=True`，并将 `gain` 反馈给决策脑；
6. 未达阈值则主动回滚基线；达标且启用 `--keep` 时保持最优策略运行（批处理实验默认轮末复位以保证各轮独立对照）。全过程写入 `results/logs/loop-*.jsonl`。
