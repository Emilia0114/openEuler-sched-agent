#!/usr/bin/env bash
# 安装 build_kernel_scx.sh 产出的内核（保留旧内核入口，可随时回滚）。
#
# 用法：
#   sudo bash scripts/install_kernel_scx.sh                 # 安装并生成 grub 条目
#   sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh    # 安装后用 kexec 试启动
#   sudo REBOOT=1 bash scripts/install_kernel_scx.sh        # 安装后重启
set -euo pipefail

KVER=${KVER:-6.6.0-145.3.39.170.oe2403sp3}
LOCALVERSION=${LOCALVERSION:--scx}
WORKDIR=${WORKDIR:-/root/kbuild}

[[ $EUID -eq 0 ]] || { echo "需要 root"; exit 1; }

KSRC=$(echo "$WORKDIR"/usr/src/linux-${KVER}*)
[[ -d $KSRC ]] || { echo "找不到 $KSRC，请先运行 build_kernel_scx.sh"; exit 1; }

cd "$KSRC"
# 以内核自己报告的 release 为准（openEuler 源码树的 EXTRAVERSION 与发行版 RPM 不同，
# 实际编译出来通常是 6.6.0-scx，而不是 6.6.0-145...oe2403sp3-scx）
FULLVER=$(make -s kernelrelease)
[[ -n $FULLVER ]] || { echo "无法获取 kernelrelease"; exit 1; }
echo "==> 内核 release: $FULLVER"

echo "==> 1. 安装模块到 /lib/modules/${FULLVER}"
make modules_install

echo "==> 2. 拷贝内核与配置到 /boot"
install -m 0755 arch/x86/boot/bzImage "/boot/vmlinuz-${FULLVER}"
install -m 0644 System.map "/boot/System.map-${FULLVER}"
install -m 0644 .config "/boot/config-${FULLVER}"

echo "==> 3. 生成 initramfs"
dracut -f "/boot/initramfs-${FULLVER}.img" "$FULLVER"

echo "==> 4. 更新 grub（保留原有内核条目）"
grub2-mkconfig -o /boot/grub2/grub.cfg

echo "==> 5. 可用内核条目"
grep -E "^menuentry|^\s+menuentry" /boot/grub2/grub.cfg | sed 's/^[[:space:]]*//' | head -20

if [[ ${TEST_KEXEC:-0} == 1 ]]; then
  echo "==> 6. kexec 试启动 ${FULLVER}（失败会自动回到 grub 默认旧内核）"
  kexec -l "/boot/vmlinuz-${FULLVER}" \
    --initrd="/boot/initramfs-${FULLVER}.img" \
    --command-line="$(cat /proc/cmdline) panic=10"
  kexec -e
fi

if [[ ${REBOOT:-0} == 1 ]]; then
  echo "==> 6. 重启进入新内核"
  reboot
fi

echo "完成。验证： uname -r; grep CONFIG_SCHED_CLASS_EXT /boot/config-\$(uname -r); ls /sys/kernel/sched_ext"
