# scx_agent —— Agent 可控的 sched_ext 调度器

`scx_agent` 是本项目的 sched_ext 调度器实现（BPF + 用户态装载器），
目标是把「策略参数」暴露给 Agent：

| 参数 | 作用 | Agent 使用场景 |
| --- | --- | --- |
| `--slice-us N` | 全局时间片（微秒，100..1000000，默认 3000） | 延迟型 workload 用短 slice，吞吐型用长 slice |
| `--boost` | 开启静态优先级高优队列 | 检测到延迟敏感时，配合 nice < 0 提升指定目标进程进入 `BOOST_DSQ` |
| `--auto-boost` | 开启内核态自适应交互识别 | 无需硬编码进程名或修改 nice；对主动让出 CPU 且耗用 < 0.5 slice 的任务自动提升到 `BOOST_DSQ` |
| `-v` | 输出 libbpf 调试信息 | 排障与 verifier 日志检查 |

设计要点：

1. 普通任务进入全局 **weighted vtime 队列**（`SHARED_DSQ`，类似公平调度），保证吞吐与公平；
2. 满足 `--boost`（`nice < 0`）或 `--auto-boost`（内核态识别为短突发交互）的任务进入 **`BOOST_DSQ`**，
   插到队首并以 `SCX_KICK_PREEMPT` 触发目标 CPU 立即抢占，降低唤醒后的排队延迟；
3. **防饥饿保护**：在 `stopping()` 中监测耗尽整个时间片仍处于 runnable 状态的任务，
   自动将其标记为 `demoted` 并强制回落到 `SHARED_DSQ` 公平队列调度一轮（累计 `demoted` 计数器），
   避免高优先级计算型突发任务饿死普通负载；
4. 参数在装载前通过 BPF rodata 注入，Agent 只需重新加载调度器即可切换策略，
   无需改内核、无需重启节点。

> 编译：本调度器复用内核源码 `tools/sched_ext` 的构建系统，见
> `scripts/build_scx.sh`。它依赖内核源码树、`clang`、`libbpf`、`bpftool`
> 以及运行内核的 BTF（`/sys/kernel/btf/vmlinux`）。
