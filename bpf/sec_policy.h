/* SPDX-License-Identifier: GPL-2.0 */
#ifndef __SEC_POLICY_H
#define __SEC_POLICY_H

#include <linux/types.h>

struct sec_cfg {
	__u64 inode;
	__u32 dev;
	__u32 deny;
	__u64 cgroup_id;   /* 0 表示不限制 cgroup */
};

#endif /* __SEC_POLICY_H */
