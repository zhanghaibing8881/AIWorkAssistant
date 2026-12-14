"""提示词模板：数据库覆盖代码默认值，界面可改。"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import PromptTemplate
from ..prompts import DEFAULTS, render_prompt


def seed_templates(session: Session) -> None:
    existing = set(session.scalars(select(PromptTemplate.key)).all())
    for item in DEFAULTS:
        if item["key"] in existing:
            continue
        session.add(
            PromptTemplate(
                key=item["key"],
                name=item["name"],
                description=item.get("description", ""),
                system=item["system"],
                user=item["user"],
                variables=item.get("variables", []),
                version=item.get("version", "v1"),
            )
        )
    session.flush()


def list_templates(session: Session) -> list[PromptTemplate]:
    return list(session.scalars(select(PromptTemplate).order_by(PromptTemplate.id)).all())


def get_template(session: Session, key: str) -> Optional[PromptTemplate]:
    return session.scalar(select(PromptTemplate).where(PromptTemplate.key == key))


def reset_template(session: Session, key: str) -> bool:
    row = get_template(session, key)
    default = next((d for d in DEFAULTS if d["key"] == key), None)
    if not row or not default:
        return False
    row.system, row.user = default["system"], default["user"]
    row.version = default.get("version", "v1")
    session.flush()
    return True


def render(session: Session, key: str, variables: dict[str, Any]) -> tuple[str, str, str]:
    """返回 (system, user, version)。未建表或无记录时回落到代码默认。"""

    row = get_template(session, key)
    if row is None:
        default = next((d for d in DEFAULTS if d["key"] == key), None)
        if default is None:
            raise KeyError(f"未知提示词模板：{key}")
        row_system, row_user, version = default["system"], default["user"], default.get("version", "v1")
    else:
        row_system, row_user, version = row.system or "", row.user or "", row.version
    return render_prompt(row_system, variables), render_prompt(row_user, variables), version
