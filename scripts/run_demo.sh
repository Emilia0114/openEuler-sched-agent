#!/usr/bin/env bash
# 一键演示：环境自检 -> 构建检查 -> 创建 cgroup -> 运行自适应闭环。
#
# 用法：
#   sudo bash scripts/run_demo.sh [latency|mixed|throughput]
set -euo pipefail

BENCH=${1:-latency}
DURATION=${DURATION:-20}
CG=$(bash scripts/setup_cgroup.sh schedagent_demo | awk -F': ' '/cgroup:/{print $2}')
echo "目标 cgroup: $CG"

python3 -m schedagent env-check || true
python3 -m schedagent scx list || true

if [[ ! -x build/scx/scx_agent ]]; then
  echo "警告：未找到 build/scx/scx_agent，将走降级策略（cgroup/nice）。"
  echo "      构建方法： bash scripts/build_scx.sh"
fi

# 把 shell 放进目标 cgroup，后续进程（含基准 workload）都会继承
echo "==> 运行闭环：bench=${BENCH} duration=${DURATION}s"
bash -c "echo \$\$ > '$CG/cgroup.procs'; exec python3 -m schedagent run \
  --config configs/agent.toml --cgroup '$CG' --bench ${BENCH} --iterations 1 --duration ${DURATION}"
