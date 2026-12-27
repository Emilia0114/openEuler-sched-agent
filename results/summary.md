# 实验结果汇总

| bench | class | profile | scheduler | kept | before | after | 变化 |
|---|---|---|---|---|---|---|---|
| latency | latency_sensitive | latency | scx_agent | True | -2.1672 | -0.0732 | p99 +96.62% |
| latency | latency_sensitive | latency | scx_agent | True | -1.8784 | -0.0933 | p99 +95.03% |
| latency | latency_sensitive | latency | scx_agent | True | -1.5979 | -0.0871 | p99 +94.55% |
| mixed | latency_sensitive | latency | scx_agent | True | -6.8863 | -3.8655 | p99 +43.87% |
| mixed | latency_sensitive | latency | scx_agent | True | -7.4416 | -4.4711 | p99 +39.92% |
| mixed | latency_sensitive | latency | scx_agent | True | -7.4512 | -4.0418 | p99 +45.76% |
| throughput | throughput_bound | throughput | scx_agent | False | 5546933.81 | 5609998.22 | 吞吐 +1.14% |
| throughput | throughput_bound | throughput | scx_agent | False | 5586279.62 | 5567441.86 | 吞吐 -0.34% |
| throughput | throughput_bound | throughput | scx_agent | False | 5568284.53 | 5584645.94 | 吞吐 +0.29% |
