#!/usr/bin/env bash
# 构建 eBPF 策略 hook（net_policy / sec_policy）。
set -euo pipefail
cd "$(dirname "$0")/.."
make -C bpf -j"$(nproc)"
ls -lh build/bpf/net_policy build/bpf/sec_policy
