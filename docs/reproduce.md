# 复现指南

以下命令均在 openEuler 24.03 LTS SP3（root）上执行。

## 0. 获取代码

```bash
git clone https://github.com/<your-account>/openeuler-sched-agent.git
cd project3328599-427026
```


## 1. 安装依赖

```bash
sudo bash scripts/bootstrap.sh
```

## 2. 构建 sched_ext 内核

```bash
sudo bash scripts/build_kernel_scx.sh
sudo TEST_KEXEC=1 bash scripts/install_kernel_scx.sh
sudo reboot
```

重启后确认：

```bash
uname -r                                   # 6.6.0-145...-scx
grep CONFIG_SCHED_CLASS_EXT /boot/config-$(uname -r)   # CONFIG_SCHED_CLASS_EXT=y
cat /sys/sched_ext/state                   # 无调度器时为 disabled
```

## 3. 构建 scx 调度器

```bash
bash scripts/build_scx.sh
bash scripts/verify_sched_ext.sh
ls build/scx
```

## 4. 单元测试

```bash
python3 -m unittest discover -s tests -v
```

## 5. 运行演示

```bash
sudo bash scripts/run_demo.sh latency
```

该脚本会：

1. 创建目标 cgroup `schedagent_demo`；
2. 把当前 shell 放入 cgroup，使基准 workload 继承；
3. 运行一次闭环：基线测量 → 分类 → 应用 `latency` profile（装载 `scx_agent`）
   → 再测量 → 评分 → 保留/回滚。

## 6. 跑完整实验

```bash
sudo REPS=3 DURATION=20 bash scripts/run_experiment.sh
```

产物：

- `results/logs/loop-*.jsonl`：每轮闭环的完整记录（分类、profile、前后指标）
- `results/summary.csv` / `results/summary.md`：汇总表
- `results/latency_p99.png` / `results/throughput.png`（安装了 matplotlib 时）

## 7. 无 sched_ext 内核时的降级验证

如果暂时没有重编内核，Agent 仍可运行：`Router` 会自动选择 `*_fallback`
（cgroup 权重 + nice），闭环、评估、回滚逻辑完全一致：

```bash
python3 -m schedagent env-check   # sched_ext=false 属预期
sudo bash scripts/run_demo.sh latency
```

## 8. 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `env-check` sched_ext=false | 内核未开启 | 按 `docs/kernel.md` 重编 |
| 装载 scx 报 `No such file` | 调度器未构建 | `bash scripts/build_scx.sh` |
| `verify_sched_ext.sh` 冒烟失败 | BTF/权限/内核 | 检查 `dmesg | tail`、`/tmp/scx_agent_smoke.log` |
| 分类总是 mixed | 目标 cgroup 未包含 workload | 确认 workload 在该 cgroup 内运行 |
| 实验数据波动大 | 云主机共享 CPU | 增加 `REPS` 与 `DURATION`，取多轮中位数 |
