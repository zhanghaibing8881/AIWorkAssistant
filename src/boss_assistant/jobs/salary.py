"""薪资文本解析。

各站写法五花八门（``15-25K·14薪`` / ``1.5-3万`` / ``8000-12000元/月`` /
``200-400元/天`` / ``年薪30-50万`` / ``面议``），统一折算成**月薪区间（元）**
外加计薪月数，供筛选引擎使用。

解析不出来时返回 ``available=False``，绝不猜一个数字填进去。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any, Optional

_MULTIPLIER = {"k": 1000, "千": 1000, "w": 10000, "万": 10000, "萬": 10000}
# 折算到月薪的天数/小时数假设，只用于让「按天/按时结算」的岗位能参与区间比较
_DAYS_PER_MONTH = 21.75
_HOURS_PER_MONTH = 174.0

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_MONTHS_RE = re.compile(r"(\d{1,2})\s*薪")
_UNIT_RE = re.compile(r"(元|人民币|RMB|¥)?\s*/\s*(天|日|时|小时|月|周|年)")
_YEAR_FLAG = re.compile(r"(年薪|总包|年度)")
_NEGOTIABLE = ("面议", "面谈", "协商", "不详", "对话", "薪资面议")


@dataclass
class Salary:
    available: bool = False
    min_monthly: Optional[int] = None
    max_monthly: Optional[int] = None
    period_months: int = 12
    unit: str = "月"
    raw: str = ""
    note: str = ""

    @property
    def mid(self) -> Optional[float]:
        values = [v for v in (self.min_monthly, self.max_monthly) if v is not None]
        return sum(values) / len(values) if values else None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["mid"] = self.mid
        return data


def _to_monthly(value: float, unit: str, months: int) -> Optional[float]:
    if unit in ("月", ""):
        return value
    if unit in ("天", "日"):
        return value * _DAYS_PER_MONTH
    if unit in ("时", "小时"):
        return value * _HOURS_PER_MONTH
    if unit == "周":
        return value * 52 / 12
    if unit == "年":
        return value / max(1, months) if months > 12 else value / 12
    return value


def parse_salary(text: Any) -> Salary:
    if text is None:
        return Salary()
    raw = str(text).strip()
    if not raw:
        return Salary()
    if any(flag in raw for flag in _NEGOTIABLE):
        return Salary(raw=raw, note="面议")

    unit_match = _UNIT_RE.search(raw)
    unit = unit_match.group(2) if unit_match else "月"
    months_match = _MONTHS_RE.search(raw)
    period_months = int(months_match.group(1)) if months_match else 12
    is_yearly = bool(_YEAR_FLAG.search(raw)) and unit != "年"

    # 「14薪」「13薪」是计薪月数，不是薪资区间里的一个数字，先摘掉再取数
    body = _MONTHS_RE.sub("", raw)
    if unit_match:
        body = body[: max(0, body.find(f"/{unit}"))] if f"/{unit}" in body else body
    multiplier = _detect_multiplier(body)
    values = [float(number) * multiplier for number in _NUMBER_RE.findall(body)]
    values = [v for v in values if v > 0]
    if not values:
        return Salary(raw=raw, unit=unit, note="无法解析")

    if len(values) == 1:
        low = high = values[0]
    else:
        low, high = min(values), max(values)

    if unit == "年" or is_yearly:
        low = low / (period_months if period_months > 12 else 12)
        high = high / (period_months if period_months > 12 else 12)
        unit = "月"
    else:
        low = _to_monthly(low, unit, period_months) or low
        high = _to_monthly(high, unit, period_months) or high

    if period_months > 12 and unit != "年":
        # 「14薪」意味着年包更高，但月薪区间本身不变，只做记录
        pass

    return Salary(
        available=True,
        min_monthly=int(round(low)),
        max_monthly=int(round(high)),
        period_months=period_months,
        unit=unit,
        raw=raw,
        note="" if not is_yearly else "按年薪折算",
    )


def _has_wan(body: str) -> bool:
    return any(ch in body for ch in ("万", "萬", "w", "W"))


def _detect_multiplier(body: str) -> int:
    """整段薪资的单位倍数：K=千，万/萬=万，都没有就按元。"""

    if re.search(r"[Kk]", body):
        return _MULTIPLIER["k"]
    if re.search(r"[万千萬]", body):
        return _MULTIPLIER["万"]
    return 1


def format_monthly(salary: Salary) -> str:
    if not salary.available or salary.min_monthly is None:
        return salary.raw or ""
    low, high = salary.min_monthly / 1000, salary.max_monthly / 1000
    if abs(low - high) < 0.01:
        return f"{low:.0f}K"
    return f"{low:.1f}-{high:.1f}K".replace(".0-", "-").replace(".0K", "K")
