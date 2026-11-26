# scx_agent —— Agent 可控的 sched_ext 调度器

`scx_agent` 是本项目的 sched_ext 调度器实现（BPF + 用户态装载器），
目标是把「策略参数」暴露给 Agent：

| 参数 | 作用 | Agent 使用场景 |
| --- | --- | --- |
| `--slice-us N` | 全局时间片 | 延迟型 workload 用短 slice，吞吐型用长 slice |
| `--boost` | 开启高优先级队列 | 检测到延迟敏感时，配合 nice 提升目标进程权重 |
| ` N` | 进入高优先级队列的权重阈值 | 只提升被 Agent 显式调高权重的目标任务 |

设计要点：

1. 普通任务进入全局 **weighted vtime 队列**（类似公平调度），保证吞吐与公平；
2. 被提升的任务进入 **BOOST_DSQ**，以 FIFO 语义优先被 `dispatch()` 取走，
   降低唤醒后的排队延迟；
3. 参数在装载前通过 BPF rodata 注入，Agent 只需重新加载调度器即可切换策略，
   无需改内核、无需重启节点。

> 编译：本调度器复用内核源码 `tools/sched_ext` 的构建系统，见
> `scripts/build_scx.sh`。它依赖内核源码树、`clang`、`libbpf`、`bpftool`
> 以及运行内核的 BTF（`/sys/kernel/btf/vmlinux`）。
