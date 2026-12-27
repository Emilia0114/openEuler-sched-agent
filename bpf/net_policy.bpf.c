/* SPDX-License-Identifier: GPL-2.0 */
/*
 * net_policy —— 挂在目标 cgroup 上的 eBPF 网络策略钩子（cgroup_skb）。
 *
 * 能力：
 *   - 统计该 cgroup 的入/出向字节与包量，并按端口聚合；
 *   - 对指定端口执行 drop（策略动作 1）；
 *   - 对指定端口执行令牌桶限速（策略动作 2，rate_bps）；
 *   - 动作 0 为纯监控。
 *
 * 由 Agent 通过 Unix socket 下发策略，见 net_policy.c。
 */

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_endian.h>

enum {
	ACTION_MONITOR = 0,
	ACTION_DROP = 1,
	ACTION_THROTTLE = 2,
};

struct policy_cfg {
	__u32 action;
	__u32 port;    /* 0 表示匹配所有端口 */
	__u64 rate_bps;
};

struct stat_val {
	__u64 bytes;
	__u64 pkts;
};

struct rate_bucket {
	struct bpf_spin_lock lock;
	__u64 last_ns;
	__u64 tokens;
};

#ifndef ETH_P_IP
#define ETH_P_IP 0x0800
#endif
#ifndef ETH_P_8021Q
#define ETH_P_8021Q 0x8100
#endif
#ifndef IPPROTO_TCP
#define IPPROTO_TCP 6
#endif
#ifndef IPPROTO_UDP
#define IPPROTO_UDP 17
#endif


struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct policy_cfg);
} policy SEC(".maps");

/* 0=ingress, 1=egress */
struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, 2);
	__type(key, __u32);
	__type(value, struct stat_val);
} totals SEC(".maps");

/* 按远端端口聚合 */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 128);
	__type(key, __u32);
	__type(value, struct stat_val);
} port_stats SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct rate_bucket);
} bucket SEC(".maps");

static __always_inline void account(void *map, __u32 key, __u64 len)
{
	struct stat_val *st = bpf_map_lookup_elem(map, &key);

	if (!st)
		return;
	__sync_fetch_and_add(&st->bytes, len);
	__sync_fetch_and_add(&st->pkts, 1);
}

static __always_inline void account_port(__u32 port, __u64 len)
{
	struct stat_val *st = bpf_map_lookup_elem(&port_stats, &port);

	if (st) {
		__sync_fetch_and_add(&st->bytes, len);
		__sync_fetch_and_add(&st->pkts, 1);
		return;
	}
	struct stat_val init = { .bytes = len, .pkts = 1 };
	bpf_map_update_elem(&port_stats, &port, &init, BPF_NOEXIST);
}

static __always_inline int throttle(__u64 len, __u64 rate_bps)
{
	__u32 key = 0;
	struct rate_bucket *b = bpf_map_lookup_elem(&bucket, &key);
	__u64 now = bpf_ktime_get_ns();
	__u64 cap;

	if (!b)
		return 1;
	cap = rate_bps / 8;  /* 1 秒的字节数 */
	if (!cap)
		return 0;

	bpf_spin_lock(&b->lock);
	if (b->last_ns) {
		__u64 dt = now - b->last_ns;
		__u64 add = rate_bps * dt / 8000000000ULL; /* 字节/秒 -> 本周期新增字节 */
		b->tokens += add;
		if (b->tokens > cap)
			b->tokens = cap;
	} else {
		b->tokens = cap;
	}
	b->last_ns = now;

	if (b->tokens < len) {
		bpf_spin_unlock(&b->lock);
		return 0;
	}
	b->tokens -= len;
	bpf_spin_unlock(&b->lock);
	return 1;
}

static __always_inline int handle(struct __sk_buff *skb, int ingress)
{
	void *data = (void *)(long)skb->data;
	void *end = (void *)(long)skb->data_end;
	struct iphdr *ip;
	__u32 sport = 0, dport = 0;
	__u32 key = 0;
	struct policy_cfg *cfg;
	int matched;

	if ((void *)(data + 1) > end)
		return 1;

	if ((*(__u8 *)data >> 4) == 4) {
		/* loopback 等场景没有以太网头，data 直接指向 IP 头 */
		ip = data;
	} else {
		struct ethhdr *eth = data;
		__u32 off = sizeof(struct ethhdr);
		__u16 proto;

		if ((void *)(eth + 1) > end)
			return 1;
		proto = bpf_ntohs(eth->h_proto);
		if (proto == ETH_P_8021Q) {
			__u16 *vlan_proto;

			if ((void *)eth + off + 4 > end)
				return 1;
			/* 802.1Q 前 2 字节为 TCI(PCP/DEI/VID)，后 2 字节为内层 EtherType */
			vlan_proto = (void *)eth + off + 2;
			proto = bpf_ntohs(*vlan_proto);
			off += 4;
		}
		if (proto != ETH_P_IP)
			return 1;
		ip = (void *)eth + off;
	}

	if ((void *)(ip + 1) > end)
		return 1;
	if (ip->protocol == IPPROTO_TCP) {
		struct tcphdr *t = (void *)ip + (ip->ihl * 4);

		if ((void *)(t + 1) > end)
			return 1;
		sport = bpf_ntohs(t->source);
		dport = bpf_ntohs(t->dest);
	} else if (ip->protocol == IPPROTO_UDP) {
		struct udphdr *u = (void *)ip + (ip->ihl * 4);

		if ((void *)(u + 1) > end)
			return 1;
		sport = bpf_ntohs(u->source);
		dport = bpf_ntohs(u->dest);
	}

	account(&totals, ingress ? 0 : 1, skb->len);
	/* 入向看目的端口、出向看源端口，得到「服务端口」维度的统计 */
	account_port(ingress ? dport : sport, skb->len);

	cfg = bpf_map_lookup_elem(&policy, &key);
	if (!cfg)
		return 1;

	matched = (cfg->port == 0) || (cfg->port == dport) || (cfg->port == sport);
	if (!matched)
		return 1;

	if (cfg->action == ACTION_DROP)
		return 0;
	if (cfg->action == ACTION_THROTTLE)
		return throttle(skb->len, cfg->rate_bps);

	return 1;
}

SEC("cgroup_skb/ingress")
int net_policy_ingress(struct __sk_buff *skb)
{
	return handle(skb, 1);
}

SEC("cgroup_skb/egress")
int net_policy_egress(struct __sk_buff *skb)
{
	return handle(skb, 0);
}

char _license[] SEC("license") = "GPL";
