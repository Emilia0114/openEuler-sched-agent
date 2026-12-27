# 复现指南

以下命令均在 openEuler 24.03 LTS SP3（root）上执行。

## 0. 获取代码

```bash
git clone https://github.com/Emilia0114/openEuler-sched-agent.git
cd openEuler-sched-agent
```

## 1. 安装依赖

```bash
sudo bash scripts/bootstrap.sh
```

环境要求：`Python >= 3.11`（仅标准库，零第三方运行时依赖）、`clang`、`llvm`、`libbpf-devel`、`bpftool`、`gcc`、`make`。

## 2. 构建 sched_ext 内核

```bash
sudo bash scripts/build_kernel_scx.sh
sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh
sudo reboot
```

重启后确认：

```bash
uname -r                                                  # 6.6.0-scx
grep CONFIG_SCHED_CLASS_EXT /boot/config-$(uname -r)      # CONFIG_SCHED_CLASS_EXT=y
cat /sys/kernel/sched_ext/state                           # 无调度器时为 disabled
```

## 3. 构建 scx 调度器与 eBPF 模块

```bash
bash scripts/build_scx.sh
sudo bash scripts/build_bpf.sh
sudo bash scripts/verify_sched_ext.sh
ls build/scx build/bpf
```

## 4. 单元测试

```bash
python3 -m unittest discover -s tests -v
```

## 5. 运行演示

```bash
# 单次自适应闭环（可选 latency / mixed / throughput）
sudo bash scripts/run_demo.sh latency
sudo bash scripts/run_demo.sh mixed

# 在线学习决策脑（BanditPlanner）+ eBPF 唤醒延迟感知器
sudo python3 -m schedagent ebpf start
sudo python3 -m schedagent run --config configs/agent.toml --planner bandit --ebpf --iterations 5 --duration 8
sudo python3 -m schedagent ebpf stop

# 干跑演练（只感知与决策，不修改系统状态）
python3 -m schedagent run --config configs/agent.toml --bench latency --duration 4 --dry-run

# 全部 5 项 eBPF/cgroup 拓展能力验证
sudo bash scripts/run_extension_demo.sh
```

## 6. 跑完整对比实验与消融矩阵

```bash
# 闭环实验（latency / mixed / throughput，默认各 3 轮 × 15s）
sudo REPS=3 DURATION=15 bash scripts/run_experiment.sh

# 消融与调度器矩阵（对比 CFS、CFS+nice、scx_simple、scx_qmap、scx_agent_auto、scx_agent_boost）
sudo python3 scripts/scheduler_matrix.py --bench latency --reps 3 --duration 12 --hogs 4
sudo python3 scripts/scheduler_matrix.py --bench mixed --reps 3 --duration 12 --hogs 4
sudo python3 scripts/scheduler_matrix.py --bench throughput --reps 3 --duration 12 --workers 2
```

产物：

- `results/logs/loop-*.jsonl`：每轮闭环的原始记录（分类、profile、前后指标）
- `results/summary.csv` / `results/summary.md`：汇总表
- `results/latency_p99.svg` / `results/mixed_p99.svg` / `results/throughput.svg`（零依赖自动生成）
- `results/matrix-*.csv` / `results/matrix-*.md` / `results/matrix_*.svg`：消融对比表与图表

## 7. 无 sched_ext 内核时的降级验证

如果暂时没有重编内核，Agent 仍可运行：`Router` / `BanditPlanner` / `LLMPlanner` 会自动过滤或降级到 `*_fallback`（cgroup 权重 + nice），闭环、评估、回滚逻辑完全一致：

```bash
python3 -m schedagent env-check   # sched_ext=false 属预期
sudo bash scripts/run_demo.sh latency
```

## 8. 常见问题与已知限制

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `env-check` sched_ext=false | 官方内核默认关闭 | 按 `docs/kernel.md` 重编 |
| 装载 scx 报 `No such file` | 调度器未构建 | `bash scripts/build_scx.sh` |
| `verify_sched_ext.sh` 冒烟失败 | BTF/权限/内核 | 检查 `dmesg \| tail`、`/tmp/scx_agent_smoke.log` |
| `localmodconfig` 裁剪驱动 | 仅保留当前虚机模块 | 换物理机或异构平台时使用官方 `.config` 全量编译 |
| `cgroup_skb` 挂载失败 | openEuler 默认 cgroup v1 混合层级 | 脚本会自动挂载 `/mnt/cgroup2`；`procfs.py` 已兼容混合层级 |
| `blkio.throttle` 返回 `ENODEV` | virtio-blk 需写整盘 `major:minor` | 如 `253:0`，`test_io_control.py` 自动推导 |
| 实验数据波动大 | 云主机共享 CPU | 增加 `REPS` 与 `DURATION`，取多轮中位数 |
