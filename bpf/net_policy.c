/* SPDX-License-Identifier: GPL-2.0 */
/*
 * net_policy 用户态守护进程：
 *   - 把 net_policy.bpf.c 的 cgroup_skb 程序挂到目标 cgroup 的 ingress/egress
 *   - 通过 Unix socket 接收 Agent 的策略命令并返回统计
 *
 * 协议（每行一条，回复为单行 JSON）：
 *   SET <action> <port> <rate_bps>   action: 0 monitor / 1 drop / 2 throttle
 *   STATS
 *   STOP
 *
 * 用法：
 *   net_policy --cgroup /sys/fs/cgroup/cpu,cpuacct/demo --socket /run/schedagent/net.sock
 */

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <stdarg.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include "net_policy.h"
#include "net_policy.bpf.skel.h"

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

static int read_stat(int map_fd, __u32 key, __u64 *bytes, __u64 *pkts)
{
	struct stat_val val = {};

	if (bpf_map_lookup_elem(map_fd, &key, &val) < 0)
		return -1;
	*bytes = val.bytes;
	*pkts = val.pkts;
	return 0;
}

static void do_stats(int fd, struct net_policy_bpf *skel)
{
	int totals_fd = bpf_map__fd(skel->maps.totals);
	int ports_fd = bpf_map__fd(skel->maps.port_stats);
	__u64 ib = 0, ip = 0, eb = 0, ep = 0;
	__u32 key, next;
	int first = 1;
	char ports[2048];
	size_t used = 0;

	read_stat(totals_fd, 0, &ib, &ip);
	read_stat(totals_fd, 1, &eb, &ep);

	ports[0] = '\0';
	used = 0;
	while (bpf_map_get_next_key(ports_fd, first ? NULL : &key, &next) == 0) {
		struct stat_val val = {};
		int n;

		if (bpf_map_lookup_elem(ports_fd, &next, &val) < 0) {
			key = next;
			first = 0;
			continue;
		}
		n = snprintf(ports + used, sizeof(ports) - used,
			     "%s{\"port\":%u,\"bytes\":%llu,\"pkts\":%llu}",
			     used ? "," : "", next, (unsigned long long)val.bytes,
			     (unsigned long long)val.pkts);
		if (n < 0 || (size_t)n >= sizeof(ports) - used)
			break;
		used += (size_t)n;
		key = next;
		first = 0;
	}

	reply(fd, "{\"ok\":true,\"ingress\":{\"bytes\":%llu,\"pkts\":%llu},"
		  "\"egress\":{\"bytes\":%llu,\"pkts\":%llu},\"ports\":[%s]}\n",
	      (unsigned long long)ib, (unsigned long long)ip,
	      (unsigned long long)eb, (unsigned long long)ep, ports);
}

static int handle_line(char *line, int fd, struct net_policy_bpf *skel)
{
	char cmd[16] = {0};
	unsigned int action = 0, port = 0;
	unsigned long long rate = 0;

	if (sscanf(line, "%15s", cmd) != 1)
		return 0;

	if (strcmp(cmd, "SET") == 0) {
		__u32 key = 0;
		struct policy_cfg cfg = {};

		if (sscanf(line, "SET %u %u %llu", &action, &port, &rate) != 3) {
			reply(fd, "{\"ok\":false,\"error\":\"bad SET\"}\n");
			return 0;
		}
		cfg.action = action;
		cfg.port = port;
		cfg.rate_bps = rate;
		if (bpf_map_update_elem(bpf_map__fd(skel->maps.policy), &key, &cfg, BPF_ANY) < 0) {
			reply(fd, "{\"ok\":false,\"error\":\"map update failed\"}\n");
			return 0;
		}
		reply(fd, "{\"ok\":true,\"action\":%u,\"port\":%u,\"rate_bps\":%llu}\n",
		      action, port, rate);
		return 0;
	}
	if (strcmp(cmd, "STATS") == 0) {
		do_stats(fd, skel);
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
	const char *cgroup_path = NULL;
	struct net_policy_bpf *skel = NULL;
	int cgroup_fd = -1, srv = -1, rc = 1;
	struct bpf_link *ing_link = NULL, *egr_link = NULL;
	struct sockaddr_un addr;
	struct sigaction sa;

	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--cgroup") == 0 && i + 1 < argc)
			cgroup_path = argv[++i];
		else if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc)
			sock_path = argv[++i];
	}
	if (!cgroup_path || !sock_path) {
		fprintf(stderr, "用法: %s --cgroup PATH --socket PATH\n", argv[0]);
		return 2;
	}

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	skel = net_policy_bpf__open();
	if (!skel) {
		fprintf(stderr, "open bpf failed\n");
		return 1;
	}
	if (net_policy_bpf__load(skel)) {
		fprintf(stderr, "load bpf failed\n");
		goto out;
	}

	cgroup_fd = open(cgroup_path, O_RDONLY | O_DIRECTORY);
	if (cgroup_fd < 0) {
		fprintf(stderr, "open cgroup %s: %s\n", cgroup_path, strerror(errno));
		goto out;
	}

	ing_link = bpf_program__attach_cgroup(skel->progs.net_policy_ingress, cgroup_fd);
	egr_link = bpf_program__attach_cgroup(skel->progs.net_policy_egress, cgroup_fd);
	if (!ing_link || !egr_link) {
		fprintf(stderr, "attach cgroup_skb failed: %s\n", strerror(errno));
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
		char buf[512];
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
			done = handle_line(buf, cfd, skel);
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
	if (ing_link)
		bpf_link__destroy(ing_link);
	if (egr_link)
		bpf_link__destroy(egr_link);
	if (cgroup_fd >= 0)
		close(cgroup_fd);
	if (skel)
		net_policy_bpf__destroy(skel);
	return rc;
}
