# 实验方法与实测结果

## 1. 实验目标

在真实 **openEuler 24.03 LTS SP3**（自编译 `6.6.0-scx`）环境上，系统验证：

1. **感知与分类准确性**：合成低延迟负载与真实混部 HTTP+SQLite 负载被正确识别为 `latency_sensitive`，纯计算负载识别为 `throughput_bound`；
2. **闭环与回滚有效性**：有显著收益的策略被保留（`kept=True`），无收益策略主动回滚（`kept=False`）；
3. **消融归因与专家对比**：明确区分 `nice=-10` 静态权重与 `scx_agent --auto-boost` 内核态机制的各自贡献，并与内核自带 `scx_simple` / `scx_qmap` 同台对比；
4. **在线学习决策脑**：验证 `BanditPlanner`（UCB1）能探索候选专家策略、惩罚劣质策略并收敛至最优方案。

## 2. 测试环境

| 项 | 值 |
| --- | --- |
| OS | openEuler 24.03 LTS SP3（x86_64） |
| 内核 | 自编译 `6.6.0-scx`（源码基线 `6.6.0-145.3.39.170.oe2403sp3`），`CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_BPF_LSM=y` |
| CPU / 内存 | 2 vCPU / 1.6 GiB RAM（KVM 云虚机，受宿主机邻居波动影响） |
| cgroup | v1 混合层级（CPU 使用 `/sys/fs/cgroup/cpu,cpuacct/schedagent_demo`；网络/安全拓展按需挂载 `/mnt/cgroup2`） |
| 调度器 | `scx_agent`（本项目，含 `--boost`、`--auto-boost`、防饥饿 `demoted`）及内核自带 `scx_simple`、`scx_qmap` |

> 为降低云虚机抖动影响，所有闭环实验采用同一轮内「baseline → 策略后」配对对照，消融矩阵报告 3 轮中位数与完整波动范围。

## 3. 基准 workload

1. **`latency`（延迟微基准，`schedagent/bench/latency.py`）**：
   - `latprobe` 延迟探针（默认 10 ms 周期自我唤醒，统计实际与预期偏差）；
   - **4 个**后台 CPU 压力进程（`schedhog`，`nice=19`）制造运行队列竞争；闭环默认 `workers=2`、`duration=15s`。
2. **`mixed`（真实混合应用，`schedagent/bench/mixed_app.py`）**：
   - `websvc`：`ThreadingHTTPServer` + 内存 SQLite（2000 行索引表），响应真实 `GET /query?id=N` SQL 查询与 JSON 序列化；
   - 客户端每 10 ms 发起一次端到端 HTTP 请求，统计 `p50/p90/p99/max`、`QPS` 与错误数；
   - **4 个**后台批处理进程（`batchjob`，`nice=19`）持续执行 `zlib.compress`，统计批处理吞吐 `batch_mb_s`。
3. **`throughput`（纯计算吞吐，`schedagent/bench/throughput.py`）**：
   - 2 个纯计算进程（`cpubench`），统计单位时间完成迭代数（`ops/s`）。

## 4. 三负载闭环实验结果（`REPS=3, DURATION=15s`）

原始逐轮 JSONL 日志全部保存在 `results/logs/loop-*.jsonl`，汇总见 [results/summary.md](../results/summary.md) 与 [results/summary.csv](../results/summary.csv)。

| 场景 | 轮次 | 分类（置信度） | 选中 profile | 基线指标 | 策略后指标 | 变化 | 结论 |
| --- | :---: | --- | --- | ---: | ---: | ---: | --- |
| `latency` | #1 | `latency_sensitive` (0.85) | `latency` | p99 `2.1672 ms` | p99 `0.0732 ms` | **+96.62%** | 保留 |
| `latency` | #2 | `latency_sensitive` (0.85) | `latency` | p99 `1.8784 ms` | p99 `0.0933 ms` | **+95.03%** | 保留 |
| `latency` | #3 | `latency_sensitive` (0.85) | `latency` | p99 `1.5979 ms` | p99 `0.0871 ms` | **+94.55%** | 保留 |
| `mixed` | #1 | `latency_sensitive` (0.95) | `latency` | p99 `6.8863 ms` | p99 `3.8655 ms` | **+43.87%** | 保留 |
| `mixed` | #2 | `latency_sensitive` (0.95) | `latency` | p99 `7.4416 ms` | p99 `4.4711 ms` | **+39.92%** | 保留 |
| `mixed` | #3 | `latency_sensitive` (0.95) | `latency` | p99 `7.4512 ms` | p99 `4.0418 ms` | **+45.76%** | 保留 |
| `throughput` | #1 | `throughput_bound` (0.75) | `throughput` | `5,546,934 ops/s` | `5,609,998 ops/s` | +1.14% | 未达 5%，回滚 |
| `throughput` | #2 | `throughput_bound` (0.75) | `throughput` | `5,586,280 ops/s` | `5,567,442 ops/s` | -0.34% | 未达 5%，回滚 |
| `throughput` | #3 | `throughput_bound` (0.75) | `throughput` | `5,568,285 ops/s` | `5,584,646 ops/s` | +0.29% | 未达 5%，回滚 |

