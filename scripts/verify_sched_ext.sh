#!/usr/bin/env bash
# 校验 sched_ext 是否可用，并实际装载/卸载一次调度器做冒烟测试。
set -euo pipefail

echo "==> 内核: $(uname -r)"
cfg="/boot/config-$(uname -r)"
if [[ -f $cfg ]] && grep -q '^CONFIG_SCHED_CLASS_EXT=y' "$cfg"; then
  echo "[OK] CONFIG_SCHED_CLASS_EXT=y"
else
  echo "[FAIL] 当前内核未启用 CONFIG_SCHED_CLASS_EXT"
  exit 1
fi

if [[ -d /sys/sched_ext ]]; then
  echo "[OK] /sys/sched_ext 存在"
  cat /sys/sched_ext/state 2>/dev/null || true
elif [[ -d /sys/kernel/debug/sched/ext ]]; then
  echo "[OK] /sys/kernel/debug/sched/ext 存在"
else
  echo "[FAIL] 找不到 sched_ext sysfs"
  exit 1
fi

if [[ -x build/scx/scx_agent ]]; then
  echo "==> 冒烟测试：装载 scx_agent 3 秒"
  ./build/scx/scx_agent --slice-us 2000 >/tmp/scx_agent_smoke.log 2>&1 &
  pid=$!
  sleep 3
  state=$(cat /sys/sched_ext/state 2>/dev/null || cat /sys/kernel/debug/sched/ext/state 2>/dev/null || echo unknown)
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  echo "state during run: $state"
  [[ $state == enabled ]] && echo "[OK] sched_ext 闭环可用" || { echo "[FAIL] 未进入 enabled"; cat /tmp/scx_agent_smoke.log; exit 1; }
else
  echo "[WARN] 尚未构建 build/scx/scx_agent，先运行 scripts/build_scx.sh"
fi
