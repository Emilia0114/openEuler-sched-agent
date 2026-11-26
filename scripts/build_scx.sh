#!/usr/bin/env bash
# 构建 scx 调度器：本项目 scx_agent + 内核自带示例调度器（作为专家策略备选）。
#
# 依赖：内核源码树（含 tools/sched_ext）、clang、libbpf、bpftool、运行内核 BTF。
# 用法： bash scripts/build_scx.sh
set -euo pipefail

KVER=${KVER:-$(uname -r)}
KSRC=${KSRC:-$(ls -d /root/kbuild/usr/src/linux-6.6.0-* 2>/dev/null | tail -1)}
OUT=${OUT:-build/scx}
JOBS=${JOBS:-$(nproc)}

if [[ -z ${KSRC:-} || ! -d $KSRC/tools/sched_ext ]]; then
  echo "找不到内核源码树，请设置 KSRC=/path/to/linux-source"
  echo "可先运行 scripts/build_kernel_scx.sh（它会解包到 /root/kbuild）"
  exit 1
fi

TOOLS="$KSRC/tools/sched_ext"
mkdir -p "$OUT"

echo "==> 1. 把 scx_agent 源码放入内核 tools/sched_ext 构建目录"
cp scx/scx_agent.bpf.c scx/scx_agent.c "$TOOLS/"

if ! grep -q 'scx_agent' "$TOOLS/Makefile"; then
  cp "$TOOLS/Makefile" "$TOOLS/Makefile.bak"
  sed -i 's/^c-sched-targets = /c-sched-targets = scx_agent /' "$TOOLS/Makefile"
fi

echo "==> 2. 构建（首次会顺带构建 libbpf/bpftool，耗时几分钟）"
make -C "$TOOLS" -j"$JOBS" \
  scx_agent scx_simple scx_qmap scx_central scx_flatcg 2>&1 | tee /tmp/build_scx.log

echo "==> 3. 复制产物到 $OUT"
cp "$TOOLS"/build/bin/* "$OUT"/
ls -lh "$OUT"
echo "完成： build/scx/scx_agent 等已就绪"
