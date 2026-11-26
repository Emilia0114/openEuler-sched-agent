"""schedagent —— 面向 openEuler 的自适应资源管控 Agent。

分层结构::

    sensors  感知 workload / 系统状态（/proc、cgroup、eBPF）
    workload 特征提取与负载分类
    policy   策略档案（profile）与路由（router）
    runtime  scx/sched_ext、cgroup、任务级控制后端
    tools    标准化的 Tool / Skill 接口（可被 CLI、脚本或 LLM 调用）
    loop     感知 -> 决策 -> 执行 -> 评估 -> 回滚 的闭环控制器
    bench    可复现的基准 workload 与统计
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
