"""站点注册表：config/sites/*.yaml 即插件，加一个站点不用改 Python。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, Field


class LoginVerify(BaseModel):
    """配置化的登录态复检：cookies 只能证明扫过码，不能证明还没失效。"""

    url: str = ""
    # 从返回 JSON 里取的键路径，留空表示「取到非空内容就算通过」
    path: str = ""
    expect: str = "0"


class LoginConfig(BaseModel):
    url: str = ""
    auth_cookies: list[str] = Field(default_factory=list)
    logged_in_selector: str = ""
    logged_out_markers: list[str] = Field(default_factory=list)
    # 未登录时站点会把搜索页重定向到的地址片段，命中即判定需要登录
    redirect_markers: list[str] = Field(default_factory=list)
    # 界面写「已登录」而站点实际回「登录状态已失效」是两回事，靠这个复检挡住
    verify: Optional[LoginVerify] = None
    wait_seconds: int = 180


class ResponseRule(BaseModel):
    match: str
    items: str = ""
    total: str = ""
    root: str = ""
    fields: dict[str, str] = Field(default_factory=dict)


class DomField(BaseModel):
    selector: str
    text: bool = False
    attr: str = ""
    split: str = ""
    # 属性值是 JSON 时（很多站点把埋点数据塞在 data-* / sensorsdata 里），
    # 用它取其中的键，避免为每个站点写一段专有 JS。
    json_key: str = ""
    # 多个同名子元素（技能标签、福利标签）时收集成列表，而不是只取第一个。
    all: bool = False


class DomRule(BaseModel):
    item: str = ""
    fields: dict[str, DomField] = Field(default_factory=dict)
    link: Optional[DomField] = None
    # 列表页只有 id、没有可点链接时，用模板补出详情页 URL（支持 {site_job_id}）
    url_template: str = ""


class SearchConfig(BaseModel):
    url: str
    scroll_to_load: bool = False
    scroll_rounds: int = 2
    responses: list[ResponseRule] = Field(default_factory=list)
    dom: Optional[DomRule] = None


class DetailConfig(BaseModel):
    url: str = ""
    responses: list[ResponseRule] = Field(default_factory=list)
    dom: Optional[dict[str, DomField]] = None


class RiskConfig(BaseModel):
    captcha_markers: list[str] = Field(default_factory=list)
    http_status: list[int] = Field(default_factory=list)


class SiteConfig(BaseModel):
    id: str
    name: str
    enabled: bool = True
    homepage: str = ""
    locale: str = "zh-CN"
    login: LoginConfig = Field(default_factory=LoginConfig)
    search: SearchConfig
    detail: Optional[DetailConfig] = None
    risk: RiskConfig = Field(default_factory=RiskConfig)
    cities: dict[str, str] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)

    def city_code(self, city: str) -> str:
        if not city:
            return self.cities.get("全国", "")
        if city in self.cities:
            return self.cities[city]
        stripped = city.strip().rstrip("市")
        return self.cities.get(stripped, self.cities.get("全国", ""))


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def _normalize(doc: dict[str, Any]) -> dict[str, Any]:
    login = dict(doc.get("login") or {})
    login["auth_cookies"] = _as_list(login.get("auth_cookies"))
    login["logged_out_markers"] = _as_list(login.get("logged_out_markers"))
    login["redirect_markers"] = _as_list(login.get("redirect_markers"))
    doc["login"] = login

    for section in ("search", "detail"):
        block = doc.get(section)
        if not isinstance(block, dict):
            continue
        for rule in block.get("responses") or []:
            if isinstance(rule, dict):
                rule["match"] = str(rule.get("match", ""))
        dom = block.get("dom")
        if isinstance(dom, dict):
            fields = dom.get("fields")
            if isinstance(fields, dict):
                dom["fields"] = {k: (v if isinstance(v, dict) else {"selector": str(v), "text": True})
                                 for k, v in fields.items()}
            block["dom"] = dom
    return doc


class SiteRegistry:
    def __init__(self, sites_dir: Path) -> None:
        self.sites_dir = Path(sites_dir)
        self._sites: dict[str, SiteConfig] = {}
        self._errors: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        self._sites.clear()
        self._errors.clear()
        if not self.sites_dir.is_dir():
            return
        for path in sorted(self.sites_dir.glob("*.yaml")):
            if path.name.startswith("_"):
                continue  # 模板文件
            try:
                doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                if not isinstance(doc, dict):
                    raise ValueError("顶层必须是 mapping")
                doc = _normalize(doc)
                doc.setdefault("id", path.stem)
                doc.setdefault("name", doc["id"])
                # 直接把 doc 自己塞进 doc["raw"] 会形成自引用，JSON 序列化时炸成
                # 「Circular reference detected」，凡是要回传站点配置的接口都会 500。
                doc["raw"] = copy.deepcopy(doc)
                site = SiteConfig.model_validate(doc)
                self._sites[site.id] = site
            except Exception as exc:  # 单个配置写错不能拖垮整个应用
                self._errors[path.stem] = f"{type(exc).__name__}: {exc}"

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    def all(self, include_disabled: bool = True) -> list[SiteConfig]:
        sites = list(self._sites.values())
        return sites if include_disabled else [s for s in sites if s.enabled]

    def get(self, site_id: str) -> Optional[SiteConfig]:
        return self._sites.get(site_id)

    def require(self, site_id: str) -> SiteConfig:
        site = self._sites.get(site_id)
        if site is None:
            raise KeyError(f"未注册的站点：{site_id}")
        return site


_registry: Optional[SiteRegistry] = None


def get_site_registry(reload: bool = False) -> SiteRegistry:
    global _registry
    if _registry is None:
        from .config import get_config

        _registry = SiteRegistry(get_config().sites_dir)
    elif reload:
        _registry.reload()
    return _registry
