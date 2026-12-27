# 调度器矩阵与消融实验（throughput）

- 参数：`reps=3`, `duration=10.0s`, `workers=2`, `hogs=4`

| 配置 | 调度器 | 参数 | 中位数 ops/s | 范围 | 相对基线 |
| --- | --- | --- | ---: | --- | ---: |
| `cfs_baseline` | `none` | `-` | 5,565,553 | 5,485,966 ~ 5,566,697 | +0.00% |
| `scx_simple` | `scx_simple` | `-` | 5,580,404 | 5,558,533 ~ 5,587,177 | +0.27% |
| `scx_qmap` | `scx_qmap` | `-` | 5,561,925 | 5,552,076 ~ 5,562,921 | -0.07% |
| `scx_agent_balanced` | `scx_agent` | `--slice-us 3000 --auto-boost` | 5,586,820 | 5,571,664 ~ 5,588,974 | +0.38% |
| `scx_agent_throughput` | `scx_agent` | `--slice-us 6000` | 5,567,239 | 5,477,318 ~ 5,583,585 | +0.03% |
