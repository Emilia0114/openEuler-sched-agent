/* SPDX-License-Identifier: GPL-2.0 */
#ifndef __NET_POLICY_H
#define __NET_POLICY_H

#ifdef __VMLINUX_H__
/* vmlinux.h 已定义 __u32/__u64 与 struct bpf_spin_lock */
#else
#include <linux/types.h>
#endif

enum net_policy_action {
	NET_POLICY_MONITOR = 0,
	NET_POLICY_DROP = 1,
	NET_POLICY_THROTTLE = 2,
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

#ifdef __VMLINUX_H__
struct bucket {
	struct bpf_spin_lock lock;
	__u64 last_ns;
	__u64 tokens;
};
#endif

#endif /* __NET_POLICY_H */
