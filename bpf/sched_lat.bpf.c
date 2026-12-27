/* SPDX-License-Identifier: GPL-2.0 */
/*
 * sched_lat —— 基于 eBPF tp_btf 的内核级唤醒延迟感知器。
 *
 * 在 sched_wakeup / sched_wakeup_new 记录任务唤醒时刻，
 * 在 sched_switch 计算 next 任务的唤醒到上核延迟，
 * 以 per-CPU log2 直方图与汇总计数器暴露给用户态 Agent。
 */

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

#include "sched_lat.h"

struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 16384);
	__type(key, __u32);
	__type(value, __u64);
} wakeup_ts SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, SCHED_LAT_BUCKETS);
	__type(key, __u32);
	__type(value, __u64);
} hist SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, SLAT_SUMMARY_MAX);
	__type(key, __u32);
	__type(value, __u64);
} summary SEC(".maps");

static __always_inline __u32 log2_u64(__u64 v)
{
	__u32 r = 0;

	if (v >= (1ULL << 16)) {
		v >>= 16;
		r += 16;
	}
	if (v >= (1ULL << 8)) {
		v >>= 8;
		r += 8;
	}
	if (v >= (1ULL << 4)) {
		v >>= 4;
		r += 4;
	}
	if (v >= (1ULL << 2)) {
		v >>= 2;
		r += 2;
	}
	if (v >= (1ULL << 1))
		r += 1;
	if (r >= SCHED_LAT_BUCKETS)
		r = SCHED_LAT_BUCKETS - 1;
	return r;
}

static __always_inline void sum_inc(__u32 idx, __u64 delta)
{
	__u64 *val = bpf_map_lookup_elem(&summary, &idx);

	if (val)
		*val += delta;
}

static __always_inline void record_wakeup(struct task_struct *p)
{
	__u32 pid;
	__u64 ts;

	if (!p)
		return;
	pid = (__u32)BPF_CORE_READ(p, pid);
	if (!pid)
		return;
	ts = bpf_ktime_get_ns();
	bpf_map_update_elem(&wakeup_ts, &pid, &ts, BPF_ANY);
	sum_inc(SLAT_WAKEUPS, 1);
}

SEC("tp_btf/sched_wakeup")
int BPF_PROG(handle_sched_wakeup, struct task_struct *p)
{
	record_wakeup(p);
	return 0;
}

SEC("tp_btf/sched_wakeup_new")
int BPF_PROG(handle_sched_wakeup_new, struct task_struct *p)
{
	record_wakeup(p);
	return 0;
}

SEC("tp_btf/sched_switch")
int BPF_PROG(handle_sched_switch, bool preempt, struct task_struct *prev,
	     struct task_struct *next, unsigned int prev_state)
{
	__u32 pid;
	__u64 *ts_p;
	__u64 now, delta_ns, delta_us;
	__u32 bucket;
	__u64 *cnt;
	__u32 max_idx = SLAT_MAX_NS;
	__u64 *max_p;

	if (!next)
		return 0;
	pid = (__u32)BPF_CORE_READ(next, pid);
	if (!pid)
		return 0;
	ts_p = bpf_map_lookup_elem(&wakeup_ts, &pid);
	if (!ts_p)
		return 0;

	now = bpf_ktime_get_ns();
	if (now <= *ts_p) {
		bpf_map_delete_elem(&wakeup_ts, &pid);
		return 0;
	}
	delta_ns = now - *ts_p;
	bpf_map_delete_elem(&wakeup_ts, &pid);

	/* 过滤异常超大值（如长时间挂起后被唤醒，> 60s） */
	if (delta_ns > 60000000000ULL)
		return 0;

	delta_us = delta_ns >> 10; /* 近似微秒（1024 ns） */
	bucket = log2_u64(delta_us);
	cnt = bpf_map_lookup_elem(&hist, &bucket);
	if (cnt)
		*cnt += 1;

	sum_inc(SLAT_SWITCHES, 1);
	sum_inc(SLAT_SUM_NS, delta_ns);
	max_p = bpf_map_lookup_elem(&summary, &max_idx);
	if (max_p && delta_ns > *max_p)
		*max_p = delta_ns;
	return 0;
}

char _license[] SEC("license") = "GPL";
