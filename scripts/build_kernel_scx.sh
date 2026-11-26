#!/usr/bin/env bash
# 用 openEuler 24.03 SP3 官方内核源码重编内核，仅打开 CONFIG_SCHED_CLASS_EXT。
#
# 用法：
#   sudo bash scripts/build_kernel_scx.sh
#   JOBS=4 KVER=6.6.0-145.3.39.170.oe2403sp3 sudo -E bash scripts/build_kernel_scx.sh
#
# 说明：官方内核（SP3/SP4）编译时关闭了 sched_ext，但源码里已经回合了该特性；
#       本脚本只改开关，不换内核版本。构建产物在 $WORKDIR/usr/src/linux-*。
set -euo pipefail

KVER=${KVER:-6.6.0-145.3.39.170.oe2403sp3}
WORKDIR=${WORKDIR:-/root/kbuild}
JOBS=${JOBS:-$(nproc)}
LOCALVERSION=${LOCALVERSION:--scx}

[[ $EUID -eq 0 ]] || { echo "需要 root"; exit 1; }

echo "==> 0. 检查内存，必要时增加 8G swap（kbuilder 峰值内存约 2-3G）"
mem_mb=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
if (( mem_mb < 4096 )) && ! swapon --show | grep -q '/swapfile'; then
  echo "内存 ${mem_mb}MB < 4096MB，创建 8G swap"
  fallocate -l 8G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=8192 status=none
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
fi
swapon --show || true

echo "==> 1. 安装编译依赖"
dnf install -y -q gcc make flex bison bc openssl-devel elfutils-libelf-devel \
  dwarves perl rsync cpio tar xz zstd python3-devel || true

echo "==> 2. 下载并解包内核源码 ${KVER}"
mkdir -p "$WORKDIR"
cd "$WORKDIR"
if [[ ! -f kernel-source-${KVER}.x86_64.rpm ]]; then
  dnf download "kernel-source-${KVER}" --destdir . 2>/dev/null || dnf download kernel-source --destdir .
fi
rpmfile=$(ls kernel-source-${KVER}.x86_64.rpm 2>/dev/null || ls kernel-source-*.rpm | tail -1)
rpm2cpio "$rpmfile" | cpio -idm --quiet

KSRC=$(echo "$WORKDIR"/usr/src/linux-${KVER}*)
[[ -d $KSRC ]] || { echo "找不到内核源码目录"; exit 1; }
cd "$KSRC"

echo "==> 3. 打开 sched_ext（仅改配置，不改内核版本）"
cp -n .config "$WORKDIR/config.official" 2>/dev/null || true
scripts/config --enable SCHED_CLASS_EXT
scripts/config --set-str LOCALVERSION "$LOCALVERSION"
# 模块不需要 BTF，关掉可显著减小构建体积与时间（vmlinux BTF 保留，scx 需要）
scripts/config --disable DEBUG_INFO_BTF_MODULES
make olddefconfig

grep -E '^CONFIG_SCHED_CLASS_EXT|^CONFIG_LOCALVERSION=|^CONFIG_DEBUG_INFO_BTF=' .config

echo "==> 4. 开始编译（-j${JOBS}，日志：$WORKDIR/build.log）"
make -j"${JOBS}" bzImage modules 2>&1 | tee "$WORKDIR/build.log"

echo "==> 5. 完成"
ls -lh arch/x86/boot/bzImage
echo "下一步： sudo bash scripts/install_kernel_scx.sh"