![Latency closed-loop p99](../results/latency_p99.svg)
![Mixed closed-loop p99](../results/mixed_p99.svg)
![Throughput closed-loop ops/s](../results/throughput.svg)

> 说明：在 `mixed` 闭环中，`latency` 档案将 `probe_nice=-10` 传入了 `mixed_app`（`websvc`），`errors=0`，`QPS≈99.93`。为严格隔离 `nice=-10` 与 `scx_agent --auto-boost` 各自贡献，我们在第 6 节给出了包含 `probe_nice=0`（纯 `scx_agent --auto-boost`）的消融矩阵。

## 5. `BanditPlanner`（UCB1）在线学习实验（5 轮 × 8s + eBPF `sched_lat`）

持久化状态见 [results/bandit_state.json](../results/bandit_state.json)：

| 迭代 | 模式 | 分类 | 选中策略 | `probe_nice` | 基线 p99 | 策略后 p99 | 相对收益 | 结论 |
| :---: | --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| 1 | `explore` | `latency_sensitive` | `latency` | -10 | `1.383 ms` | `0.0751 ms` | **+94.6%** | 保留 |
| 2 | `explore` | `latency_sensitive` | `latency_auto` | 0 | `1.1424 ms` | `0.0727 ms` | **+93.6%** | 保留 |
| 3 | `explore` | `latency_sensitive` | `balanced` | 0 | `1.6153 ms` | `0.0737 ms` | **+95.4%** | 保留 |
| 4 | `explore` | `latency_sensitive` | `scx_simple` | 0 | `1.5454 ms` | `18.5127 ms` | **-1097.9%** | 回滚 |
| 5 | **`ucb`** | `latency_sensitive` | **`balanced`** | 0 | `1.9026 ms` | `0.0782 ms` | **+95.9%** | 保留 |

`BanditPlanner` 在前 4 轮遍历候选池并准确记录 `scx_simple` 的巨大负收益（`mean_reward = -10.979`），第 5 轮基于 UCB1 自动利用此前表现最优的纯 `--auto-boost` 策略 `balanced`（完全不依赖 `nice=-10` 或进程名硬编码）。

## 6. 消融实验与调度器矩阵

### 6.1 `latency` 消融矩阵（`reps=3, duration=12s, workers=1, hogs=4`）

| 配置 | 调度器 | 参数 | `probe_nice` | 中位数 p50 (ms) | 中位数 p99 (ms) | 范围 (ms) | 相对基线 |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: |
| `cfs_baseline` | `none` | `-` | 0 | 3.3253 | 15.3287 | 1.3087 ~ 19.3491 | +0.0% |
| `cfs_nice_only` | `none` | `-` | -10 | 4.2987 | 19.3346 | 1.4732 ~ 19.4875 | -26.1% |
| `scx_simple` | `scx_simple` | `-` | 0 | 0.0617 | 14.5394 | 0.0912 ~ 16.4449 | +5.1% |
| `scx_qmap` | `scx_qmap` | `-` | 0 | 0.0620 | 10.4906 | 0.0946 ~ 19.4189 | +31.6% |
| **`scx_agent_auto`** | `scx_agent` | `--slice-us 800 --auto-boost` | **0** | **0.0741** | **1.4089** | **0.1007 ~ 1.6478** | **+90.8%** |
| `scx_agent_boost` | `scx_agent` | `--slice-us 800 --boost --auto-boost` | -10 | 0.1223 | 1.6815 | 0.1172 ~ 2.2101 | +89.0% |

![Latency ablation matrix](../results/matrix_latency.svg)

### 6.2 `mixed`（HTTP+SQLite + 批处理）消融矩阵（`reps=3, duration=12s, hogs=4`）

