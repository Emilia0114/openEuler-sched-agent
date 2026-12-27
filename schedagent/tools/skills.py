"""Skill：把多个 Tool 组合成可复用的高层能力（TOML 描述，零依赖）。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Optional

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from .base import invoke


@dataclass
class Skill:
    name: str
    description: str = ""
    steps: list[Dict[str, Any]] = field(default_factory=list)


_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)(?:\|([^}]*))?\s*\}\}")


def _substitute(value: Any, params: Dict[str, Any]) -> Any:
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            default = match.group(2) if match.group(2) is not None else ""
            if key in params:
                return str(params[key])
            return default

        return _VAR_RE.sub(_repl, value)
    if isinstance(value, list):
        return [_substitute(v, params) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, params) for k, v in value.items()}
    return value


def load_skills(directory: str) -> Dict[str, Skill]:
    skills: Dict[str, Skill] = {}
    if not os.path.isdir(directory) or tomllib is None:
        return skills
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".toml"):
            continue
        path = os.path.join(directory, name)
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        skill_data = data.get("skill", {})
        skill = Skill(
            name=skill_data.get("name", name[:-5]),
            description=skill_data.get("description", ""),
            steps=list(skill_data.get("steps", [])),
        )
        skills[skill.name] = skill
    return skills


def run_skill(skill: Skill, params: Optional[Dict[str, Any]] = None, dry_run: bool = False) -> list[Dict[str, Any]]:
    params = params or {}
    results: list[Dict[str, Any]] = []
    for step in skill.steps:
        tool_name = step.get("tool", "")
        args = _substitute(step.get("args", {}), params)
        if dry_run:
            results.append({"tool": tool_name, "args": args, "dry_run": True})
            continue
        try:
            out = invoke(tool_name, args)
            results.append({"tool": tool_name, "args": args, "ok": True, "result": out})
        except Exception as exc:  # Skill 中某一步失败时停止并返回原因
            results.append({"tool": tool_name, "args": args, "ok": False, "error": str(exc)})
            break
    return results
