#!/usr/bin/env bash
# 一键运行全部拓展能力验证：eBPF 网络策略、eBPF LSM 安全策略、cgroup 内存/IO 控制，
# 以及 Agent 自主决策的网络自适应演示。
#
# 用法： sudo bash scripts/run_extension_demo.sh
set -euo pipefail

cd "$(dirname "$0")/.."

echo "==> 0. 构建 eBPF hook（若尚未构建）"
if [[ ! -x build/bpf/net_policy || ! -x build/bpf/sec_policy ]]; then
  bash scripts/build_bpf.sh
fi

echo "==> 1. 确保 cgroup v2 已挂载（cgroup_skb 需要）"
mkdir -p /mnt/cgroup2
mountpoint -q /mnt/cgroup2 || mount -t cgroup2 none /mnt/cgroup2

run_one() {
  local name="$1" script="$2"
  echo
  echo "==> ${name}"
  if python3 "$script"; then
    echo "[PASS] ${name}"
  else
    echo "[FAIL] ${name}"
  fi
}

run_one "网络策略 hook"   scripts/test_net_hook.py
run_one "安全策略 hook"   scripts/test_sec_hook.py
run_one "内存资源控制"     scripts/test_mem_control.py
run_one "IO 资源控制"      scripts/test_io_control.py
run_one "自适应网络决策"   scripts/ext_adaptive_demo.py
