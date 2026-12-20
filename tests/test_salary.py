"""薪资解析测试：各站点写法千奇百怪，解析必须稳定且「不猜」。"""

from __future__ import annotations

import pytest

from ai_work_assistant.jobs.salary import parse_salary


@pytest.mark.parametrize(
    "text,low,high,months",
    [
        ("15-25K·14薪", 15000, 25000, 14),
        ("1.5-3万", 15000, 30000, 12),
        ("8000-12000元/月", 8000, 12000, 12),
        ("10-15K", 10000, 15000, 12),
        ("2-3万·13薪", 20000, 30000, 13),
    ],
)
def test_monthly_ranges(text: str, low: int, high: int, months: int) -> None:
    result = parse_salary(text)
    assert result.available is True
    assert result.min_monthly == low
    assert result.max_monthly == high
    assert result.period_months == months


def test_daily_pay_is_not_inflated_into_monthly() -> None:
    """日薪按出勤日折算，不能被当成月薪虚高一个数量级。"""

    result = parse_salary("200-400元/天")
    assert result.available is True
    assert result.min_monthly == 4350
    assert result.max_monthly == 8700


def test_annual_salary_is_converted_and_marked() -> None:
    result = parse_salary("年薪30-50万")
    assert result.available is True
    assert result.min_monthly == 25000
    assert result.max_monthly == 41667
    assert "年薪" in (result.note or "")


@pytest.mark.parametrize("text", ["面议", "", "不限", "薪资保密"])
def test_unavailable_salaries(text: str) -> None:
    result = parse_salary(text)
    assert result.available is False
    assert result.min_monthly is None
    assert result.max_monthly is None


def test_none_input_does_not_raise() -> None:
    assert parse_salary(None).available is False
