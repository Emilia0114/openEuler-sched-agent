#!/usr/bin/env bash
# 可复现实验：对 latency / mixed / throughput 三种 workload 各跑 N 轮闭环，
# 结果写入 results/logs/*.jsonl，并汇总为 CSV/Markdown 与 SVG 图表。
#
# 用法： sudo bash scripts/run_experiment.sh
set -euo pipefail

REPS=${REPS:-3}
DURATION=${DURATION:-15}
BENCHES=${BENCHES:-"latency mixed throughput"}
CG=$(bash scripts/setup_cgroup.sh schedagent_demo | awk -F': ' '/cgroup:/{print $2}')

mkdir -p results/logs
for bench in $BENCHES; do
  for i in $(seq 1 "$REPS"); do
    echo "==> ${bench} 第 ${i}/${REPS} 轮"
    bash -c "echo \$\$ > '$CG/cgroup.procs'; exec python3 -m schedagent run \
      --config configs/agent.toml --cgroup '$CG' --bench ${bench} \
      --iterations 1 --duration ${DURATION}" | tee -a "results/logs/run-${bench}.out"
  done
done

python3 scripts/summarize.py --logs results/logs --out results