| 配置 | 调度器 | 参数 | `probe_nice` | 中位数 p50 (ms) | 中位数 p99 (ms) | 范围 (ms) | 中位数 QPS | 相对基线 |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: |
| `cfs_baseline` | `none` | `-` | 0 | 2.6303 | 18.2432 | 7.2612 ~ 21.4115 | 99.8 | +0.0% |
| `cfs_nice_only` | `none` | `-` | -10 | 9.0298 | 24.1562 | 7.2168 ~ 26.9715 | 82.9 | -32.4% |
| `scx_simple` | `scx_simple` | `-` | 0 | 2.2957 | 6.6886 | 4.9139 ~ 15.3664 | 99.9 | +63.3% |
| `scx_qmap` | `scx_qmap` | `-` | 0 | 3.0063 | 8.9972 | 4.2819 ~ 50.9929 | 99.9 | +50.7% |
| **`scx_agent_auto`** | `scx_agent` | `--slice-us 800 --auto-boost` | **0** | 2.8183 | **6.9154** | **5.0394 ~ 9.0101** | **99.9** | **+62.1%** |
| `scx_agent_boost` | `scx_agent` | `--slice-us 800 --boost --auto-boost` | -10 | 1.5959 | 22.3277 | 4.3082 ~ 23.0123 | 99.9 | -22.4% |

![Mixed ablation matrix](../results/matrix_mixed.svg)

### 6.3 `throughput` 调度器对比矩阵（`reps=3, duration=10s, workers=2`）

| 配置 | 调度器 | 参数 | 中位数 ops/s | 范围 | 相对基线 |
| --- | --- | --- | ---: | --- | ---: |
| `cfs_baseline` | `none` | `-` | 5,565,553 | 5,485,966 ~ 5,566,697 | +0.00% |
| `scx_simple` | `scx_simple` | `-` | 5,580,404 | 5,558,533 ~ 5,587,177 | +0.27% |
| `scx_qmap` | `scx_qmap` | `-` | 5,561,925 | 5,552,076 ~ 5,562,921 | -0.07% |
| `scx_agent_balanced` | `scx_agent` | `--slice-us 3000 --auto-boost` | 5,586,820 | 5,571,664 ~ 5,588,974 | +0.38% |
| `scx_agent_throughput` | `scx_agent` | `--slice-us 6000` | 5,567,239 | 5,477,318 ~ 5,583,585 | +0.03% |

![Throughput matrix](../results/matrix_throughput.svg)

> 附注：首次 `matrix-throughput` 运行期间曾遇到云虚机宿主短时限频（前 10 轮约 `2.79M ops/s`，随后突跳回 `5.60M ops/s`），因此我们丢弃了受污染批次并在无干扰时段完整重跑了一轮 `reps=3 × 10s`（上表所示），确保同台对比口径严格一致。

## 7. 关键机制结论

1. **性能提升核心来自 `scx_agent --auto-boost`，而非单纯调整 `nice`**：
   - 在 `latency` 消融中，`cfs_nice_only`（`nice=-10`）中位数 p99 反增至 `19.33 ms`（`-26.1%`），而**不改 nice、不依赖进程名**的 `scx_agent_auto` 稳定将 p99 压到 `1.41 ms`（范围 `0.10~1.65 ms`，**`+90.8%`**），明显优于 `scx_simple`（`14.54 ms`）和 `scx_qmap`（`10.49 ms`）。
2. **`mixed` 真实应用下的重要反直觉发现（单侧静态提权的副作用）**：
   - 在 2 vCPU 混部场景中，给服务端单侧强加 `nice=-10`（`cfs_nice_only` 或 `scx_agent_boost`）虽然降低了服务端本身执行 p50（`1.5959 ms`），但会挤压同一虚机上的 `nice=0` HTTP 客户端与子线程，造成客户端端到端 p99 长尾飙升（`24.16 ms` / `22.33 ms`）。
   - 相比之下，纯内核态自动交互识别的 **`scx_agent_auto`**（`probe_nice=0`）同时把交互服务端与交互客户端视为短突发任务，既保持了 `99.9 QPS` 与最小抖动范围（`5.04~9.01 ms`），又避免了 `scx_qmap` 高达 `50.99 ms` 的长尾毛刺。
3. **纯吞吐场景下闭环主动回滚是正确设计**：
   - 各调度器在纯计算吞吐上差距均 `< 0.4%`，闭环判定未达 5% 阈值后主动回滚至基线，避免无收益的内核调度切换。

## 8. 复现命令

```bash
sudo REPS=3 DURATION=15 bash scripts/run_experiment.sh
sudo python3 scripts/scheduler_matrix.py --bench latency --reps 3 --duration 12 --hogs 4
sudo python3 scripts/scheduler_matrix.py --bench mixed --reps 3 --duration 12 --hogs 4
sudo python3 scripts/scheduler_matrix.py --bench throughput --reps 3 --duration 10 --workers 2
```
