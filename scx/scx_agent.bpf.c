/* SPDX-License-Identifier: GPL-2.0 */
/*
 * scx_agent —— Agent 可控的 sched_ext 调度器。
 *
 * 设计：
 *   - 默认使用全局 weighted vtime 队列（类似 EEVDF 的公平共享），
 *     适合吞吐型 workload；
 *   - 当 --boost 打开时，nice < 0 的任务（Agent 通过 setpriority 提升）
 *     进入高优先级 BOOST_DSQ，并在入队时请求目标 CPU 立即抢占，
 *     适合唤醒频繁、对排队延迟敏感的 workload；
 *   - slice_ns 与 boost 开关由用户态在装载前通过 rodata 注入，
 *     Agent 因此可以在运行时切换不同「专家策略」。
 *
 * 该文件基于内核 tools/sched_ext/scx_simple.bpf.c（GPL-2.0）改写。
 */

#include <scx/common.bpf.h>

char _license[] SEC("license") = "GPL";

const volatile u64 slice_ns = 3000000ULL;
const volatile bool boost = false;

UEI_DEFINE(uei);

static u64 vtime_now;

#define SHARED_DSQ 0
#define BOOST_DSQ 1

/* 0: local queueing, 1: shared queueing, 2: boosted queueing */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(key_size, sizeof(u32));
	__uint(value_size, sizeof(u64));
	__uint(max_entries, 3);
} stats SEC(".maps");

static void stat_inc(u32 idx)
{
	u64 *cnt_p = bpf_map_lookup_elem(&stats, &idx);

	if (cnt_p)
		(*cnt_p)++;
}

static bool is_boosted(struct task_struct *p)
{
	return boost && p->static_prio < 120;
}

s32 BPF_STRUCT_OPS(agent_select_cpu, struct task_struct *p, s32 prev_cpu, u64 wake_flags)
{
	bool is_idle = false;
	s32 cpu;

	cpu = scx_bpf_select_cpu_dfl(p, prev_cpu, wake_flags, &is_idle);
	if (is_idle) {
		stat_inc(0);
		scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, slice_ns, 0);
	}
	return cpu;
}

void BPF_STRUCT_OPS(agent_enqueue, struct task_struct *p, u64 enq_flags)
{
	if (is_boosted(p)) {
		s32 cpu = scx_bpf_task_cpu(p);

		stat_inc(2);
		/* 插到队首，并请求目标 CPU 立即抢占，避免等低权重任务用完 slice */
		scx_bpf_dsq_insert(p, BOOST_DSQ, slice_ns, enq_flags | SCX_ENQ_HEAD);
		if (cpu >= 0)
			scx_bpf_kick_cpu(cpu, SCX_KICK_PREEMPT);
		return;
	}

	stat_inc(1);
	{
		u64 vtime = p->scx.dsq_vtime;

		/* 限制空转任务累积的 vtime，最多不超过一个 slice */
		if (time_before(vtime, vtime_now - slice_ns))
			vtime = vtime_now - slice_ns;

		scx_bpf_dsq_insert_vtime(p, SHARED_DSQ, slice_ns, vtime, enq_flags);
	}
}

void BPF_STRUCT_OPS(agent_dispatch, s32 cpu, struct task_struct *prev)
{
	/* 优先消费高优先级队列，保证被提升的任务尽快运行 */
	if (scx_bpf_dsq_move_to_local(BOOST_DSQ))
		return;
	scx_bpf_dsq_move_to_local(SHARED_DSQ);
}

void BPF_STRUCT_OPS(agent_running, struct task_struct *p)
{
	if (is_boosted(p))
		return;
	if (time_before(vtime_now, p->scx.dsq_vtime))
		vtime_now = p->scx.dsq_vtime;
}

void BPF_STRUCT_OPS(agent_stopping, struct task_struct *p, bool runnable)
{
	if (is_boosted(p))
		return;

	/* 按权重反比计费，实现 weighted vtime */
	p->scx.dsq_vtime += (slice_ns - p->scx.slice) * 100 / p->scx.weight;
}

void BPF_STRUCT_OPS(agent_enable, struct task_struct *p)
{
	p->scx.dsq_vtime = vtime_now;
}

s32 BPF_STRUCT_OPS_SLEEPABLE(agent_init)
{
	s32 ret;

	ret = scx_bpf_create_dsq(SHARED_DSQ, -1);
	if (ret)
		return ret;
	return scx_bpf_create_dsq(BOOST_DSQ, -1);
}

void BPF_STRUCT_OPS(agent_exit, struct scx_exit_info *ei)
{
	UEI_RECORD(uei, ei);
}

/*
 * 注册 struct_ops。名称 agent_ops 必须与用户态 SCX_OPS_OPEN(agent_ops, ...)
 * 以及 skeleton 中的 struct_ops 成员名一致。
 */
SCX_OPS_DEFINE(agent_ops,
	       .select_cpu	= (void *)agent_select_cpu,
	       .enqueue		= (void *)agent_enqueue,
	       .dispatch	= (void *)agent_dispatch,
	       .running		= (void *)agent_running,
	       .stopping	= (void *)agent_stopping,
	       .enable		= (void *)agent_enable,
	       .init		= (void *)agent_init,
	       .exit		= (void *)agent_exit,
	       .name		= "scx_agent");
