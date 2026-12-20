"""事实库测试：每条事实都要有稳定 id，供改写结果反向引用。

这是「不胡编乱造」的地基——``fact_index`` 的键集合就是改写时允许的引用全集。
"""

from __future__ import annotations

from ai_work_assistant.resume.models import Profile, fact_index, profile_keywords
from ai_work_assistant.resume.parse import ensure_ids


def test_ensure_ids_fills_missing_and_keeps_existing(profile_raw: dict) -> None:
    fixed = ensure_ids(profile_raw)
    assert fixed["skills"][0]["id"] == "skill-1"
    assert fixed["skills"][1]["id"] == "skill-9"  # 已有 id 不被改写
    assert fixed["experiences"][0]["bullets"][0]["id"] == "exp-1.b1"
    assert fixed["experiences"][0]["bullets"][1]["id"] == "exp-1.b9"


def test_ensure_ids_is_idempotent(profile_raw: dict) -> None:
    once = ensure_ids(profile_raw)
    assert fact_index(once) == fact_index(ensure_ids(once))


def test_fact_index_covers_every_section(profile: dict) -> None:
    facts = fact_index(profile)
    assert set(facts) == {
        "basic.name",
        "basic.phone",
        "basic.email",
        "basic.city",
        "basic.years_experience",
        "summary",
        "skill-1",
        "skill-9",
        "exp-1",
        "exp-1.b1",
        "exp-1.b9",
        "proj-1",
        "proj-1.b1",
        "edu-1",
        "cert-1",
    }
    assert facts["basic.name"] == "张三"
    assert facts["exp-1.b9"] == "带 4 人小组"


def test_fact_index_accepts_profile_model(profile: dict) -> None:
    """模型对象与字典两种入参口径一致，调用方不必自己 model_dump。"""

    assert fact_index(Profile.from_raw(profile)) == fact_index(profile)


def test_experience_fact_body_includes_company_title_dates_and_tech(profile: dict) -> None:
    body = fact_index(profile)["exp-1"]
    assert "A公司" in body
    assert "后端工程师" in body
    assert "2020-01" in body
    assert "Python" in body


def test_keywords_tech_terms_are_lowercase_and_deduped(profile: dict) -> None:
    words = profile_keywords(profile)
    assert len(words) == len(set(words))
    assert "python" in words
    assert "kubernetes" in words
    assert "mysql" in words


def test_keywords_keep_chinese_only_from_named_fields(profile: dict) -> None:
    """中文短语只取技能名/职位名/项目名/专业名，不从大段描述里切词。"""

    words = set(profile_keywords(profile))
    assert "对账平台" in words
    assert "负责订单系统" not in " ".join(words)


def test_partial_profile_does_not_raise() -> None:
    model = Profile.from_raw({"basic": {"name": "李四"}})
    facts = fact_index(model.model_dump())
    assert facts == {"basic.name": "李四"}
    assert model.experiences == []
