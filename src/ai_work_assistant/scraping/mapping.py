"""配置驱动的取值器。

站点 YAML 里的字段映射写成 ``"a.b | c.d"``：竖线分隔的是**备选路径**，
按顺序取第一个非空值。这样一次改版只需在 YAML 里追加一条备选路径，
不用碰 Python。

支持的路径语法（刻意保持极简，够用且可测）：
    jobName                 普通字段
    zpData.jobList          嵌套
    tags.0                  数组下标
    list[*].name            数组通配，返回展平后的列表
    salaryDesc | salary     备选路径
"""

from __future__ import annotations

from typing import Any, Iterable

_MISSING = object()


def _tokenize(path: str) -> list[str]:
    parts: list[str] = []
    for chunk in path.replace("[", ".").replace("]", ".").split("."):
        chunk = chunk.strip()
        if chunk:
            parts.append(chunk)
    return parts


def walk(obj: Any, path: str) -> Any:
    """按单条路径取值，取不到返回 ``_MISSING``。"""

    if not path:
        return _MISSING
    return _walk(obj, _tokenize(path))


def _walk(node: Any, tokens: list[str]) -> Any:
    if not tokens:
        return node
    if node is None:
        return _MISSING
    token, rest = tokens[0], tokens[1:]
    if token == "*":
        if not isinstance(node, list):
            return _MISSING
        # 通配之后还要继续往下取键，并把每个元素的结果收成列表
        collected = []
        for element in node:
            value = _walk(element, rest)
            if value is not _MISSING and not _is_empty(value):
                collected.append(value)
        return collected or _MISSING
    if isinstance(node, dict):
        if token not in node:
            return _MISSING
        return _walk(node[token], rest)
    if isinstance(node, list):
        try:
            return _walk(node[int(token)], rest)
        except (ValueError, IndexError):
            return _MISSING
    attr = getattr(node, token, _MISSING)
    if attr is _MISSING:
        return _MISSING
    return _walk(attr, rest)


def _is_empty(value: Any) -> bool:
    return value is None or value is _MISSING or value == "" or value == [] or value == {}


def get_first(obj: Any, spec: str, default: Any = None) -> Any:
    """按 ``"a | b | c"`` 依次尝试，返回第一个有值的结果。"""

    if not spec:
        return default
    for path in spec.split("|"):
        value = walk(obj, path.strip())
        if not _is_empty(value):
            return value
    return default


def _flatten(values: Iterable[Any]) -> list[Any]:
    out: list[Any] = []
    for value in values:
        if isinstance(value, list):
            out.extend(_flatten(value))
        elif not _is_empty(value):
            out.append(value)
    return out


def pick_items(payload: Any, spec: str) -> list[dict[str, Any]]:
    """从响应 JSON 中取出条目数组。"""

    raw = get_first(payload, spec, default=[])
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def map_fields(payload: Any, fields: dict[str, str]) -> dict[str, Any]:
    """把一条原始对象按字段映射表转换为归一化 dict。"""

    result: dict[str, Any] = {}
    for target, spec in fields.items():
        value = get_first(payload, spec)
        if _is_empty(value):
            continue
        if isinstance(value, list):
            value = _flatten(value)
            if not value:
                continue
        elif isinstance(value, dict):
            continue
        elif not isinstance(value, (str, int, float, bool)):
            continue
        result[target] = value
    return result


def apply_root(payload: Any, root: str) -> Any:
    if not root:
        return payload
    value = get_first(payload, root)
    return payload if _is_empty(value) else value
