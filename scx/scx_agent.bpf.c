/* SPDX-License-Identifier: GPL-2.0 */
/*
 * scx_agent —— Agent 可控的 sched_ext 调度器。
 *
 * 设计：
 *   - 默认使用全局 weighted vtime 队列（类似 EEVDF 的公平共享），
 *     适合吞吐型 workload；
 *   - 当 --boost 打开时，nice < 0 的任务（Agent 通过 setpriority 提升）
 *     进入高优先级 BOOST_DSQ，并在入队时请求目标 CPU 立即抢占；
 *   - 当 --auto-boost 打开时，内核态自动识别「主动让出 CPU 且只用了
 *     不足半个时间片」的交互/延迟敏感任务（无需硬编码 comm 名或修改 nice），
 *     将其动态纳入 BOOST_DSQ；
 *   - 防饥饿保护：若进入高优先级路径的任务耗尽整个时间片仍可运行（CPU 密集型），
 *     自动降级回 SHARED_DSQ 公平队列调度一轮并累计 demoted 计数；
 *   - slice_ns / boost / auto_boost 由用户态在装载前通过 rodata 注入，
 *     Agent 因此可以在运行时切换不同「专家策略」。
 *
 * 该文件基于内核 tools/sched_ext/scx_simple.bpf.c（GPL-2.0）改写。
 */

#include <scx/common.bpf.h>

char _license[] SEC("license") = "GPL";

const volatile u64 slice_ns = 3000000ULL;
const volatile bool boost = false;
const volatile bool auto_boost = false;

UEI_DEFINE(uei);

static u64 vtime_now;

#define SHARED_DSQ 0
#define BOOST_DSQ 1

/* 0: local queueing, 1: shared queueing, 2: boosted queueing, 3: demoted */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(key_size, sizeof(u32));
	__uint(value_size, sizeof(u64));
	__uint(max_entries, 4);
} stats SEC(".maps");

struct task_state {
	u8 interactive;
	u8 demoted;
};

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 8192);
	__type(key, u32);
	__type(value, struct task_state);
} task_states SEC(".maps");

static void stat_inc(u32 idx)
{
	u64 *cnt_p = bpf_map_lookup_elem(&stats, &idx);

	if (cnt_p)
		(*cnt_p)++;
}

static bool is_prio_boosted(struct task_struct *p)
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
	u32 pid = p->pid;
	struct task_state *st = bpf_map_lookup_elem(&task_states, &pid);
	bool interactive = st ? (st->interactive != 0) : false;
	bool demoted = st ? (st->demoted != 0) : false;
	bool want_boost = is_prio_boosted(p) || (auto_boost && interactive);

	if (want_boost && !demoted) {
		s32 cpu = scx_bpf_task_cpu(p);

		stat_inc(2);
		/* 插到队首，并请求目标 CPU 立即抢占，避免等低权重任务用完 slice */
		scx_bpf_dsq_insert(p, BOOST_DSQ, slice_ns, enq_flags | SCX_ENQ_HEAD);
		if (cpu >= 0)
			scx_bpf_kick_cpu(cpu, SCX_KICK_PREEMPT);
		return;
	}

	if (demoted && st)
		st->demoted = 0;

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
	if (is_prio_boosted(p))
		return;
	if (time_before(vtime_now, p->scx.dsq_vtime))
		vtime_now = p->scx.dsq_vtime;
}

void BPF_STRUCT_OPS(agent_stopping, struct task_struct *p, bool runnable)
{
	u32 pid = p->pid;
	u64 used = slice_ns > p->scx.slice ? (slice_ns - p->scx.slice) : slice_ns;

	if (runnable && p->scx.slice == 0) {
		/* 耗尽整个时间片仍可运行：视为计算型突发，触发防饥饿降级一轮 */
		struct task_state st = { .interactive = 0, .demoted = 1 };

		bpf_map_update_elem(&task_states, &pid, &st, BPF_ANY);
		stat_inc(3);
	} else if (!runnable && used < (slice_ns >> 1)) {
		/* 主动睡眠且仅占用不到半个时间片：标记为交互/延迟敏感 */
		struct task_state st = { .interactive = 1, .demoted = 0 };

		bpf_map_update_elem(&task_states, &pid, &st, BPF_ANY);
	}

	if (is_prio_boosted(p))
		return;

	/* 按权重反比计费，实现 weighted vtime */
	p->scx.dsq_vtime += used * 100 / p->scx.weight;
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
