/* SPDX-License-Identifier: GPL-2.0 */
/*
 * sec_policy —— eBPF LSM 安全策略钩子。
 *
 * 在 bprm_check_security 上拦截 exec：当目标可执行文件的 inode 命中策略，
 * 且（可选）进程位于指定 cgroup 时，返回 -EPERM 拒绝执行，并累加计数。
 *
 * 策略由用户态守护进程 sec_policy.c 通过 Unix socket 下发。
 */

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>

struct sec_cfg {
	__u64 inode;
	__u32 dev;
	__u32 deny;
	__u64 cgroup_id;   /* 0 表示不限制 cgroup */
};

struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct sec_cfg);
} sec_cfg_map SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, __u64);
} sec_denials SEC(".maps");

SEC("lsm/bprm_check_security")
int BPF_PROG(sec_deny_exec, struct linux_binprm *bprm)
{
	__u32 key = 0;
	struct sec_cfg *cfg;
	struct file *file;
	struct inode *inode;
	__u64 ino;
	__u32 dev;

	cfg = bpf_map_lookup_elem(&sec_cfg_map, &key);
	if (!cfg || !cfg->deny)
		return 0;

	if (cfg->cgroup_id && bpf_get_current_cgroup_id() != cfg->cgroup_id)
		return 0;

	file = BPF_CORE_READ(bprm, file);
	if (!file)
		return 0;
	inode = BPF_CORE_READ(file, f_inode);
	if (!inode)
		return 0;

	ino = BPF_CORE_READ(inode, i_ino);
	dev = BPF_CORE_READ(inode, i_sb, s_dev);
	if (ino != cfg->inode || dev != cfg->dev)
		return 0;

	__u64 *cnt = bpf_map_lookup_elem(&sec_denials, &key);

	if (cnt)
		__sync_fetch_and_add(cnt, 1);

	return -1; /* EPERM */
}

char _license[] SEC("license") = "GPL";
