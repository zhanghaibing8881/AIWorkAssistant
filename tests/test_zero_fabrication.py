"""零虚构校验测试：这个数字与引用在事实库里查不到，就不许出现在简历上。

`validate_result` 会**就地裁剪** result，并把被丢弃的原句写进 audit，
所以这里同时断言「删掉了什么」和「留下了什么」。
"""

from __future__ import annotations

from ai_work_assistant.resume.rewrite import validate_result


def _result() -> dict:
    return {
        "summary": {"text": "拥有 10 年经验的全栈专家", "fact_refs": ["basic.years_experience"]},
        "skills": [
            {"group": "语言", "items": [{"name": "Python", "fact_refs": ["skill-1"]}, {"name": "Rust", "fact_refs": []}]}
        ],
        "experiences": [
            {
                "company": "A公司",
                "bullets": [
                    {"text": "负责订单系统，QPS 提升 3 倍", "fact_refs": ["exp-1.b1"]},
                    {"text": "从 0 到 1 搭建中台，成本降低 40%", "fact_refs": ["exp-1.b1"]},
                    {"text": "独立支撑 5000 万日活", "fact_refs": ["exp-1.b1"]},
                ],
            }
        ],
        "projects": [{"name": "对账平台", "bullets": [{"text": "日均处理 200 万单", "fact_refs": ["no-such-fact"]}]}],
    }


def test_fabricated_number_blocks_the_whole_bullet(facts: dict) -> None:
    result = _result()
    audit = validate_result(result, facts)
    texts = [b["text"] for b in audit["blocked"]]
    assert "独立支撑 5000 万日活" in texts
    assert all("5000 万日活" not in b["text"] for b in result["experiences"][0]["bullets"])


def test_missing_refs_is_treated_as_fabrication(facts: dict) -> None:
    result = _result()
    audit = validate_result(result, facts)
    blocked = {b["text"]: b["reason"] for b in audit["blocked"]}
    assert "Rust" in blocked
    assert "没有任何可溯源的事实引用" in blocked["Rust"]
    assert [i["name"] for i in result["skills"][0]["items"]] == ["Python"]


def test_unexisting_fact_id_is_blocked(facts: dict) -> None:
    result = _result()
    audit = validate_result(result, facts)
    assert "日均处理 200 万单" in [b["text"] for b in audit["blocked"]]
    assert result["projects"][0]["bullets"] == []


def test_substring_only_numbers_become_warnings_not_block(facts: dict) -> None:
    """「40%」能匹配到别的数字的子串时只提示人工确认，避免误杀正常改写。"""

    result = _result()
    audit = validate_result(result, facts)
    warned = [w["text"] for w in audit["warnings"]]
    assert "从 0 到 1 搭建中台，成本降低 40%" in warned
    assert all("40%" in w["text"] for w in audit["warnings"] if w["text"].startswith("从 0"))
    kept = [b["text"] for b in result["experiences"][0]["bullets"]]
    assert "从 0 到 1 搭建中台，成本降低 40%" in kept


def test_summary_without_supporting_fact_is_emptied(facts: dict) -> None:
    """个人简介里的「10 年」与事实库的「5」冲突，整段清空而不是留个错数字。"""

    result = _result()
    validate_result(result, facts)
    assert result["summary"]["text"] == ""


def test_audit_reports_coverage_and_used_refs(facts: dict) -> None:
    audit = validate_result(_result(), facts)
    assert audit["checked"] == 7
    assert audit["used_refs"] == ["exp-1.b1", "skill-1"]
    assert audit["coverage"] == round(len(audit["used_refs"]) / len(facts) * 100, 1)


def test_clean_result_is_untouched(facts: dict) -> None:
    clean = {
        "summary": {"text": "5 年后端经验", "fact_refs": ["basic.years_experience"]},
        "skills": [{"group": "语言", "items": [{"name": "Python", "fact_refs": ["skill-1"]}]}],
        "experiences": [{"company": "A公司", "bullets": [{"text": "QPS 提升 3 倍", "fact_refs": ["exp-1.b1"]}]}],
        "projects": [],
    }
    snapshot = {"summary": dict(clean["summary"]), "bullets": [dict(b) for b in clean["experiences"][0]["bullets"]]}
    audit = validate_result(clean, facts)
    assert audit["blocked"] == []
    assert clean["summary"] == snapshot["summary"]
    assert clean["experiences"][0]["bullets"] == snapshot["bullets"]


def test_require_refs_can_be_relaxed(facts: dict) -> None:
    """关掉引用要求后，只要数字有据就放行——用于纯规则兜底模式。"""

    result = {"summary": {"text": "5 年后端", "fact_refs": []}, "skills": [], "experiences": [], "projects": []}
    audit = validate_result(result, facts, require_refs=False)
    assert audit["blocked"] == []
    assert result["summary"]["text"] == "5 年后端"
