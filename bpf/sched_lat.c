/* SPDX-License-Identifier: GPL-2.0 */
/*
 * sched_lat 用户态守护进程：
 *   - 挂载 tp_btf/sched_wakeup, sched_wakeup_new, sched_switch
 *   - 通过 Unix socket 向 Agent 提供唤醒延迟直方图与分位数估计
 *
 * 协议（每行一条，回复单行 JSON）：
 *   STATS
 *   RESET
 *   STOP
 *
 * 用法：
 *   sched_lat --socket /run/schedagent-lat.sock
 */

#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include "sched_lat.h"
#include "sched_lat.bpf.skel.h"

static volatile int stop_req;
static const char *sock_path = NULL;

static void on_signal(int sig)
{
	stop_req = 1;
}

static int write_all(int fd, const char *buf, size_t len)
{
	size_t off = 0;

	while (off < len) {
		ssize_t n = write(fd, buf + off, len - off);

		if (n < 0) {
			if (errno == EINTR)
				continue;
			return -1;
		}
		off += (size_t)n;
	}
	return 0;
}

static void reply(int fd, const char *fmt, ...)
{
	char buf[4096];
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);
	if (n > 0)
		write_all(fd, buf, (size_t)n);
}

static __u64 bucket_upper_us(int b)
{
	if (b >= 31)
		return (1ULL << 31);
	return (1ULL << (b + 1)) - 1;
}

static __u64 percentile_from_hist(const __u64 *buckets, __u64 total, double q)
{
	__u64 target, acc = 0;

	if (!total)
		return 0;
	target = (__u64)(total * q);
	if (target == 0)
		target = 1;
	for (int i = 0; i < SCHED_LAT_BUCKETS; i++) {
		acc += buckets[i];
		if (acc >= target)
			return bucket_upper_us(i);
	}
	return bucket_upper_us(SCHED_LAT_BUCKETS - 1);
}

static void do_stats(int fd, struct sched_lat_bpf *skel, int nr_cpus)
{
	int hist_fd = bpf_map__fd(skel->maps.hist);
	int sum_fd = bpf_map__fd(skel->maps.summary);
	__u64 *vals = calloc((size_t)nr_cpus, sizeof(__u64));
	__u64 buckets[SCHED_LAT_BUCKETS] = {0};
	__u64 wakeups = 0, switches = 0, sum_ns = 0, max_ns = 0;
	__u64 total_hist = 0;
	char bstr[1024];
	size_t used = 0;

	if (!vals) {
		reply(fd, "{\"ok\":false,\"error\":\"oom\"}\n");
		return;
	}

	for (__u32 i = 0; i < SCHED_LAT_BUCKETS; i++) {
		if (bpf_map_lookup_elem(hist_fd, &i, vals) == 0) {
			for (int c = 0; c < nr_cpus; c++)
				buckets[i] += vals[c];
			total_hist += buckets[i];
		}
	}

	for (__u32 i = 0; i < SLAT_SUMMARY_MAX; i++) {
		if (bpf_map_lookup_elem(sum_fd, &i, vals) == 0) {
			for (int c = 0; c < nr_cpus; c++) {
				if (i == SLAT_WAKEUPS)
					wakeups += vals[c];
				else if (i == SLAT_SWITCHES)
					switches += vals[c];
				else if (i == SLAT_SUM_NS)
					sum_ns += vals[c];
				else if (i == SLAT_MAX_NS && vals[c] > max_ns)
					max_ns = vals[c];
			}
		}
	}
	free(vals);

	double avg_us = switches ? ((double)sum_ns / (double)switches / 1000.0) : 0.0;
	double max_us = (double)max_ns / 1000.0;
	__u64 p50_us = percentile_from_hist(buckets, total_hist, 0.50);
	__u64 p90_us = percentile_from_hist(buckets, total_hist, 0.90);
	__u64 p99_us = percentile_from_hist(buckets, total_hist, 0.99);

	bstr[0] = '\0';
	for (int i = 0; i < SCHED_LAT_BUCKETS; i++) {
		int n = snprintf(bstr + used, sizeof(bstr) - used, "%s%llu",
				 used ? "," : "", (unsigned long long)buckets[i]);
		if (n < 0 || (size_t)n >= sizeof(bstr) - used)
			break;
		used += (size_t)n;
	}

	reply(fd,
	      "{\"ok\":true,\"wakeups\":%llu,\"switches\":%llu,\"samples\":%llu,"
	      "\"avg_us\":%.2f,\"p50_us\":%llu,\"p90_us\":%llu,\"p99_us\":%llu,"
	      "\"max_us\":%.2f,\"buckets\":[%s]}\n",
	      (unsigned long long)wakeups, (unsigned long long)switches,
	      (unsigned long long)total_hist, avg_us,
	      (unsigned long long)p50_us, (unsigned long long)p90_us,
	      (unsigned long long)p99_us, max_us, bstr);
}

