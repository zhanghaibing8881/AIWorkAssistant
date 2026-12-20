"""站点配置测试：硬编码是红线——所有站点差异必须来自 YAML。

这里同时充当 CI 守卫：任何 `config/sites/*.yaml` 写坏、或缺关键字段，
都会在跑测试时立刻暴露，而不是等用户点「搜索」才失败。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import ai_work_assistant
from ai_work_assistant.config import get_config
from ai_work_assistant.scraping.registry import get_site_registry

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
        templates += [site.search.dom.url_template] if site.search.dom else []
        for template in templates:
            if not template:
                continue
            unknown = _placeholders(template) - ALLOWED_PLACEHOLDERS
            assert not unknown, f"{site.id} 模板含适配器不会填充的占位符 {unknown}：{template}"


# ---------------- 2026-12 用真实页面/接口校准过的映射 ----------------
# 下面这份载荷是从 we.51job.com/api/job/search-pc 抓到的响应裁剪而来（只留用到的键、
# 缩短 JD），用来锁住字段映射：站点改版导致键名变化时，这个测试会先红，
# 而不是等界面上悄悄出现一片空字段。
JOB51_ITEM = {
    "jobId": "174503009",
    "jobName": "Java开发工程师",
    "fullCompanyName": "苏州晶宸企业管理有限公司",
    "companyName": "苏州晶宸企业管理",
    "provideSalaryString": "1.2-1.5万",
    "salary": "1.2-1.5万",
    "jobAreaString": "苏州",
    "jobAreaLevelDetail": {
        "provinceCode": "070000",
        "provinceString": "江苏省",
        "cityCode": "070300",
        "cityString": "苏州",
        "landMarkString": "工业园区",
    },
    "workYearString": "1-3年",
    "degreeString": "本科",
    "jobTags": ["1-3年", "本科", "java", "五险一金", "带薪年假"],
    "jobDescribe": (
        "岗位职责：\n1. 负责Java相关软件产品的设计、开发与维护\n"
        "2. 参与系统架构设计与核心模块编码\n3. 编写高质量、可维护的代码，并进行代码审查\n\n"
        "任职要求：\n1. 熟练掌握Java编程语言，具备良好的编程习惯\n2. 具备1-3年相关项目开发经验"
    ),
    "jobHref": "https://jobs.51job.com/suzhou/174503009.html?t=0_0",
    "jobWelfareCodeDataList": [{"chineseTitle": "五险一金"}, {"chineseTitle": "带薪年假"}],
}


def test_job51_response_mapping_extracts_every_key_field() -> None:
    from ai_work_assistant.scraping.mapping import map_fields

    site = get_site_registry().require("job51")
    rule = next(r for r in site.search.responses if "search-pc" in r.match)
    got = map_fields(JOB51_ITEM, rule.fields)

    assert got["site_job_id"] == "174503009"
    assert got["title"] == "Java开发工程师"
    # 公司名要用全称，简称会让去重指纹和界面展示都对不上
    assert got["company"] == "苏州晶宸企业管理有限公司"
    assert got["salary_text"] == "1.2-1.5万"
    assert got["city"] == "苏州"
    assert got["district"] == "工业园区"
    assert got["experience"] == "1-3年"
    assert got["education"] == "本科"
    assert got["url"] == "https://jobs.51job.com/suzhou/174503009.html?t=0_0"
    assert len(got["jd_text"]) > 120, "列表接口自带完整 JD，映射断了就会退化成只抓标题"


def test_job51_labels_fall_back_to_welfare_list_without_dicts() -> None:
    """福利字段是对象数组，只能取 chineseTitle，否则入库会变成一串 dict 文本。"""

    from ai_work_assistant.scraping.mapping import map_fields

    rule = next(r for r in get_site_registry().require("job51").search.responses if "search-pc" in r.match)
    got = map_fields({"jobTags": None, "jobWelfareCodeDataList": JOB51_ITEM["jobWelfareCodeDataList"]}, rule.fields)
    assert got["labels"] == ["五险一金", "带薪年假"]


def test_job51_city_codes_match_the_official_dictionary() -> None:
    """城市码来自 dd_city.json；早先凭印象填的码会把苏州抓成泸州、杭州抓成江苏。"""

    site = get_site_registry().require("job51")
    expected = {"苏州": "070300", "南京": "070200", "杭州": "080200", "宁波": "080300", "成都": "090200", "广州": "030200"}
    for name, code in expected.items():
        assert site.city_code(name) == code, f"{name} 应为 {code}，实为 {site.city_code(name)}"


def test_boss_city_codes_match_the_official_dictionary() -> None:
    """码取自 zhipin 自己的 city/site.json（400 城）。

    重庆曾被写成 101041700、大连写成 101160200：城市码错了不报错，只会安静抓到别的城市的职位，
    所以逐条锚定，且必须写「实测来自字典」而不是凭印象补。
    """

    site = get_site_registry().require("boss")
    expected = {
        "全国": "100010000",
        "北京": "101010100",
        "上海": "101020100",
        "重庆": "101040100",
        "大连": "101070200",
        "沈阳": "101070100",
        "南京": "101190100",
        "苏州": "101190400",
        "杭州": "101210100",
        "深圳": "101280600",
        "成都": "101270100",
    }
    for name, code in expected.items():
        assert site.city_code(name) == code, f"boss {name} 应为 {code}，实为 {site.city_code(name)}"


def test_dom_rule_supports_json_attribute_and_multi_element_fields() -> None:
    """列表卡片没有可点链接时，靠埋点属性里的 JSON 拿职位号——必须配置可表达，不能写死代码。"""

    site = get_site_registry().require("job51")
    dom = site.search.dom
    assert dom.item == ".joblist-item"
    assert dom.url_template.format(site_job_id="123") == "https://jobs.51job.com/all/123.html"
    ident = dom.fields["site_job_id"]
    assert (ident.attr, ident.json_key) == ("sensorsdata", "jobId")
    assert dom.fields["labels"].all is True


def test_dom_extractor_js_handles_json_key_and_all() -> None:
    """_DOM_JS 是字符串里的 JS，改坏了 Python 侧不会报错，只能静态校验关键分支存在。"""

    from ai_work_assistant.scraping.base import _DOM_JS

    for token in ("f.json_key", "JSON.parse", "f.all", "querySelectorAll"):
        assert token in _DOM_JS, f"DOM 抽取脚本缺少 {token} 分支"


def test_field_mapping_syntax_is_pipe_alternation() -> None:
    """`"a.b | c.d"` 表示取不到就换下一个；写歪了会导致整站字段为空。"""

    from ai_work_assistant.scraping.mapping import get_first

    data = {"x": {"y": 1}, "z": 2}
    assert get_first(data, "x.y | z") == 1
    assert get_first(data, "nope.deep | z") == 2


def test_wildcard_path_maps_remaining_keys_over_list() -> None:
    """`list[*].name` 必须真的逐个元素取 name——以前 * 之后的键被丢掉了。"""

    from ai_work_assistant.scraping.mapping import get_first, walk

    data = {"list": [{"name": "a", "v": 1}, {"name": "b"}, {}, {"name": None}]}
    assert get_first(data, "list[*].name") == ["a", "b"]
    assert get_first(data, "list[*].v") == [1]
    assert get_first(data, "list[*].missing") is None
    assert walk(data, "list.0.name") == "a"


def test_empty_value_falls_through_to_next_alternative() -> None:
    from ai_work_assistant.scraping.mapping import get_first

    assert get_first({"a": None, "b": "x"}, "a | b") == "x"
    assert get_first({"a": [], "b": "x"}, "a | b") == "x"
    assert get_first({"a": "", "b": 0}, "a | b") == 0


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
    from ai_work_assistant.scraping.base import ConfiguredSite

    for site in get_site_registry().all():
        url = ConfiguredSite(site).search_url("后端开发", "北京", 2)
        assert url.startswith("http"), url
        assert "{" not in url, f"{site.id} 占位符未被替换：{url}"


def test_unknown_site_raises_keyerror() -> None:
    with pytest.raises(KeyError):
        get_site_registry().require("not-a-site")


def test_python_sources_contain_no_site_hostnames() -> None:
    """站点域名只能出现在 config/sites/*.yaml 里，代码里出现就是硬编码。"""

    root = Path(ai_work_assistant.__file__).parent
    pattern = re.compile(r"https?://[a-z0-9./-]*?(liepin|zhaopin|51job|job51|lagou|kanzhun|bosszhipin)", re.I)
    offenders = []
    for path in root.rglob("*.py"):
        hit = pattern.search(path.read_text(encoding="utf-8"))
        if hit:
            offenders.append(f"{path.name}: {hit.group(0)}")
    assert not offenders, f"以下模块硬编码了站点地址：{offenders}"
