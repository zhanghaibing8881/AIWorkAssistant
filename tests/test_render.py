"""渲染测试：Markdown → HTML → docx/pdf 的产物契约。

重点是「投递版」必须真的不含审计章节——带 `[skill-1]` 这类溯源标记和
「待补充」段落的版本只用于自己核对，发给 HR 会显得奇怪。
"""

from __future__ import annotations

from typing import Optional

import pytest

from ai_work_assistant.resume.render import (
    html_without_audit,
    markdown_to_html,
    render_html,
    render_markdown,
    to_docx,
)


@pytest.fixture()
def rewrite_result() -> dict:
    return {
        "headline": "5 年后端工程师",
        "summary": {"text": "5 年后端经验，主导订单系统重构", "fact_refs": ["basic.years_experience"]},
        "skills": [{"group": "语言", "items": [{"name": "Python", "note": "熟练", "fact_refs": ["skill-1"]}]}],
        "experiences": [
            {
                "company": "A公司",
                "title": "后端工程师",
                "start": "2020-01",
                "end": "2024-06",
                "bullets": [{"text": "负责订单系统，QPS 提升 3 倍", "fact_refs": ["exp-1.b1"]}],
            }
        ],
        "projects": [],
        "education": [{"school": "某大学", "degree": "本科", "major": "计算机"}],
        "certificates": [{"name": "系统架构设计师", "year": "2023", "fact_refs": ["cert-1"]}],
    }


@pytest.fixture()
def basic() -> dict:
    return {"name": "张三", "phone": "13800000000", "email": "z@x.com", "city": "杭州", "years_experience": "5"}


@pytest.fixture()
def audit() -> dict:
    return {
        "gaps": [{"requirement": "高并发经验", "why": "事实库无 10 万级 QPS 记录", "how_to_fill": "补充压测数据"}],
        "blocked": [{"where": "技能·语言", "reason": "没有可溯源的事实引用", "text": "Rust"}],
        "warnings": [],
        "coverage": 20.0,
        "used_refs": ["skill-1"],
        "facts_total": 15,
    }


