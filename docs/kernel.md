# openEuler 内核与 sched_ext

## 1. 问题：官方内核没有开启 sched_ext

sched_ext（`CONFIG_SCHED_CLASS_EXT`）在 Linux 6.12 合入主线；openEuler 24.03
基于 6.6，但在官方内核源码中**已经回合了该特性**（`kernel/sched/ext.c`、
`include/linux/sched/ext.h`、`tools/sched_ext/`）。官方发行版编译时把开关关掉了：

| 版本 | 内核 RPM | `CONFIG_SCHED_CLASS_EXT` |
| --- | --- | --- |
| 24.03 LTS SP3 | 6.6.0-132 / 6.6.0-145 | 未设置 |
| 24.03 LTS SP4 | 6.6.0-159 | 未设置 |
| 25.09 | 6.6 | 未设置 |
| 26.09 | 6.18 | 未设置 |

因此**不换发行版**也能在 SP3 上启用 sched_ext：用 SP3 官方源码（`6.6.0-145`）
重编内核，只把 `CONFIG_SCHED_CLASS_EXT` 打开即可，内核版本与 OS 版本都不变。

## 2. 重编步骤

```bash
# 1) 依赖 + swap（构建峰值内存约 2-3G）
sudo bash scripts/bootstrap.sh
# 2) 下载 kernel-source 6.6.0-145，开启 sched_ext，编译
sudo bash scripts/build_kernel_scx.sh
# 3) 安装内核（保留旧内核），可选 kexec 试启动
sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh
# 4) 重启进入新内核
sudo reboot
# 5) 验证
uname -r
grep CONFIG_SCHED_CLASS_EXT /boot/config-$(uname -r)   # y
ls /sys/kernel/sched_ext
```

脚本关键改动只有三行配置：

```
CONFIG_SCHED_CLASS_EXT=y
CONFIG_LOCALVERSION="-scx"
# CONFIG_DEBUG_INFO_BTF_MODULES is not set   （模块不需要 BTF，省时间/磁盘）
```

其余沿用官方 `.config`，保证行为与发行版内核一致；`CONFIG_DEBUG_INFO_BTF=y`
必须保留，因为 scx 调度器及 `sched_lat` / `sec_policy` 等 eBPF 程序需要 `/sys/kernel/btf/vmlinux`。

## 3. 低内存机器的优化

在 2 vCPU / 1.6 GB 的云主机上完整编译 2455 个模块非常慢。可用内核自带的
`localmodconfig` 只保留本机实际加载的模块（本机从 2455 个减到 96 个）：

```bash
cd /root/kbuild/usr/src/linux-6.6.0-145.*.x86_64
make localmodconfig
grep -E '^CONFIG_(SCHED_CLASS_EXT|BPF_JIT|DEBUG_INFO_BTF|VIRTIO_BLK|EXT4_FS)=' .config
make -j2 bzImage modules
```

> 注意：`localmodconfig` 会关闭未加载的驱动；在物理机/不同虚拟化平台上请谨慎，
> 或保留官方配置。

## 4. 风险控制

- **kexec 先试启动**：`kexec -l ... --command-line="$(cat /proc/cmdline) panic=10"`，
  失败会自动重启回到 grub 默认的旧内核；
- 安装脚本不修改 grub 默认项，只在 `grub.cfg` 中新增条目，可随时回滚；
- 旧内核与模块保持完整，`/boot` 中同时存在两套 initramfs。

## 5. 当前验证机

- openEuler 24.03 LTS SP3（x86_64，KVM，2 vCPU，1.6 GiB RAM）
- 自编译内核：`6.6.0-scx`（源码基线 `6.6.0-145.3.39.170.oe2403sp3`；
  openEuler 内核源码树的 EXTRAVERSION 与 RPM 不同，编译后 `uname -r` 显示 `6.6.0-scx`，
  `scripts/install_kernel_scx.sh` 会自动按 `make kernelrelease` 的取值安装）
- `CONFIG_SCHED_CLASS_EXT=y`，sysfs 路径为 `/sys/kernel/sched_ext`（`scripts/verify_sched_ext.sh`
  与 `ScxController` 同时兼容 `/sys/kernel/sched_ext`、`/sys/sched_ext` 与 `/sys/kernel/debug/sched/ext`）
- `CONFIG_BPF_LSM=y`，`/sys/kernel/security/lsm` 为 `lockdown,capability,yama,apparmor,bpf`
- cgroup v1（混合层级，另有按需挂载的 `/mnt/cgroup2` 供 `cgroup_skb` 使用），SELinux disabled，BTF 可用
- 无 cpufreq（虚拟机），因此本项目的 CPU 管控聚焦调度策略与 cgroup/权重
