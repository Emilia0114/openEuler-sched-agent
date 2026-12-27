#!/usr/bin/env bash
# 构建 eBPF 策略 hook 与调度延迟感知器（net_policy / sec_policy / sched_lat）。
set -euo pipefail
cd "$(dirname "$0")/.."
make -C bpf -j"$(nproc)"
ls -lh build/bpf/net_policy build/bpf/sec_policy build/bpf/sched_lat
