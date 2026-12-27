/* SPDX-License-Identifier: GPL-2.0 */
/*
 * scx_agent 用户态装载器。
 *
 * 用法：
 *   scx_agent --slice-us 800 --boost --auto-boost
 *
 * 该文件基于内核 tools/sched_ext/scx_simple.c（GPL-2.0）改写。
 */

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <libgen.h>
#include <getopt.h>
#include <bpf/bpf.h>
#include <scx/common.h>
#include "scx_agent.bpf.skel.h"

const char help_fmt[] =
"scx_agent: Agent 可控的 sched_ext 调度器\n"
"\n"
"Usage: %s [--slice-us N] [--boost] [--auto-boost] [-v] [-h]\n"
"\n"
"  --slice-us N       默认时间片（微秒，默认 3000）\n"
"  --boost            开启高优先级队列：nice < 0（被 Agent 提升）的任务优先并抢占\n"
"  --auto-boost       基于内核态交互特征自动提升短突发/主动睡眠任务，并带防饥饿降级\n"
"  -v                 输出 libbpf 调试信息\n"
"  -h                 显示帮助\n";

static bool verbose;
static volatile int exit_req;

static int libbpf_print_fn(enum libbpf_print_level level, const char *format, va_list args)
{
	if (level == LIBBPF_DEBUG && !verbose)
		return 0;
	return vfprintf(stderr, format, args);
}

static void sigint_handler(int sig)
{
	exit_req = 1;
}

static void read_stats(struct scx_agent *skel, __u64 *stats)
{
	int nr_cpus = libbpf_num_possible_cpus();
	__u64 *cnts;
	__u32 idx;
	int cpu;

	cnts = calloc(nr_cpus, sizeof(__u64));
	if (!cnts)
		return;

	memset(stats, 0, sizeof(stats[0]) * 4);
	for (idx = 0; idx < 4; idx++) {
		int ret = bpf_map_lookup_elem(bpf_map__fd(skel->maps.stats), &idx, cnts);
		if (ret < 0)
			continue;
		for (cpu = 0; cpu < nr_cpus; cpu++)
			stats[idx] += cnts[cpu];
	}
	free(cnts);
}

int main(int argc, char **argv)
{
	struct scx_agent *skel;
	struct bpf_link *link;
	__u64 ecode;
	int opt;
	unsigned long slice_us = 3000;
	bool boost = false;
	bool auto_boost = false;

	static struct option long_opts[] = {
		{"slice-us", required_argument, NULL, 's'},
		{"boost", no_argument, NULL, 'b'},
		{"auto-boost", no_argument, NULL, 'a'},
		{"verbose", no_argument, NULL, 'v'},
		{"help", no_argument, NULL, 'h'},
		{NULL, 0, NULL, 0},
	};

	libbpf_set_print(libbpf_print_fn);
	signal(SIGINT, sigint_handler);
	signal(SIGTERM, sigint_handler);

restart:
	optind = 1;
	slice_us = 3000;
	boost = false;
	auto_boost = false;
	skel = SCX_OPS_OPEN(agent_ops, scx_agent);

	while ((opt = getopt_long(argc, argv, "s:bavh", long_opts, NULL)) != -1) {
		switch (opt) {
		case 's':
			slice_us = strtoul(optarg, NULL, 0);
			break;
		case 'b':
			boost = true;
			break;
		case 'a':
			auto_boost = true;
			break;
		case 'v':
			verbose = true;
			break;
		default:
			fprintf(stderr, help_fmt, basename(argv[0]));
			return opt != 'h';
		}
	}

	if (slice_us < 100 || slice_us > 1000000) {
		fprintf(stderr, "slice-us 必须在 100..1000000 之间\n");
		return 1;
	}

	skel->rodata->slice_ns = (__u64)slice_us * 1000ULL;
	skel->rodata->boost = boost;
	skel->rodata->auto_boost = auto_boost;

	SCX_OPS_LOAD(skel, agent_ops, scx_agent, uei);
	link = SCX_OPS_ATTACH(skel, agent_ops, scx_agent);

	while (!exit_req && !UEI_EXITED(skel, uei)) {
		__u64 stats[4];

		read_stats(skel, stats);
		printf("local=%llu shared=%llu boosted=%llu demoted=%llu slice_us=%lu boost=%d auto_boost=%d\n",
		       stats[0], stats[1], stats[2], stats[3],
		       slice_us, boost ? 1 : 0, auto_boost ? 1 : 0);
		fflush(stdout);
		sleep(1);
	}

	bpf_link__destroy(link);
	ecode = UEI_REPORT(skel, uei);
	scx_agent__destroy(skel);

	if (UEI_ECODE_RESTART(ecode))
		goto restart;
	return 0;
}
