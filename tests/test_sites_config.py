"""站点配置测试：硬编码是红线——所有站点差异必须来自 YAML。

这里同时充当 CI 守卫：任何 `config/sites/*.yaml` 写坏、或缺关键字段，
都会在跑测试时立刻暴露，而不是等用户点「搜索」才失败。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import boss_assistant
from boss_assistant.config import get_config
from boss_assistant.scraping.registry import get_site_registry

ALLOWED_PLACEHOLDERS = {"keyword", "query", "city", "city_code", "page", "site_job_id", "url"}


def _placeholders(template: str) -> set[str]:
    return set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", template))


def test_registry_parses_every_yaml_without_errors() -> None:
    registry = get_site_registry()
    assert not registry.errors, f"存在解析失败的站点配置：{registry.errors}"
    assert registry.all(), "站点配置目录为空"


def test_boss_zhipin_is_registered() -> None:
    ids = {site.id for site in get_site_registry().all()}
    assert "boss" in ids, ids


def test_every_site_can_be_located_and_has_a_search_entry() -> None:
    registry = get_site_registry()
    for site in registry.all():
        assert site.name, f"{site.id} 缺少显示名"
        assert site.homepage.startswith("http"), f"{site.id} homepage 非法"
        assert site.search.url, f"{site.id} 缺少搜索 URL 模板"
        # 列表要么能拦 XHR JSON，要么有 DOM 兜底，二者至少有一个可用
        assert site.search.responses or site.search.dom, f"{site.id} 既无 responses 也无 dom"
        assert registry.require(site.id) is site


def test_url_templates_use_only_declared_placeholders() -> None:
    for site in get_site_registry().all():
        templates = [site.search.url] + ([site.detail.url] if site.detail else [])
        for template in templates:
            if not template:
                continue
            unknown = _placeholders(template) - ALLOWED_PLACEHOLDERS
            assert not unknown, f"{site.id} 模板含适配器不会填充的占位符 {unknown}：{template}"


def test_field_mapping_syntax_is_pipe_alternation() -> None:
    """`"a.b | c.d"` 表示取不到就换下一个；写歪了会导致整站字段为空。"""

    from boss_assistant.scraping.mapping import get_first

    data = {"x": {"y": 1}, "z": 2}
    assert get_first(data, "x.y | z") == 1
    assert get_first(data, "nope.deep | z") == 2


def test_city_aliases_come_from_yaml() -> None:
    cfg = get_config()
    for site in get_site_registry().all():
        yaml_path = Path(cfg.sites_dir) / f"{site.id}.yaml"
        assert yaml_path.is_file(), f"{site.id} 没有对应的 YAML 文件"
        text = yaml_path.read_text(encoding="utf-8")
        for name in list(site.cities)[:5]:
            assert name in text, f"城市别名 {name} 未出现在 {yaml_path.name}"


def test_unknown_city_falls_back_to_nationwide() -> None:
    for site in get_site_registry().all():
        assert site.city_code("不存在的城市") == site.city_code(""), f"{site.id} 城市兜底失效"


def test_search_url_is_fully_rendered() -> None:
    from boss_assistant.scraping.base import ConfiguredSite

    for site in get_site_registry().all():
        url = ConfiguredSite(site).search_url("后端开发", "北京", 2)
        assert url.startswith("http"), url
        assert "{" not in url, f"{site.id} 占位符未被替换：{url}"


def test_unknown_site_raises_keyerror() -> None:
    with pytest.raises(KeyError):
        get_site_registry().require("not-a-site")


def test_python_sources_contain_no_site_hostnames() -> None:
    """站点域名只能出现在 config/sites/*.yaml 里，代码里出现就是硬编码。"""

    root = Path(boss_assistant.__file__).parent
    pattern = re.compile(r"https?://[a-z0-9./-]*?(liepin|zhaopin|51job|job51|lagou|kanzhun|bosszhipin)", re.I)
    offenders = []
    for path in root.rglob("*.py"):
        hit = pattern.search(path.read_text(encoding="utf-8"))
        if hit:
            offenders.append(f"{path.name}: {hit.group(0)}")
    assert not offenders, f"以下模块硬编码了站点地址：{offenders}"
