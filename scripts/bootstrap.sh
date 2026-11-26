#!/usr/bin/env bash
# 安装工程依赖（在 openEuler 24.03 SP3 上验证）。
# 用法： sudo bash scripts/bootstrap.sh
set -euo pipefail

echo "==> 安装基础工具与 eBPF/scx 工具链"
dnf install -y \
  gcc make flex bison bc openssl-devel elfutils-libelf-devel dwarves \
  perl rsync cpio tar xz zstd python3 python3-pip python3-devel \
  libbpf-devel bpftool clang llvm pkgconf-pkg-config git

echo "==> 版本"
gcc --version | head -1
clang --version | head -1
bpftool version
python3 --version
git --version

echo "==> Python 包（可选，用于画图）"
python3 -m pip install --quiet matplotlib || echo "跳过 matplotlib（不影响主流程）"

echo "完成。下一步： bash scripts/build_kernel_scx.sh"
