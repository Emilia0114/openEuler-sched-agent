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

SCX_SYSFS=""
for path in /sys/kernel/sched_ext /sys/sched_ext /sys/kernel/debug/sched/ext; do
  if [[ -d $path ]]; then
    SCX_SYSFS="$path"
    break
  fi
done

if [[ -n $SCX_SYSFS ]]; then
  echo "[OK] ${SCX_SYSFS} 存在"
  echo "state: $(cat "${SCX_SYSFS}/state" 2>/dev/null || echo unknown)"
else
  echo "[FAIL] 找不到 sched_ext sysfs（已检查 /sys/kernel/sched_ext、/sys/sched_ext、/sys/kernel/debug/sched/ext）"
  exit 1
fi

if [[ -x build/scx/scx_agent ]]; then
  echo "==> 冒烟测试：装载 scx_agent (--slice-us 2000 --auto-boost) 3 秒"
  ./build/scx/scx_agent --slice-us 2000 --auto-boost >/tmp/scx_agent_smoke.log 2>&1 &
  pid=$!
  sleep 3
  state=$(cat "${SCX_SYSFS}/state" 2>/dev/null || echo unknown)
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  echo "state during run: $state"
  tail -n 3 /tmp/scx_agent_smoke.log || true
  [[ $state == enabled ]] && echo "[OK] sched_ext 闭环可用" || { echo "[FAIL] 未进入 enabled"; cat /tmp/scx_agent_smoke.log; exit 1; }
  echo "state after exit: $(cat "${SCX_SYSFS}/state" 2>/dev/null || echo unknown)"
else
  echo "[WARN] 尚未构建 build/scx/scx_agent，先运行 scripts/build_scx.sh"
fi
