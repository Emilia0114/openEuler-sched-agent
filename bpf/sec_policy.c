/* SPDX-License-Identifier: GPL-2.0 */
/*
 * sec_policy 用户态守护进程：挂载 eBPF LSM exec 拦截策略。
 *
 * 协议（Unix socket，每行一条，回复单行 JSON）：
 *   SET <target_path> <cgroup_path|-> <deny 0|1>
 *   STATS
 *   STOP
 *
 * 用法： sec_policy --socket /run/schedagent/sec.sock
 */

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/un.h>

#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include "sec_policy.h"
#include "sec_policy.bpf.skel.h"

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
	char buf[1024];
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);
	if (n > 0)
		write_all(fd, buf, (size_t)n);
}

static int set_policy(int fd, struct sec_policy_bpf *skel, const char *path,
		      const char *cgroup_path, int deny)
{
	struct stat st;
	struct sec_cfg cfg = { .deny = (__u32)deny };
	__u32 key = 0;

	if (stat(path, &st) < 0) {
		reply(fd, "{\"ok\":false,\"error\":\"stat target failed: %s\"}\n", strerror(errno));
		return 0;
	}
	cfg.inode = (__u64)st.st_ino;
	/* 内核 inode->i_sb->s_dev 为 MKDEV(major, minor) = (major << 20) | minor */
	cfg.dev = ((__u32)major(st.st_dev) << 20) | (__u32)minor(st.st_dev);

	if (cgroup_path && strcmp(cgroup_path, "-") != 0) {
		struct stat cst;

		if (stat(cgroup_path, &cst) < 0) {
			reply(fd, "{\"ok\":false,\"error\":\"stat cgroup failed\"}\n");
			return 0;
		}
		cfg.cgroup_id = (__u64)cst.st_ino;
	}

	if (bpf_map_update_elem(bpf_map__fd(skel->maps.sec_cfg_map), &key, &cfg, BPF_ANY) < 0) {
		reply(fd, "{\"ok\":false,\"error\":\"map update failed\"}\n");
		return 0;
	}
	reply(fd, "{\"ok\":true,\"inode\":%llu,\"dev\":%u,\"cgroup_id\":%llu,\"deny\":%u}\n",
	      (unsigned long long)cfg.inode, cfg.dev,
	      (unsigned long long)cfg.cgroup_id, cfg.deny);
	return 0;
}

static void stats(int fd, struct sec_policy_bpf *skel)
{
	__u32 key = 0;
	__u64 val = 0;

	bpf_map_lookup_elem(bpf_map__fd(skel->maps.sec_denials), &key, &val);
	reply(fd, "{\"ok\":true,\"denials\":%llu}\n", (unsigned long long)val);
}

static int handle_line(char *line, int fd, struct sec_policy_bpf *skel)
{
	char cmd[16] = {0}, path[256] = {0}, cgroup[256] = {0};
	int deny = 0;

	if (sscanf(line, "%15s", cmd) != 1)
		return 0;

	if (strcmp(cmd, "SET") == 0) {
		if (sscanf(line, "SET %255s %255s %d", path, cgroup, &deny) != 3) {
			reply(fd, "{\"ok\":false,\"error\":\"bad SET\"}\n");
			return 0;
		}
		return set_policy(fd, skel, path, cgroup, deny);
	}
	if (strcmp(cmd, "STATS") == 0) {
		stats(fd, skel);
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
	struct sec_policy_bpf *skel = NULL;
	int srv = -1, rc = 1;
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

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	skel = sec_policy_bpf__open();
	if (!skel) {
		fprintf(stderr, "open bpf failed\n");
		return 1;
	}
	if (sec_policy_bpf__load(skel) || sec_policy_bpf__attach(skel)) {
		fprintf(stderr, "load/attach LSM failed (需要 CONFIG_BPF_LSM 且 bpf LSM 已启用)\n");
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
		char buf[1024];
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
	if (skel)
		sec_policy_bpf__destroy(skel);
	return rc;
}
