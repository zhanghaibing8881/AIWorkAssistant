"""渲染与导出：Markdown / HTML / DOCX / PDF。

* ``render_markdown`` —— 网页预览与存档的通用底座，带事实溯源角标。
* ``render_html``       —— 自成一页的 HTML，给浏览器打印 PDF 用，也可直接交付。
* ``to_docx``           —— 用 python-docx 按结构生成，HR 拿到就能改。
* ``to_pdf``            —— 复用已下载的 Chromium 打印 HTML，排版与预览一致。
"""

from __future__ import annotations

import asyncio
import html as html_lib
import re
from pathlib import Path
from typing import Any, Optional

# 事实溯源角标：`[skill-1]` 或 `[exp-1.b1, basic.years_experience]`
_FACT_MARKER_RE = re.compile(r"\s*`\[[A-Za-z0-9_.\-,\s]+\]`")

_SEC_TITLES = {
    "summary": "个人简介",
    "skills": "专业技能",
    "experiences": "工作经历",
    "projects": "项目经历",
    "education": "教育背景",
    "certificates": "证书与奖项",
}


class ExportError(RuntimeError):
    pass


def _refs(unit: Any) -> str:
    if not isinstance(unit, dict):
        return ""
    refs = unit.get("fact_refs") or []
    return f" `[{', '.join(str(r) for r in refs)}]`" if refs else ""


def _years_label(value: Any) -> str:
    """把事实里的年限拼成「6 年经验」，避免出现「6 年年经验」。"""

    text = str(value or "").strip()
    if not text:
        return ""
    return (text if "年" in text else f"{text}年") + "经验"


