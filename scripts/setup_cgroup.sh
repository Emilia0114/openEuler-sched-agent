#!/usr/bin/env bash
# 为演示/实验创建专用 cgroup，并输出其路径。
# 目标 workload 会被放进这个 cgroup，Agent 只对其中任务做资源管控。
set -euo pipefail

NAME=${1:-schedagent_demo}

# cgroup v1：cpu,cpuacct 控制器目录；v2：统一层级
if [[ -d /sys/fs/cgroup/cpu,cpuacct ]]; then
  base=/sys/fs/cgroup/cpu,cpuacct
elif [[ -d /sys/fs/cgroup/cpu ]]; then
  base=/sys/fs/cgroup/cpu
else
  base=/sys/fs/cgroup
fi

cg="$base/$NAME"
mkdir -p "$cg"
echo "cgroup: $cg"
# 打印当前权重，便于确认 Agent 的调整是否生效
cat "$cg/cpu.shares" 2>/dev/null || cat "$cg/cpu.weight" 2>/dev/null || true
