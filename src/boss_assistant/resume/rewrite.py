"""「零虚构」简历改写。

流水线上每一环都在为同一件事服务：**产出的每一句话都能回指到事实库里的某条事实**。

    JD 拆解 → 只用事实库改写 → 本地溯源校验（fact_refs / 数字核对）
          → 可选 LLM 复核 → 不合规的段落直接丢弃并记入 audit.blocked

被丢弃的内容不会悄悄消失：审计面板会列出「模型想写但没事实支撑」的原句，
用户可以看到缺口在哪，自己决定是补充事实还是放弃这条表述。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..config import get_config
from ..db.models import Job, Rewrite, Resume, utcnow
from ..llm.prompts import render
from ..llm.service import complete_json
from .models import Profile, fact_index
from .render import render_markdown

# ``jobs.match`` 依赖 ``resume.models``，这里在函数内延迟导入以打破包级循环。

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_DIGITS_ONLY = re.compile(r"[^\d.]")


class RewriteError(RuntimeError):
    pass


_UNIT_MULT = {"万": 10000, "萬": 10000, "千": 1000, "k": 1000, "K": 1000, "w": 10000, "W": 10000}
_QUANTITY_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([万萬千kKwW])?")


def _fact_numbers(facts: dict[str, str]) -> tuple[set[str], set[int], str]:
    """返回 (数字字面量集合, 折算后的数值集合, 纯数字串 blob)。"""

    text = " ".join(facts.values())
    blob = _DIGITS_ONLY.sub("", text)
    literals = {token.replace(",", "") for token in _NUM_RE.findall(text)}
    values: set[int] = set()
    for number, unit in _QUANTITY_RE.findall(text):
        try:
            amount = float(number.replace(",", ""))
        except ValueError:
            continue
        if unit:
            amount *= _UNIT_MULT.get(unit, 1)
        values.add(round(amount))
    return literals, values, blob


def _check_numbers(text: str, literals: set[str], values: set[int], blob: str) -> tuple[list[str], list[str]]:
    """数字核对，分两档：

    * ``hard``：事实库里彻底找不到这个数字 → 判为虚构，整条拦截。
    * ``weak`` ：只能作为别的数字的子串出现（例如把 2024 里的 "40" 当成绩）
      → 不拦截，但进审计面板要求人工确认，避免误杀「1.5 万」写成「15000」这类改写。
    """

    hard: list[str] = []
    weak: list[str] = []
    for token in _NUM_RE.findall(text or ""):
        clean = token.replace(",", "")
        if clean in literals:
            continue
        try:
            amount = float(clean)
        except ValueError:
            weak.append(token)
            continue
        if round(amount) in values:
            continue
        if clean in blob:
            weak.append(token)
        else:
            hard.append(token)
    return hard, weak


def _iter_units(result: dict[str, Any]):
    """遍历所有应携带 fact_refs 的条目，产出 ``(位置说明, 文本字段, 条目, 删除函数)``。"""

    summary = result.get("summary")
    if isinstance(summary, dict) and summary.get("text"):
        yield "个人简介", "text", summary, lambda: result.__setitem__("summary", {"text": "", "fact_refs": []})

    for group_index, group in enumerate(result.get("skills") or [], start=1):
        if not isinstance(group, dict):
            continue
        group_label = str(group.get("group") or group_index)
        items = group.get("items")
        if not isinstance(items, list):
            continue
        for item in list(items):
            if isinstance(item, dict) and (item.get("name") or item.get("note")):
                yield f"技能·{group_label}", "name", item, (lambda target=item, bucket=items: bucket.remove(target) if target in bucket else None)

    for section in ("experiences", "projects"):
        for entry in result.get(section) or []:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("company") or entry.get("name") or section)
            bullets = entry.get("bullets")
            if not isinstance(bullets, list):
                continue
            for bullet in list(bullets):
                if isinstance(bullet, dict) and bullet.get("text"):
                    yield f"{section}·{label}", "text", bullet, (lambda target=bullet, bucket=bullets: bucket.remove(target) if target in bucket else None)

    certificates = result.get("certificates")
    if isinstance(certificates, list):
        for item in list(certificates):
            if isinstance(item, dict) and item.get("name"):
                yield "证书", "name", item, (lambda target=item, bucket=certificates: bucket.remove(target) if target in bucket else None)


def validate_result(result: dict[str, Any], facts: dict[str, str], *, require_refs: bool = True) -> dict[str, Any]:
    """本地校验并就地裁剪，返回审计信息。"""

    literals, values, blob = _fact_numbers(facts)
    blocked: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    used_refs: set[str] = set()
    checked = 0

    for where, field, unit, remove in list(_iter_units(result)):
        checked += 1
        declared = unit.get("fact_refs")
        declared = [str(x) for x in declared] if isinstance(declared, list) else ([str(declared)] if declared else [])
        valid = [r for r in declared if r in facts]
        invalid = [r for r in declared if r not in facts]
        text = str(unit.get(field) or "")
        hard, weak = _check_numbers(text, literals, values, blob)

        if invalid:
            warnings.append({"where": where, "reason": "引用了事实库中不存在的 id", "refs": invalid, "text": text})
        if weak:
            warnings.append({"where": where, "reason": f"数字 {'、'.join(weak)} 只能匹配到别的数字的子串，请人工确认", "text": text})
        if hard:
            blocked.append(
                {
                    "where": where,
                    "reason": f"出现事实库中不存在的数字：{'、'.join(hard)}",
                    "text": text,
                    "numbers": hard,
                }
            )
            remove()
            continue
        if require_refs and not valid:
            blocked.append({"where": where, "reason": "没有任何可溯源的事实引用，按虚构处理", "text": text})
            remove()
            continue
        unit["fact_refs"] = valid
        used_refs.update(valid)

    return {
        "checked": checked,
        "used_refs": sorted(used_refs),
        "blocked": blocked,
        "warnings": warnings,
        "coverage": round(len(used_refs) / max(1, len(facts)) * 100, 1),
    }


async def deep_check(session: Session, result: dict[str, Any], facts: dict[str, str], *, provider_id: Optional[int] = None) -> list[dict[str, Any]]:
    """LLM 复核：把 bullet 和它引用的事实一起交给审查员，unsupported 即丢弃。"""

    units = [(w, f, u, r) for w, f, u, r in _iter_units(result) if u.get("fact_refs")]
    payload = [
        {"index": i, "text": str(unit.get(field)), "facts": {r: facts.get(r, "") for r in unit.get("fact_refs") or []}}
        for i, (_, field, unit, _) in enumerate(units)
    ]
    if not payload:
        return []
    system, user, _ = render(session, "fact_check", {"facts_json": facts, "bullets_json": payload})
    data, _meta = await complete_json(session, system=system, user=user, provider_id=provider_id)
    results = data.get("results") if isinstance(data, dict) else None
    flagged: list[dict[str, Any]] = []
    if not isinstance(results, list):
        return flagged
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            position = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if not (0 <= position < len(units)):
            continue
        verdict = str(item.get("verdict") or "")
        where, field, unit, remove = units[position]
        if verdict == "unsupported":
            flagged.append({"where": where, "reason": f"复核判定无事实支撑：{item.get('reason', '')}", "text": str(unit.get(field))})
            remove()
        elif verdict == "partial":
            unit["review"] = str(item.get("reason") or "部分表述超出所引事实")
    return flagged


def _job_block(job: Optional[Job], jd_text: str, title: str, company: str, city: str, salary_text: str) -> tuple[str, str]:
    if job is not None:
        block = (
            f"岗位：{job.title}\n公司：{job.company}\n城市：{job.city}\n薪资：{job.salary_text}\n"
            f"经验/学历：{job.experience} / {job.education}\n链接：{job.url}\n\n职位描述：\n{job.jd_text or job.brief}"
        )
        return block, (job.jd_text or job.brief or "")
    block = f"岗位：{title or '未命名岗位'}\n公司：{company or '-'}\n城市：{city or '-'}\n\n职位描述：\n{jd_text}"
    return block, jd_text


async def rewrite_resume(
    session: Session,
    resume: Resume,
    *,
    job_id: Optional[int] = None,
    jd_text: str = "",
    title: str = "",
    company: str = "",
    city: str = "",
    language: str = "zh",
    length: str = "one_page",
    emphasis: str = "",
    provider_id: Optional[int] = None,
    deep_check_enabled: bool = True,
) -> Rewrite:
    cfg = get_config()
    from ..jobs.match import analyze_jd, analyze_jd_text

    job = session.get(Job, job_id) if job_id else None
    if job is None and not (jd_text or "").strip():
        raise RewriteError("请选择一个已抓取的职位，或粘贴一段职位描述")

    profile = Profile.from_raw(resume.profile or {}).model_dump()
    facts = fact_index(profile)
    if len(facts) < 5:
        raise RewriteError("事实库条目过少，请先上传简历并确认结构化结果，避免无据可写")

    job_block, jd_body = _job_block(job, jd_text, title, company, city, "")
    requirements: list[dict[str, Any]] = []
    analysis_error = ""
    if job is not None:
        try:
            requirements = (await analyze_jd(session, job, provider_id=provider_id)).get("requirements") or []
        except Exception as exc:
            analysis_error = str(exc)
    if not requirements:
        try:
            data = await analyze_jd_text(
                session,
                job_title=title or (job.title if job else ""),
                company=company or (job.company if job else ""),
                city=city or (job.city if job else ""),
                salary_text=job.salary_text if job else "",
                jd_text=jd_body,
                provider_id=provider_id,
            )
            requirements = data.get("requirements") or []
        except Exception as exc:
            analysis_error = analysis_error or str(exc)

    length_hint = {"one_page": "一页以内", "two_page": "一到两页", "compact": "极简，只保留最相关的条目"}.get(length, length)
    system, user, version = render(
        session,
        "resume_rewrite",
        {
            "job_block": job_block[:20000],
            "requirements_json": requirements,
            "facts_json": facts,
            "language": {"zh": "中文", "en": "English"}.get(language, language),
            "length_hint": length_hint,
            "emphasis": emphasis or "按 JD 要求的重要程度自然排列",
        },
    )
    result, meta = await complete_json(session, system=system, user=user, provider_id=provider_id, temperature=cfg.rewrite.temperature)
    if not isinstance(result, dict):
        raise RewriteError("模型返回结构不符合预期")

    audit = validate_result(result, facts, require_refs=cfg.rewrite.require_fact_refs)
    if deep_check_enabled:
        try:
            audit["blocked"].extend(await deep_check(session, result, facts, provider_id=provider_id))
        except Exception as exc:
            audit["review_error"] = str(exc)
    audit["gaps"] = result.get("gaps") or []
    audit["facts_total"] = len(facts)
    audit["requirements"] = requirements
    audit["analysis_error"] = analysis_error
    audit["llm"] = meta

    markdown = render_markdown(result, basic=profile.get("basic") or {}, audit=audit)
    row = Rewrite(
        resume_id=resume.id,
        job_id=job.id if job else None,
        job_title=(job.title if job else title) or "自定义 JD",
        provider=str(meta.get("provider") or ""),
        model=str(meta.get("model") or ""),
        prompt_version=version,
        jd_snapshot=job_block[:20000],
        result=result,
        audit=audit,
        markdown=markdown,
        status="succeeded",
        created_at=utcnow(),
    )
    summary = row.result.get("summary")
    has_content = bool(summary.get("text")) if isinstance(summary, dict) else bool(summary)
    if not (row.result.get("experiences") or row.result.get("skills") or row.result.get("projects") or has_content):
        row.status = "empty"
        row.message = "所有段落都因缺少事实支撑被拦截，请补充事实库后重试"
    session.add(row)
    session.flush()
    return row
