"""简历事实库模型。

``Profile`` 是「唯一可用信息源」：改写简历时，模型只能引用这里的条目。
每个条目都带稳定 ``id``（``exp-1.b2`` 这种），改写结果里每条 bullet 的
``fact_refs`` 必须能在 :func:`fact_index` 里查到，否则按虚构拦截。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from pydantic import BaseModel, Field, ConfigDict


class Basic(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = ""
    phone: str = ""
    email: str = ""
    city: str = ""
    years_experience: str = ""
    intent_position: str = ""
    intent_city: str = ""
    homepage: str = ""


class Skill(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    name: str = ""
    level: str = ""
    years: str = ""
    evidence: str = ""


class Bullet(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    text: str = ""
    metrics: list[str] = Field(default_factory=list)


class Experience(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    company: str = ""
    title: str = ""
    start: str = ""
    end: str = ""
    city: str = ""
    description: str = ""
    bullets: list[Bullet] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)


class Project(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    name: str = ""
    role: str = ""
    start: str = ""
    end: str = ""
    description: str = ""
    bullets: list[Bullet] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)


class Education(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    school: str = ""
    degree: str = ""
    major: str = ""
    start: str = ""
    end: str = ""
    notes: str = ""


class NamedItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    name: str = ""
    year: str = ""
    label: str = ""
    text: str = ""


class Profile(BaseModel):
    model_config = ConfigDict(extra="allow")

    basic: Basic = Field(default_factory=Basic)
    summary: dict[str, Any] = Field(default_factory=dict)
    skills: list[Skill] = Field(default_factory=list)
    experiences: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    certificates: list[NamedItem] = Field(default_factory=list)
    awards: list[NamedItem] = Field(default_factory=list)
    others: list[NamedItem] = Field(default_factory=list)

    @classmethod
    def from_raw(cls, data: Optional[dict[str, Any]]) -> "Profile":
        return cls.model_validate(data or {})


# ---------- 事实索引 ----------

_SECTION_PREFIX = {
    "skills": "skill",
    "experiences": "exp",
    "projects": "proj",
    "education": "edu",
    "certificates": "cert",
    "awards": "award",
    "others": "other",
}


def _join(parts: list[str]) -> str:
    return " / ".join([p.strip() for p in parts if p and str(p).strip()])


def fact_index(profile: dict[str, Any] | Profile) -> dict[str, str]:
    """展开成 ``{fact_id: 事实原文}``，供改写校验与前端溯源使用。"""

    data = profile if isinstance(profile, dict) else profile.model_dump()
    index: dict[str, str] = {}

    basic = data.get("basic") or {}
    for key, value in basic.items():
        if value:
            index[f"basic.{key}"] = str(value)
    summary = (data.get("summary") or {}).get("text") if isinstance(data.get("summary"), dict) else data.get("summary")
    if summary:
        index["summary"] = str(summary)

    for section, prefix in _SECTION_PREFIX.items():
        items = data.get(section) or []
        if not isinstance(items, list):
            continue
        for position, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("name"), str) and item.get("name"):
                label = item["name"]
            else:
                label = _join([item.get("company", ""), item.get("title", ""), item.get("school", ""), item.get("role", ""), item.get("label", "")])
            item_id = str(item.get("id") or f"{prefix}-{position}")
            body = _join(
                [
                    label,
                    item.get("degree", ""),
                    item.get("major", ""),
                    item.get("position", ""),
                    f"{item.get('start', '')}-{item.get('end', '')}" if item.get("start") or item.get("end") else "",
                    item.get("level", ""),
                    item.get("years", ""),
                    item.get("text", ""),
                    item.get("evidence", ""),
                    item.get("notes", ""),
                    _join(item.get("tech_stack") or []),
                ]
            )
            if body:
                index[item_id] = body
            for b_position, bullet in enumerate(item.get("bullets") or [], start=1):
                if not isinstance(bullet, dict):
                    continue
                text = str(bullet.get("text") or "").strip()
                if not text:
                    continue
                b_id = str(bullet.get("id") or f"{item_id}.b{b_position}")
                metrics = bullet.get("metrics") or []
                index[b_id] = text + (f"（量化：{_join([str(m) for m in metrics])}）" if metrics else "")

    return index


_TECH_RE = re.compile(r"[A-Za-z][A-Za-z0-9\+\#\.]{1,20}")
_CN_RE = re.compile(r"[\u4e00-\u9fff]{2,8}")


def profile_keywords(profile: dict[str, Any] | Profile) -> list[str]:
    """抽取用于本地匹配的关键词。

    英文/技术名从全部事实里取（这类词区分度高），中文短语只从
    技能名、职位名、项目名、专业名取——从大段描述里切中文词组
    噪声太大，会把「负责订单系统」这类短语当成能力去匹配。
    """

    data = profile if isinstance(profile, dict) else profile.model_dump()
    facts = fact_index(data)
    terms: list[str] = []

    for text in facts.values():
        terms.extend(_TECH_RE.findall(text))

    explicit: list[str] = []
    for item in data.get("skills") or []:
        if isinstance(item, dict):
            explicit.append(str(item.get("name") or ""))
    for section in ("experiences", "projects"):
        for item in data.get(section) or []:
            if not isinstance(item, dict):
                continue
            explicit.extend([str(item.get("title") or ""), str(item.get("name") or ""), str(item.get("role") or "")])
            explicit.extend(str(t) for t in (item.get("tech_stack") or []))
    for item in data.get("education") or []:
        if isinstance(item, dict):
            explicit.append(str(item.get("major") or ""))
    for section in ("certificates", "awards"):
        for item in data.get(section) or []:
            if isinstance(item, dict):
                explicit.append(str(item.get("name") or ""))
    explicit.append(str((data.get("basic") or {}).get("intent_position") or ""))

    for phrase in explicit:
        terms.append(phrase)
        terms.extend(_CN_RE.findall(phrase))

    seen: dict[str, int] = {}
    for word in terms:
        key = (word or "").strip()
        if len(key) < 2:
            continue
        low = key.lower()
        seen[low] = max(seen.get(low, 0), len(key))
    return sorted(seen, key=lambda k: (-seen[k], k))


def profile_to_text(profile: dict[str, Any] | Profile, *, limit: int = 20000) -> str:
    lines: list[str] = []
    for fact_id, text in fact_index(profile).items():
        lines.append(f"[{fact_id}] {text}")
    return "\n".join(lines)[:limit]


def needs_confirmation(profile: dict[str, Any]) -> list[str]:
    """列出解析后仍需人工确认的关键缺口，界面据此提示用户补充。"""

    gaps: list[str] = []
    basic = profile.get("basic") or {}
    if not basic.get("years_experience"):
        gaps.append("工作年限没有明确抽取到，请确认")
    if not profile.get("experiences"):
        gaps.append("没抽取到工作经历，建议手动补充")
    if not profile.get("skills"):
        gaps.append("没抽取到技能清单，改写时难以对齐 JD 关键词")
    bullets = sum(len(e.get("bullets") or []) for e in profile.get("experiences") or [])
    bullets += sum(len(p.get("bullets") or []) for p in profile.get("projects") or [])
    if bullets < 3:
        gaps.append("可引用的成果条目少于 3 条，改写空间有限")
    if not profile.get("education"):
        gaps.append("未抽取到教育背景")
    return gaps