def test_markdown_has_name_contact_and_section_order(rewrite_result: dict, basic: dict, audit: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    assert md.startswith("# 张三")
    assert "13800000000" in md and "杭州" in md
    for heading in ("## 个人简介", "## 专业技能", "## 工作经历", "## 教育背景"):
        assert heading in md
    assert md.index("## 个人简介") < md.index("## 专业技能") < md.index("## 工作经历")


def test_markdown_renders_fact_refs_as_markers(rewrite_result: dict, basic: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic)
    assert "`[skill-1]`" in md
    assert "`[exp-1.b1]`" in md
    assert "`[cert-1]`" in md


def test_audit_sections_are_appended_last(rewrite_result: dict, basic: dict, audit: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    assert "## 待补充（不会出现在投递版简历里）" in md
    assert "## 已拦截的虚构风险" in md
    assert "高并发经验" in md and "Rust" in md
    assert md.index("## 教育背景") < md.index("## 已拦截的虚构风险")


def test_markdown_without_audit_has_no_internal_sections(rewrite_result: dict, basic: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic)
    assert "已拦截" not in md
    assert "待补充" not in md


def test_html_without_audit_cuts_internal_sections_and_fact_markers(rewrite_result: dict, basic: dict, audit: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    body = html_without_audit(md)
    assert "Rust" not in body
    assert "高并发经验" not in body
    assert "## 个人简介" in body
    # 投递版正文不留内部角标
    assert "`[exp-1.b1]`" not in body
    assert "`[skill-1]`" not in body


def test_deliverable_html_drops_internal_sections_and_fact_markers(rewrite_result: dict, basic: dict, audit: dict) -> None:
    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    clean = render_html(html_without_audit(md), title="投递 A 公司", hide_audit=True)
    assert "Rust" not in clean
    assert "待补充" not in clean
    assert "张三" in clean
    assert "`[" not in clean


def test_review_version_keeps_fact_markers(rewrite_result: dict, basic: dict, audit: dict) -> None:
    """核对版必须保留角标，否则无法回溯每句话出自哪条事实。"""

    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    assert "`[skill-1]`" in md and "`[exp-1.b1]`" in md
    full = render_html(md, hide_audit=False)
    assert "skill-1" in full


def test_full_html_keeps_audit_for_review(rewrite_result: dict, basic: dict, audit: dict) -> None:
    html = render_html(render_markdown(rewrite_result, basic=basic, audit=audit), hide_audit=False)
    assert "Rust" in html
    assert "高并发经验" in html


def test_html_escaping_blocks_script_injection() -> None:
    """简历文本来自外部解析结果，标签不能原样注入页面。"""

    html = markdown_to_html("# <script>alert(1)</script>\n\n安全内容")
    assert "<script>" not in html
    assert "alert(1)" in html


def test_markdown_to_html_structure(rewrite_result: dict, basic: dict) -> None:
    html = markdown_to_html(render_markdown(rewrite_result, basic=basic))
    assert "<h1>张三</h1>" in html
    assert "<h2>专业技能</h2>" in html
    assert "<li>" in html


def test_to_docx_writes_a_real_zip_container(tmp_path, rewrite_result: dict, basic: dict) -> None:
    target = tmp_path / "resume.docx"
    path = to_docx(render_markdown(rewrite_result, basic=basic), target, title="张三")
    assert path.exists()
    assert path.stat().st_size > 1024
    assert path.read_bytes()[:2] == b"PK"  # docx = zip


def test_to_docx_creates_missing_parent(tmp_path, rewrite_result: dict, basic: dict) -> None:
    target = tmp_path / "nested" / "deep" / "resume.docx"
    assert to_docx(render_markdown(rewrite_result, basic=basic), target).exists()


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("6 年", "6 年经验"),   # 事实库里常带单位，不能再补一个「年」
        ("6", "6年经验"),
        ("5年以上", "5年以上经验"),
        ("", None),
    ],
)
def test_contact_line_years_are_not_doubled(rewrite_result: dict, raw: str, expected: Optional[str]) -> None:
    md = render_markdown(rewrite_result, basic={"name": "张三", "years_experience": raw})
    contact = md.splitlines()[1] if len(md.splitlines()) > 1 else ""
    assert "年年" not in md
    if expected:
        assert expected in contact
    else:
        assert " · " not in contact  # 没有年限就不该挤出半行联系方式


def test_export_keeps_the_two_versions_apart(rewrite_result: dict, basic: dict, audit: dict, tmp_path) -> None:
    """同名会互相覆盖：投递版写完再导核对版，用户拿到的其实是同一份。"""

    import asyncio
    from datetime import datetime, timezone

    from ai_work_assistant.resume.render import export_rewrite, render_markdown

    class _Row:
        created_at = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
        job_title = "后端开发工程师"
        result = rewrite_result

        def __init__(self, md: str) -> None:
            self.markdown = md

    md = render_markdown(rewrite_result, basic=basic, audit=audit)
    row = _Row(md)
    deliver = asyncio.run(export_rewrite(row, "md", out_dir=tmp_path, deliverable=True))
    review = asyncio.run(export_rewrite(row, "md", out_dir=tmp_path, deliverable=False))
    assert deliver.name != review.name, (deliver.name, review.name)
    assert "核对版" in review.name
    assert "`[" not in deliver.read_text(encoding="utf-8")
    assert "[skill-1]" in review.read_text(encoding="utf-8")


def test_export_docx_keeps_markers_only_in_review(rewrite_result: dict, basic: dict, audit: dict, tmp_path) -> None:
    import asyncio
    from datetime import datetime, timezone

    from ai_work_assistant.resume.render import export_rewrite, render_markdown

    class _Row:
        created_at = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
        job_title = "后端开发工程师"
        result = rewrite_result
        markdown = render_markdown(rewrite_result, basic=basic, audit=audit)

    from docx import Document

    def text_of(path) -> str:
        return "\n".join(p.text for p in Document(path).paragraphs)

    deliver = asyncio.run(export_rewrite(_Row(), "docx", out_dir=tmp_path, deliverable=True))
    review = asyncio.run(export_rewrite(_Row(), "docx", out_dir=tmp_path, deliverable=False))
    assert "[skill-1]" not in text_of(deliver), text_of(deliver)
    assert "[skill-1]" in text_of(review)


def test_to_pdf_honours_the_version_it_was_given(tmp_path, monkeypatch) -> None:
    """真实缺陷：to_pdf 里 render_html 默认 hide_audit=True，核对版也被剥干净，
    于是投递版与核对版导出成同一个文件。"""

    import asyncio
    import sys
    import types
    from pathlib import Path

    from ai_work_assistant.resume.render import to_pdf

    captured: dict[str, str] = {}

    class _Page:
        async def set_content(self, html: str, **_kw) -> None:
            captured["html"] = html

        async def pdf(self, path: str, **_kw) -> None:
            Path(path).write_bytes(b"%PDF-1.4 stub")

    class _Browser:
        async def new_page(self) -> _Page:
            return _Page()

        async def close(self) -> None:
            return None

    class _Playwright:
        chromium = None

        async def __aenter__(self):
            outer = self

            class _Chromium:
                async def launch(self, **_kw) -> _Browser:
                    return _Browser()

            outer.chromium = _Chromium()
            return self

        async def __aexit__(self, *_exc) -> bool:
            return False

    fake = types.ModuleType("playwright.async_api")
    fake.async_playwright = lambda: _Playwright()
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake)

    md = "- Python（6 年） `[skill-1]`\n\n## 待补充（不会出现在投递版简历里）\n\n- 缺 Java 经验\n"
    asyncio.run(to_pdf(md, tmp_path / "review.pdf", hide_audit=False))
    assert "[skill-1]" in captured["html"] and "待补充" in captured["html"]
    asyncio.run(to_pdf(md, tmp_path / "deliver.pdf", hide_audit=True))
    assert "[skill-1]" not in captured["html"] and "待补充" not in captured["html"]
