# 设计说明

## 1. 目标

在 openEuler 24.03 SP3 上构建一个**用户态自适应资源管控 Agent**：持续感知目标
workload 的运行特征，选择/参数化一个 sched_ext（scx）调度策略，并形成
「感知 → 决策 → 执行 → 评估 → 保留/回滚」的闭环。

## 2. 分层架构

| 层 | 模块 | 职责 |
| --- | --- | --- |
| 感知 | `sensors/procfs.py` | `/proc/stat`、`/proc/loadavg`、`/proc/<pid>/schedstat`，计算 CPU 利用率、上下文切换速率、进程 CPU/等待时间 |
| 感知 | `sensors/cgroup.py` | cgroup v1/v2 的 CPU 权重/配额/cpuset/内存采样与控制 |
| 感知 | `runtime/scx.py` | sched_ext sysfs 状态、调度器装载/卸载、统计读取 |
| 认知 | `workload/features.py` | 把快照转为可解释特征（wake_rate、run_delay、invol_ratio…） |
| 认知 | `workload/classifier.py` | 阈值打分分类：idle / io_bound / latency_sensitive / throughput_bound / mixed |
| 决策 | `policy/profiles.py` | 专家策略档案（调度器 + 参数 + cgroup/任务调整） |
| 决策 | `policy/router.py` | 分类 → profile；sched_ext 不可用时自动降级 |
| 决策 | `brain/planner.py` | RulePlanner（默认）/ LLMPlanner（可选，OpenAI 兼容接口） |
| 执行 | `policy/apply.py` | 装载 scx、调整 cgroup、调整任务 nice/亲和性；测量期间持续 `enforce()` |
| 执行 | `runtime/tasks.py` | nice / affinity / 调度策略 |
| 接口 | `tools/` | Tool 注册表（JSON Schema）+ Skill（TOML 组合） |
| 闭环 | `loop/controller.py` | 基线测量 → 决策 → 应用 → 再测量 → 评分 → 保留/回滚，JSONL 记录 |

## 3. 感知指标

| 指标 | 来源 | 用途 |
| --- | --- | --- |
| CPU 利用率 / iowait | `/proc/stat` 增量 | 区分计算密集、IO 密集、空闲 |
| 运行/阻塞队列 | `procs_running` / `procs_blocked` | 负载压力与 IO 阻塞 |
| 上下文切换速率 | `ctxt` 增量 | 唤醒频率 |
| 进程 CPU% | `/proc/<pid>/stat` utime+stime 增量 | 目标 workload 负载 |
| 运行队列等待 | `/proc/<pid>/schedstat` wait 增量 | 调度延迟的直接证据 |
| 主动/被动切换 | `/proc/<pid>/status` ctxt switches | 延迟敏感性、抢占程度 |
| sched_ext 状态 | `/sys/sched_ext/*` | 调度器是否生效及计数器 |

## 4. 分类规则（可解释）

对每类给出 0~1 分数，取最高者；规则与阈值见 `workload/classifier.py`：

- **latency_sensitive**：wake_rate ≥ 40/s、平均 run_delay ≥ 0.8ms、被动切换占比 ≥ 0.25
- **throughput_bound**：CPU ≥ 0.60、唤醒频率低、被动切换少
- **io_bound**：iowait ≥ 0.15 或 blocked ≥ 2
- **idle**：CPU 与目标 workload 都接近空闲
- **mixed**：以上都不极端

分类结果会连同特征一起写入 JSONL，便于复盘和调参。

## 5. 策略档案（专家调度器）

| profile | sched_ext 配置 | 任务级调整 | 适用 |
| --- | --- | --- | --- |
| `latency` | `scx_agent --slice-us 800 --boost` | 目标延迟探针 nice=-10（提升权重 → 进入 BOOST_DSQ） | 高频唤醒、对排队延迟敏感 |
| `throughput` | `scx_agent --slice-us 6000` | 无 | 纯计算、低唤醒 |
| `io` | `scx_agent --slice-us 2000` + cgroup shares | 无 | IO 等待多 |
| `balanced` | `scx_agent --slice-us 3000` | 无 | 混合负载 |
| `latency_fallback` | 不启用 scx | 延迟探针 nice=-10 | 内核没有 sched_ext 时 |

`scx_agent` 的设计见 `scx/README.md`：普通任务走全局 weighted vtime 队列，
被提升权重的任务进入高优先级 FIFO 队列，`dispatch()` 优先消费。

## 6. 闭环与回滚

1. 先应用 `baseline`（不启用 scx），测量基线窗口；
2. 计算特征 → 分类 → 路由出 profile；
3. 应用 profile（装载 scx / 调整 cgroup），测量窗口内每秒 `enforce()` 任务级策略；
4. 评分：延迟用 `-p99`，吞吐用 `ops/s`；提升超过 `improvement_threshold` 才保留；
5. 未达阈值则回滚 baseline，并结束 scx 进程；全过程写入 `results/logs/loop-*.jsonl`。

## 7. 可扩展性

- **新增 Tool**：在 `tools/builtin.py` 用 `@tool(...)` 注册即可被 CLI/LLM 调用；
- **新增 Skill**：在 `skills/` 增加 TOML，组合已有 Tool；
- **新增策略**：在 `policy/profiles.py` 添加 Profile，并在 `configs/agent.toml` 中覆盖参数；
- **新增感知**：实现 `sensors/` 下的采样器，并在 `Collector.snapshot()` 合并；
- **eBPF 扩展**：sched_ext 是 eBPF 调度 hook；同一套 Tool/Router 机制已接入
  cgroup_skb（网络策略）、LSM（安全策略）与 cgroup 资源控制，详见
  [extensions.md](extensions.md)。

## 8. 与 LLM Agent 的关系

`brain/planner.py` 定义了 Planner 接口：

- `RulePlanner`：默认、确定性、可离线复现，保证评审环境无 API key 也能运行；
- `LLMPlanner`：可选接入 OpenAI 兼容接口，把 Tool Schema 作为 function calling
  暴露给模型，由模型输出 `{reason, tool_calls}`，再由 Tool 层校验执行。

这对应参考论文中「LLM 作为决策器、sched_ext 作为执行器」的思路，同时保留
确定性回退路径，符合竞赛要求的可复现性。
