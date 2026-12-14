from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.token_counter import count_tokens


_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)


@dataclass(slots=True)
class SkillToolSchema:
    name: str
    description: str
    category: str = "read_only"
    parameters: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "parameters": self.parameters,
        }


@dataclass(slots=True)
class SkillDocument:
    name: str
    summary: str
    body: str
    source_path: Path
    triggers: list[str] = field(default_factory=list)
    tools: list[SkillToolSchema] = field(default_factory=list)

    def index_line(self) -> str:
        return f"- `{self.name}`: {self.summary}"

    def full_disclosure_block(self) -> str:
        parts = [
            f"### Skill: {self.name}",
            f"Summary: {self.summary}",
            "",
            self.body.strip(),
        ]
        if self.tools:
            parts.extend(
                [
                    "",
                    "#### Tool Schemas",
                    "```json",
                    json.dumps(
                        [tool.to_dict() for tool in self.tools],
                        ensure_ascii=False,
                        indent=2,
                    ),
                    "```",
                ]
            )
        return "\n".join(parts).strip()

    def compact_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "summary": self.summary,
            "tool_names": [tool.name for tool in self.tools],
            "source": str(self.source_path),
        }


def parse_skill_markdown(path: Path) -> SkillDocument:
    """Parse a skills/*/SKILL.md file with optional YAML frontmatter."""
    raw = path.read_text(encoding="utf-8")
    frontmatter: dict[str, Any] = {}
    body = raw.strip()

    match = _FRONTMATTER_RE.match(raw)
    if match:
        yaml_text, remainder = match.group(1), match.group(2)
        parsed = yaml.safe_load(yaml_text) or {}
        if isinstance(parsed, dict):
            frontmatter = parsed
        body = remainder.strip()

    name = str(frontmatter.get("name") or path.parent.name).strip()
    summary = str(
        frontmatter.get("summary")
        or frontmatter.get("description")
        or ""
    ).strip()
    if not summary:
        for line in body.splitlines():
            stripped = line.strip().lstrip("#").strip()
            if stripped:
                summary = stripped[:160]
                break
    if not summary:
        summary = f"Skill {name}"

    triggers_raw = frontmatter.get("triggers") or frontmatter.get("keywords") or []
    triggers = [str(item).strip().lower() for item in triggers_raw if str(item).strip()]

    tools: list[SkillToolSchema] = []
    for item in frontmatter.get("tools") or []:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("name") or "").strip()
        if not tool_name:
            continue
        tools.append(
            SkillToolSchema(
                name=tool_name,
                description=str(item.get("description") or "").strip(),
                category=str(item.get("category") or "read_only").strip().lower(),
                parameters=dict(item.get("parameters") or {}),
            )
        )

    return SkillDocument(
        name=name,
        summary=summary,
        body=body,
        source_path=path,
        triggers=triggers,
        tools=tools,
    )


class SkillRegistry:
    """Discovers skills/*/SKILL.md and provides progressive two-stage prompt disclosure."""

    def __init__(self, skills_dir: str | Path) -> None:
        self.skills_dir = Path(skills_dir)
        self._skills: dict[str, SkillDocument] = {}
        self._tool_to_skill: dict[str, str] = {}
        self.reload()

    def reload(self) -> int:
        skills: dict[str, SkillDocument] = {}
        tool_map: dict[str, str] = {}
        if self.skills_dir.exists():
            for skill_file in sorted(self.skills_dir.glob("*/SKILL.md")):
                doc = parse_skill_markdown(skill_file)
                skills[doc.name] = doc
                for tool in doc.tools:
                    tool_map[tool.name] = doc.name
        self._skills = skills
        self._tool_to_skill = tool_map
        return len(self._skills)

    def list_skills(self) -> list[SkillDocument]:
        return list(self._skills.values())

    def get(self, name: str) -> SkillDocument | None:
        key = str(name or "").strip()
        if key in self._skills:
            return self._skills[key]
        lowered = key.lower()
        for skill_name, doc in self._skills.items():
            if skill_name.lower() == lowered:
                return doc
        return None

    def skill_for_tool(self, tool_name: str) -> SkillDocument | None:
        owner = self._tool_to_skill.get(str(tool_name or "").strip())
        return self._skills.get(owner) if owner else None

    def tool_schema(self, tool_name: str) -> SkillToolSchema | None:
        doc = self.skill_for_tool(tool_name)
        if not doc:
            return None
        for tool in doc.tools:
            if tool.name == tool_name:
                return tool
        return None

    def build_index_prompt(self) -> str:
        """Stage 1 (Compact): inject ONLY skill names and one-line summaries."""
        if not self._skills:
            return ""
        lines = [
            "## Available Skills (Progressive Disclosure Index)",
            "Only skill names and one-line summaries are loaded initially to save tokens.",
            "When a user task requires a skill, emit a JSON directive:",
            '{"action": "load_skill", "skill": "<skill_name>"}',
            "Once disclosed, you will receive full instructions and JSON tool schemas.",
            "",
        ]
        for doc in self._skills.values():
            lines.append(doc.index_line())
        return "\n".join(lines)

    def build_full_prompt(self, skill_names: list[str] | None = None) -> str:
        """Stage 2 (On-Demand) or Baseline Comparison (All): full instructions + tool schemas."""
        selected = (
            [self._skills[name] for name in skill_names if name in self._skills]
            if skill_names is not None
            else list(self._skills.values())
        )
        if not selected:
            return ""
        header = "## Disclosed Skill Instructions & Tool Schemas"
        blocks = [doc.full_disclosure_block() for doc in selected]
        return header + "\n\n" + "\n\n---\n\n".join(blocks)

    def match_intent(self, text: str, *, max_matches: int = 2) -> list[SkillDocument]:
        """Lightweight lexical intent matcher for optional hint/fallback matching."""
        lowered = str(text or "").lower()
        if not lowered:
            return []
        scored: list[tuple[int, SkillDocument]] = []
        for doc in self._skills.values():
            score = 0
            if doc.name.lower() in lowered:
                score += 5
            for trigger in doc.triggers:
                if trigger and trigger in lowered:
                    score += 3
            for tool in doc.tools:
                if tool.name.lower() in lowered:
                    score += 4
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda item: (-item[0], item[1].name))
        return [doc for _, doc in scored[:max_matches]]

    def compare_first_turn_tokens(
        self,
        *,
        base_system_prompt: str,
        user_messages: list[dict[str, Any]],
        model: str = "gpt-4o-mini",
    ) -> dict[str, Any]:
        """Measure Turn-1 token savings of Progressive Disclosure vs Full Injection."""
        user_text = "\n".join(str(m.get("content", "")) for m in user_messages)
        compact_prompt = "\n\n".join(
            part for part in (base_system_prompt, self.build_index_prompt(), user_text) if part
        )
        full_prompt = "\n\n".join(
            part for part in (base_system_prompt, self.build_full_prompt(), user_text) if part
        )
        progressive_tokens = count_tokens(compact_prompt, model=model)
        full_tokens = count_tokens(full_prompt, model=model)
        saved_tokens = max(0, full_tokens - progressive_tokens)
        reduction_pct = (
            round((saved_tokens / full_tokens) * 100.0, 2) if full_tokens > 0 else 0.0
        )
        return {
            "skill_count": len(self._skills),
            "progressive_turn1_tokens": progressive_tokens,
            "full_injection_turn1_tokens": full_tokens,
            "saved_tokens": saved_tokens,
            "reduction_pct": reduction_pct,
        }


__all__ = [
    "SkillDocument",
    "SkillRegistry",
    "SkillToolSchema",
    "parse_skill_markdown",
]