static void do_reset(int fd, struct sched_lat_bpf *skel, int nr_cpus)
{
	int hist_fd = bpf_map__fd(skel->maps.hist);
	int sum_fd = bpf_map__fd(skel->maps.summary);
	__u64 *zeros = calloc((size_t)nr_cpus, sizeof(__u64));

	if (!zeros) {
		reply(fd, "{\"ok\":false,\"error\":\"oom\"}\n");
		return;
	}
	for (__u32 i = 0; i < SCHED_LAT_BUCKETS; i++)
		bpf_map_update_elem(hist_fd, &i, zeros, BPF_ANY);
	for (__u32 i = 0; i < SLAT_SUMMARY_MAX; i++)
		bpf_map_update_elem(sum_fd, &i, zeros, BPF_ANY);
	free(zeros);
	reply(fd, "{\"ok\":true}\n");
}

static int handle_line(char *line, int fd, struct sched_lat_bpf *skel, int nr_cpus)
{
	char cmd[16] = {0};

	if (sscanf(line, "%15s", cmd) != 1)
		return 0;
	if (strcmp(cmd, "STATS") == 0) {
		do_stats(fd, skel, nr_cpus);
		return 0;
	}
	if (strcmp(cmd, "RESET") == 0) {
		do_reset(fd, skel, nr_cpus);
		return 0;
	}
	if (strcmp(cmd, "STOP") == 0) {
		reply(fd, "{\"ok\":true}\n");
		stop_req = 1;
		return 1;
	}
	reply(fd, "{\"ok\":false,\"error\":\"unknown command\"}\n");
	return 0;
}

int main(int argc, char **argv)
{
	struct sched_lat_bpf *skel = NULL;
	int srv = -1, rc = 1, nr_cpus;
	struct sockaddr_un addr;
	struct sigaction sa;

	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc)
			sock_path = argv[++i];
	}
	if (!sock_path) {
		fprintf(stderr, "用法: %s --socket PATH\n", argv[0]);
		return 2;
	}

	nr_cpus = libbpf_num_possible_cpus();
	if (nr_cpus <= 0) {
		fprintf(stderr, "libbpf_num_possible_cpus failed\n");
		return 1;
	}

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	skel = sched_lat_bpf__open();
	if (!skel) {
		fprintf(stderr, "open bpf failed\n");
		return 1;
	}
	if (sched_lat_bpf__load(skel) || sched_lat_bpf__attach(skel)) {
		fprintf(stderr, "load/attach sched_lat failed\n");
		goto out;
	}

	srv = socket(AF_UNIX, SOCK_STREAM, 0);
	if (srv < 0) {
		perror("socket");
		goto out;
	}
	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	strncpy(addr.sun_path, sock_path, sizeof(addr.sun_path) - 1);
	unlink(sock_path);
	if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		perror("bind");
		goto out;
	}
	if (listen(srv, 16) < 0) {
		perror("listen");
		goto out;
	}
	printf("READY\n");
	fflush(stdout);

	while (!stop_req) {
		int cfd = accept(srv, NULL, NULL);
		char buf[256];
		ssize_t n;
		int done = 0;

		if (cfd < 0) {
			if (errno == EINTR)
				continue;
			break;
		}
		n = read(cfd, buf, sizeof(buf) - 1);
		if (n > 0) {
			buf[n] = '\0';
			done = handle_line(buf, cfd, skel, nr_cpus);
		}
		close(cfd);
		if (done)
			break;
	}
	rc = 0;

out:
	if (srv >= 0)
		close(srv);
	unlink(sock_path);
	if (skel)
		sched_lat_bpf__destroy(skel);
	return rc;
}
