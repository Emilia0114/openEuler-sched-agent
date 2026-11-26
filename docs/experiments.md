# 实验方法说明

## 1. 实验目标

验证 Agent 的调度闭环在真实 openEuler 环境中的效果：

1. **感知正确性**：延迟型 workload 被判为 `latency_sensitive`，计算型被判为 `throughput_bound`；
2. **调度闭环可用性**：`scx_agent` 能被加载、`/sys/sched_ext/state` 进入 `enabled`、退出后恢复；
3. **性能收益**：相对基线（不启用 sched_ext），延迟型 workload 的 p99 唤醒延迟下降、
   吞吐型 workload 的 ops/s 不下降（或提升）。

## 2. 测试环境

| 项 | 值 |
| --- | --- |
| OS | openEuler 24.03 LTS SP3（x86_64） |
| 内核 | 自编译 `6.6.0-scx`（源码基线 6.6.0-145），`CONFIG_SCHED_CLASS_EXT=y` |
| CPU | 2 vCPU（KVM 虚机，受宿主机负载影响） |
| 内存 | 1.6 GB |
| cgroup | v1 混合层级 |
| 调度器 | `scx_agent`（本项目，BPF struct_ops） |

> 云主机 CPU 存在邻居噪声，因此每个配置跑多轮（默认 3 轮），汇总表保留每轮原始值。

## 3. 基准 workload

### latency（延迟型）

- 1 个「延迟探针」进程（comm=`latprobe`），每 10ms 被唤醒一次，
  记录从唤醒信号发出到真正运行的时间；
- 2 个后台 CPU 压力进程（comm=`schedhog`，nice=19），制造运行队列竞争；
- 输出 p50/p90/p99/max、样本数、唤醒次数。

### throughput（吞吐型）

- N 个纯计算进程（comm=`cpubench`），统计单位时间完成的迭代数；
- 输出 ops/s。

实现见 `schedagent/bench/latency.py`、`schedagent/bench/throughput.py`。

## 4. 对照设计

每轮闭环内部自带对照：

```
baseline（不启用 scx，测量窗口 W）
   → 分类 → 应用 latency profile（装载 scx_agent + 提升探针权重）
   → 测量窗口 W → 比较 p99 → 保留或回滚
```

因此同一轮实验内既有基线又有策略后数据，降低环境漂移的影响。
`results/logs/loop-*.jsonl` 保存完整记录，`scripts/summarize.py` 汇总为
`results/summary.csv` / `results/summary.md`。

## 5. 复现命令

```bash
sudo REPS=3 DURATION=20 bash scripts/run_experiment.sh
```

## 6. 结果

见仓库根目录 `README.md` 的「实测结果」与 `results/summary.md`。

<!-- RESULTS -->

## 6.1 latency 场景（3 轮）

| 轮次 | 分类 | 基线 p99 (ms) | 自适应 p99 (ms) | 提升 | 结论 |
|---|---|---|---|---|---|
| 1 | latency_sensitive | 1.699 | 0.0748 | 95.6% | 保留 |
| 2 | latency_sensitive | 1.354 | 0.0994 | 92.7% | 保留 |
| 3 | latency_sensitive | 1.943 | 0.0752 | 96.1% | 保留 |

## 6.2 throughput 场景（3 轮）

| 轮次 | 分类 | 基线 (M ops/s) | 自适应 (M ops/s) | 变化 | 结论 |
|---|---|---|---|---|---|
| 1 | throughput_bound | 5.535 | 5.610 | +1.35% | 未达阈值，回滚 |
| 2 | throughput_bound | 5.574 | 5.567 | -0.11% | 回滚 |
| 3 | throughput_bound | 5.580 | 5.545 | -0.62% | 回滚 |

## 6.3 结论

1. 延迟敏感型 workload 的 p99 唤醒延迟稳定下降两个数量级（~1.5 ms -> ~0.08 ms）；
2. 吞吐型 workload 没有观察到显著收益，闭环按设计回滚，避免引入无收益的行为变化；
3. 性能收益主要来自「识别唤醒型负载 + 提升优先级 + 入队即抢占」的组合，
   而不是单纯更换调度器，说明 Agent 的感知/决策链路起了作用。

> 注：KVM 虚机的 CPU 受宿主机影响，单轮结果会有抖动；`scripts/run_experiment.sh` 支持 `REPS` 参数多轮取中位数。