def render_markdown(result: dict[str, Any], *, basic: Optional[dict[str, Any]] = None, audit: Optional[dict[str, Any]] = None) -> str:
    basic = basic or {}
    lines: list[str] = []
    name = str(basic.get("name") or "").strip()
    if name:
        lines.append(f"# {name}")
    contact = " · ".join(
        str(v) for v in (
            basic.get("phone"),
            basic.get("email"),
            basic.get("city"),
            _years_label(basic.get("years_experience")),
        ) if v
    )
    if contact:
        lines.append(contact)
    headline = str(result.get("headline") or "").strip()
    if headline:
        lines.append(f"**{headline}**")
    lines.append("")

    summary = result.get("summary")
    if isinstance(summary, dict) and summary.get("text"):
        lines += [f"## {_SEC_TITLES['summary']}", "", str(summary["text"]) + _refs(summary), ""]

    skills = result.get("skills") or []
    if skills:
        lines += [f"## {_SEC_TITLES['skills']}", ""]
        for group in skills:
            if not isinstance(group, dict):
                continue
            items = [i for i in (group.get("items") or []) if isinstance(i, dict)]
            if not items:
                continue
            rendered = []
            for item in items:
                note = str(item.get("note") or "").strip()
                rendered.append(f"{item.get('name', '')}{'（' + note + '）' if note else ''}{_refs(item)}")
            label = str(group.get("group") or "").strip()
            lines.append(f"- {'：'.join([label, '、'.join(rendered)]) if label else '、'.join(rendered)}")
        lines.append("")

    for section in ("experiences", "projects"):
        entries = result.get(section) or []
        if not entries:
            continue
        lines += [f"## {_SEC_TITLES[section]}", ""]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            left = entry.get("company") or entry.get("name") or ""
            right = entry.get("title") or entry.get("role") or ""
            period = " - ".join([str(v) for v in (entry.get("start"), entry.get("end")) if v])
            head = " | ".join([str(v) for v in (left, right) if v])
            lines.append(f"### {head}{' 　' + period if period else ''}")
            if entry.get("subtitle"):
                lines.append(f"*{entry['subtitle']}*")
            for bullet in entry.get("bullets") or []:
                if isinstance(bullet, dict) and bullet.get("text"):
                    lines.append(f"- {bullet['text']}{_refs(bullet)}")
                elif isinstance(bullet, str) and bullet.strip():
                    lines.append(f"- {bullet.strip()}")
            if entry.get("dropped") and entry.get("dropped_reason"):
                lines.append(f"> 为贴合岗位未展开：{', '.join(str(d) for d in entry['dropped'])}（{entry['dropped_reason']}）")
            keywords = entry.get("keywords") or []
            if keywords:
                lines.append(f"> 关键词：{'、'.join(str(k) for k in keywords)}")
            lines.append("")

    education = result.get("education") or []
    if education:
        lines += [f"## {_SEC_TITLES['education']}", ""]
        for item in education:
            if not isinstance(item, dict):
                continue
            parts = [str(v) for v in (item.get("school"), item.get("degree"), item.get("major")) if v]
            period = " - ".join([str(v) for v in (item.get("start"), item.get("end")) if v])
            lines.append(f"- {' | '.join(parts)}{'　' + period if period else ''}")
        lines.append("")

    certs = result.get("certificates") or []
    if certs:
        lines += [f"## {_SEC_TITLES['certificates']}", ""]
        for item in certs:
            if isinstance(item, dict) and item.get("name"):
                year = f"（{item['year']}）" if item.get("year") else ""
                lines.append(f"- {item['name']}{year}{_refs(item)}")
        lines.append("")

    keywords = result.get("keywords") or []
    if keywords:
        lines += ["## 关键词对齐", "", "、".join(str(k) for k in keywords), ""]

    notes = result.get("match_notes") or []
    if notes:
        lines += ["## 匹配说明", ""] + [f"- {n}" for n in notes] + [""]

    gaps = (audit or {}).get("gaps") or result.get("gaps") or []
    if gaps:
        lines += ["## 待补充（不会出现在投递版简历里）", ""]
        for gap in gaps:
            if isinstance(gap, dict):
                req = gap.get("requirement") or ""
                why = gap.get("why") or ""
                how = gap.get("how_to_fill") or ""
                lines.append(f"- **{req}**{('：' + why) if why else ''}{(' → ' + how) if how else ''}")
            elif str(gap).strip():
                lines.append(f"- {gap}")
        lines.append("")

    blocked = (audit or {}).get("blocked") or []
    if blocked:
        lines += ["## 已拦截的虚构风险", ""]
        for item in blocked:
            lines.append(f"- {item.get('where')}：{item.get('reason')}\n  > {item.get('text', '')[:120]}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_INLINE_RE = re.compile(r"`([^`]+)`")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def _inline(text: str) -> str:
    safe = html_lib.escape(text)
    safe = _BOLD_RE.sub(r"<strong>\1</strong>", safe)
    safe = _ITALIC_RE.sub(r"<em>\1</em>", safe)
    safe = _INLINE_RE.sub(r'<code class="fact">\1</code>', safe)
    return safe


def markdown_to_html(md: str) -> str:
    """Markdown 子集渲染（标题/列表/引用/加粗/行内码），无第三方依赖。"""

    out: list[str] = []
    in_list = False
    for raw in (md or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if line.startswith("#"):
            if in_list:
                out.append("</ul>")
                in_list = False
            level = len(line) - len(line.lstrip("#"))
            out.append(f"<h{min(6, level)}>{_inline(line.lstrip('#').strip())}</h{min(6, level)}>")
            continue
        if line.startswith(("- ", "* ", "> ")):
            if line.startswith("> "):
                out.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
                continue
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(line[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        out.append(f"<p>{_inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


_CSS = """
:root { --ink:#1f2328; --muted:#6b7280; --line:#e5e7eb; --accent:#0b62d6; }
* { box-sizing: border-box; }
body { margin:0; padding:48px 56px; color:var(--ink); background:#fff;
  font:14px/1.7 -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif; max-width:860px; }
h1 { font-size:26px; margin:0 0 4px; letter-spacing:.5px; }
h2 { font-size:16px; margin:26px 0 8px; padding-bottom:6px; border-bottom:1px solid var(--line); color:var(--accent); }
h3 { font-size:14.5px; margin:16px 0 4px; }
h3 + p { margin:2px 0; }
p { margin:6px 0; }
ul { margin:6px 0 6px 20px; padding:0; }
li { margin:3px 0; }
blockquote { margin:6px 0; padding:6px 10px; color:var(--muted); background:#f8fafc; border-left:3px solid var(--line); font-size:12.5px; }
code.fact { background:#eef4ff; color:var(--accent); padding:1px 5px; border-radius:4px; font-size:11px; }
.meta { color:var(--muted); font-size:12.5px; margin-bottom:18px; }
@media print { body { padding:0; } h2 { break-after:avoid; } h3 { break-after:avoid; } li { break-inside:avoid; } }
"""


def render_html(markdown_text: str, *, title: str = "简历", hide_audit: bool = True) -> str:
    if hide_audit:
        markdown_text = html_without_audit(markdown_text)
    body = markdown_to_html(markdown_text)
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<title>{html_lib.escape(title)}</title><style>{_CSS}</style></head><body>{body}</body></html>"
    )


def html_without_audit(markdown_text: str) -> str:
    """投递版正文：去掉核对章节与事实溯源标记。

    「待补充」「已拦截的虚构风险」和 `` `[skill-1]` `` 这类标记是给自己核对用的，
    发给 HR 会显得奇怪，所以四种导出格式都先经过这里剥离一遍。
    """

    for header in ("## 待补充", "## 已拦截的虚构风险"):
        if header in markdown_text:
            markdown_text = markdown_text.split(header)[0]
    markdown_text = _FACT_MARKER_RE.sub("", markdown_text)
    return markdown_text.rstrip() + "\n"


def to_docx(markdown_text: str, target: str | Path, *, title: str = "简历") -> Path:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(10.5)

    for line in (markdown_text or "").splitlines():
        text = line.strip()
        if not text:
            continue
        plain = _strip_md(text)
        if text.startswith("# "):
            para = doc.add_heading(level=0)
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            para.add_run(plain)
        elif text.startswith("## "):
            doc.add_heading(plain, level=1)
        elif text.startswith("### "):
            doc.add_heading(plain, level=2)
        elif text.startswith(("- ", "* ")):
            doc.add_paragraph(plain, style="List Bullet")
        elif text.startswith("> "):
            para = doc.add_paragraph(plain)
            para.paragraph_format.left_indent = Pt(12)
        else:
            doc.add_paragraph(plain)
    doc.save(str(path))
    return path


def _strip_md(text: str) -> str:
    text = _INLINE_RE.sub(r"\1", text)
    text = _BOLD_RE.sub(r"\1", text)
    text = _ITALIC_RE.sub(r"\1", text)
    return text.strip()


async def to_pdf(
    markdown_text: str,
    target: str | Path,
    *,
    title: str = "简历",
    timeout_s: int = 90,
    hide_audit: bool = False,
) -> Path:
    """用 Chromium 打印 PDF；失败时抛 ``ExportError`` 而不是静默降级。

    ``hide_audit`` 默认关闭：调用方（``export_rewrite``）已经决定过这份正文是投递版还是
    核对版，这里再剥一次会让核对版丢掉溯源角标，两份 PDF 变成同一个文件。
    """

    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    page_html = render_html(markdown_text, title=title, hide_audit=hide_audit)
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise ExportError("未安装 playwright，无法导出 PDF") from exc

    async def _print() -> None:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(page_html, wait_until="load")
                await page.pdf(path=str(path), format="A4", print_background=True,
                               margin={"top": "14mm", "bottom": "14mm", "left": "14mm", "right": "14mm"})
            finally:
                await browser.close()

    try:
        await asyncio.wait_for(_print(), timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        raise ExportError(f"PDF 导出超过 {timeout_s}s 已中止") from exc
    except Exception as exc:
        raise ExportError(f"PDF 导出失败：{exc}") from exc
    return path


async def export_rewrite(row: Any, fmt: str, *, out_dir: Path, deliverable: bool = True) -> Path:
    fmt = (fmt or "md").lower()
    stamp = row.created_at.strftime("%Y%m%d-%H%M") if getattr(row, "created_at", None) else "latest"
    safe_title = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", row.job_title or "resume")[:40]
    stem = f"{safe_title}-{stamp}" if deliverable else f"{safe_title}-{stamp}-核对版"
    markdown_text = row.markdown or render_markdown(row.result or {})
    body = html_without_audit(markdown_text) if deliverable else markdown_text
    out_dir.mkdir(parents=True, exist_ok=True)
    if fmt == "md":
        path = out_dir / f"{stem}.md"
        path.write_text(body, encoding="utf-8")
        return path
    if fmt == "html":
        path = out_dir / f"{stem}.html"
        path.write_text(render_html(body, title=row.job_title or "简历", hide_audit=deliverable), encoding="utf-8")
        return path
    if fmt == "docx":
        return to_docx(body, out_dir / f"{stem}.docx", title=row.job_title or "简历")
    if fmt == "pdf":
        return await to_pdf(body, out_dir / f"{stem}.pdf", title=row.job_title or "简历")
    raise ExportError(f"未知导出格式：{fmt}")
