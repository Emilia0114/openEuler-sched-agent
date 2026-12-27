# 构建 eBPF 策略 hook 与调度延迟感知器（cgroup_skb / LSM / sched_lat）。
# 依赖：clang、bpftool、libbpf-devel、运行内核 BTF。

CLANG ?= clang
CC ?= gcc
BPFTOOL ?= bpftool
OUT ?= $(CURDIR)/../build/bpf

VMLINUX := $(OUT)/vmlinux.h
BPF_CFLAGS := -g -O2 -target bpf -D__TARGET_ARCH_x86 -I. -I$(OUT)
USER_CFLAGS := -g -O2 -Wall -I. -I$(OUT)

TARGETS := $(OUT)/net_policy $(OUT)/sec_policy $(OUT)/sched_lat

.PHONY: all clean
all: $(TARGETS)

$(OUT):
	mkdir -p $@

$(VMLINUX): | $(OUT)
	$(BPFTOOL) btf dump file /sys/kernel/btf/vmlinux format c > $@

$(OUT)/%.bpf.o: %.bpf.c $(VMLINUX) | $(OUT)
	$(CLANG) $(BPF_CFLAGS) -c $< -o $@

$(OUT)/net_policy.bpf.o: net_policy.h
$(OUT)/sched_lat.bpf.o: sched_lat.h

$(OUT)/%.bpf.skel.h: $(OUT)/%.bpf.o
	$(BPFTOOL) gen skeleton $< > $@

$(OUT)/net_policy: net_policy.c net_policy.h $(OUT)/net_policy.bpf.skel.h
	$(CC) $(USER_CFLAGS) -o $@ net_policy.c -lbpf -lelf -lz

$(OUT)/sec_policy: sec_policy.c sec_policy.h $(OUT)/sec_policy.bpf.skel.h
	$(CC) $(USER_CFLAGS) -o $@ sec_policy.c -lbpf -lelf -lz

$(OUT)/sched_lat: sched_lat.c sched_lat.h $(OUT)/sched_lat.bpf.skel.h
	$(CC) $(USER_CFLAGS) -o $@ sched_lat.c -lbpf -lelf -lz

clean:
	rm -rf $(OUT)
