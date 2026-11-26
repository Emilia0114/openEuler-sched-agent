"""标准化的 Tool 接口。

一个 Tool 由「元数据 + JSON Schema + 处理函数」组成，可被 CLI、脚本或 LLM
以统一方式发现和调用；新增能力只需注册一个 Tool，无需改动 Agent 主体。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional


@dataclass
class Tool:
    name: str
    description: str
    category: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    requires_root: bool = False

    def schema(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}

    def call(self, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self.handler is None:
            raise RuntimeError(f"tool {self.name} 没有实现")
        payload = dict(args or {})
        missing = [k for k in self.parameters.get("required", []) if k not in payload]
        if missing:
            raise ValueError(f"tool {self.name} 缺少参数: {missing}")
        result = self.handler(payload)
        if not isinstance(result, dict):
            result = {"result": result}
        return result


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        if not tool.name:
            raise ValueError("tool 必须有 name")
        self._tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise KeyError(f"未知 tool: {name}（可用: {sorted(self._tools)}）")
        return self._tools[name]

    def names(self) -> list[str]:
        return sorted(self._tools)

    def list(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def schemas(self) -> list[Dict[str, Any]]:
        return [t.schema() for t in self.list()]

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)


def tool(
    name: str,
    description: str,
    category: str = "general",
    parameters: Optional[Dict[str, Any]] = None,
    requires_root: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """注册装饰器；被装饰函数接收一个 dict 参数并返回 dict。"""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        registry.register(
            Tool(
                name=name,
                description=description,
                category=category,
                parameters=parameters or {"type": "object", "properties": {}},
                handler=func,
                requires_root=requires_root,
            )
        )
        return func

    return decorator


# 全局注册表：内置工具在 builtin.py 中注册
registry = ToolRegistry()


def invoke(name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return registry.get(name).call(args)


def _signature_doc(func: Callable[..., Any]) -> str:
    return inspect.getdoc(func) or ""
