"""Tool / Skill 接口。"""

from .base import Tool, ToolRegistry, invoke, registry, tool

# 导入内置工具以完成注册（副作用导入）
from . import builtin as _builtin  # noqa: F401  (side-effect registration)
from . import extension as _extension  # noqa: F401  (side-effect registration)

__all__ = ["Tool", "ToolRegistry", "invoke", "registry", "tool"]
