"""配置驱动的站点适配器。

一个站点的全部差异都写在 ``config/sites/<id>.yaml`` 里，本模块只负责：

    URL 模板 → 打开页面 → 优先拦截站点自身的列表 XHR → 失败则 DOM 兜底
             → 用 YAML 的字段映射归一化 → 风控探测

新增站点 = 复制 ``_template.yaml`` 改配置，不需要写 Python。
"""

from __future__ import annotations

import asyncio
import random
import re
from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote, urljoin, urlparse

from ..config import AppConfig, get_config
from ..sites import SiteConfig
from .browser import BrowserManager, get_browser_manager
from .mapping import apply_root, get_first, map_fields, pick_items


class ScrapeError(RuntimeError):
    """抓取失败（可归因、可展示给用户）。"""


class LoginRequired(ScrapeError):
    pass


class RiskControl(ScrapeError):
    pass


_JOB_ID_RE = re.compile(r"(?:job_detail/|job/|positionId=|jobId=|id=)([A-Za-z0-9_\-]+)")

# 通用 DOM 抽取器：选择器全部来自 YAML，代码里不含任何站点专有写法。
_DOM_JS = """
(args) => {
  const root = args.root ? document.querySelector(args.root) : document;
  if (!root) return [];
  const nodes = args.item ? Array.from(root.querySelectorAll(args.item)) : [root];
  const read = (scope, f) => {
    if (!f || !f.selector) return '';
    for (const raw of f.selector.split(',')) {
      const sel = raw.trim();
      if (!sel) continue;
      let el = null;
      if (f.all) {
        const many = Array.from(scope.querySelectorAll(sel)).filter(n => n !== scope);
        if (many.length) {
          const vals = many.map(n => {
            let v = f.attr ? (n.getAttribute(f.attr) || '') : (f.text ? (n.innerText || n.textContent) : n.textContent);
            return (v || '').replace(/\\u00a0/g, ' ').trim();
          }).filter(Boolean);
          if (vals.length) return vals;
        }
        continue;
      }
      if (scope.matches && scope.matches(sel)) el = scope;
      else el = scope.querySelector(sel);
      if (!el) continue;
      let val = '';
      if (f.attr) val = el.getAttribute(f.attr) || '';
      else if (f.text) val = el.innerText || el.textContent || '';
      else val = el.textContent || '';
      val = (val || '').replace(/\\u00a0/g, ' ').trim();
      if (val && f.json_key) {
        try {
          const parsed = JSON.parse(val);
          val = parsed && parsed[f.json_key] !== undefined && parsed[f.json_key] !== null
            ? String(parsed[f.json_key]) : '';
        } catch (e) {
          val = '';
        }
      }
      if (val) return f.split ? val.split(f.split).map(s => s.trim()).filter(Boolean) : val;
    }
    return '';
  };
  const out = [];
  for (const node of nodes) {
    const rec = {};
    for (const [key, f] of Object.entries(args.fields || {})) {
      const val = read(node, f);
      if (val) rec[key] = val;
    }
    if (args.link) {
      const href = read(node, args.link);
      if (typeof href === 'string' && href) {
        rec.url = new URL(href, location.href).href;
        const m = rec.url.match(args.idPattern || /(id=)([A-Za-z0-9_-]+)/);
        if (m) rec.site_job_id = m[2];
      }
    }
    const meaningful = Object.keys(rec).filter(k => ['title', 'company', 'jd_text', 'url'].includes(k));
    if (meaningful.length) out.push(rec);
  }
  return out;
}
"""


def _render_url(template: str, values: dict[str, str]) -> str:
    url = template
    for key, value in values.items():
        url = url.replace("{" + key + "}", value)
    return url


class ConfiguredSite:
    def __init__(
        self,
        site: SiteConfig,
        cfg: Optional[AppConfig] = None,
        browser: Optional[BrowserManager] = None,
    ) -> None:
        self.site = site
        self.cfg = cfg or get_config()
        self.browser = browser or get_browser_manager()

    # ---------- URL ----------
    def search_url(self, keyword: str, city: str, page: int) -> str:
        values = {
            "keyword": quote(keyword or ""),
            "city_code": self.site.city_code(city),
            "city": quote(self.site.city_code(city) or ""),
            "page": str(max(1, int(page))),
            "query": quote(keyword or ""),
        }
        return _render_url(self.site.search.url, values)

    def detail_url(self, job: dict[str, Any]) -> str:
        if job.get("url"):
            return str(job["url"])
        template = self.site.detail.url if self.site.detail else ""
        if not template:
            return ""
        return _render_url(
            template,
            {
                "site_job_id": quote(str(job.get("site_job_id") or "")),
                "url": quote(str(job.get("url") or "")),
            },
        )

    # ---------- 风控 ----------
    def _risk_hit(self, url: str, status: int, text: str) -> Optional[str]:
        if status and status in (self.site.risk.http_status or []):
            return f"HTTP {status}"
        lowered = (url or "").lower()
        for marker in self.site.risk.captcha_markers or []:
            if marker.lower() in lowered:
                return f"URL 命中风控标识：{marker}"
        snippet = (text or "")[:4000]
        for marker in self.site.risk.captcha_markers or []:
            if marker in snippet:
                return f"页面命中风控标识：{marker}"
        return None

    # ---------- 响应拦截 ----------
    async def _capture(self, response: Any, rules: list[Any], sink: list[Any]) -> None:
        try:
            matched = next((r for r in rules if r.match and r.match.lower() in (response.url or "").lower()), None)
            if matched is None:
                return
            status = response.status
            body: Any = None
            try:
                body = await response.json()
            except Exception:
                body = None
            sink.append({"url": response.url, "status": status, "body": body, "rule": matched})
        except Exception:
            pass  # 拦截器绝不能把主流程带崩

    # ---------- 登录态 ----------
    async def _session_ok(self, context: Any) -> bool:
        """配置了 ``login.verify`` 就必须真的问一次站点。

        cookies 只能证明「扫过码」：boss 在扫码前就发 bst/boot，界面因此显示已登录，
        真去搜索时站点回 ``当前登录状态已失效``。用 context.request 走同源带 cookie 请求，
        取 ``path`` 的值和 ``expect`` 比对。没配 verify 时视为通过（沿用旧行为）。
        """

        rule = self.site.login.verify
        if rule is None or not (rule.url or "").strip():
            return True
        try:
            resp = await asyncio.wait_for(context.request.get(rule.url), timeout=30)
            payload = await resp.json()
        except Exception:
            return False
        value = get_first(payload, rule.path) if rule.path else payload
        if isinstance(value, (dict, list)):
            return bool(value)
        if value is None:
            return False
        return str(value) == str(rule.expect)

    async def check_login(self) -> bool:
        site = self.site
        if not site.login.auth_cookies and not site.login.logged_in_selector:
            return True
        async with self.browser.lock(site.id):
            context = await self.browser.context(site.id, headless=True)
            cookies = {c["name"]: c.get("value", "") for c in await context.cookies(site.homepage or None)}
            if site.login.auth_cookies:
                # 有 cookie 判据的站点绝不新建页面跳一次：后台复检（界面轮询、脚本轮询）
                # 一跳转就把用户正在扫的二维码刷没，实测 20 秒一次的检查让登录页一直闪烁。
                if not any(cookies.get(name) for name in site.login.auth_cookies):
                    return False
                return await self._session_ok(context)
            page = await context.new_page()
            try:
                await page.goto(site.login.url or site.homepage, wait_until="domcontentloaded")
                return bool(await page.query_selector(site.login.logged_in_selector))
            except Exception:
                return False
            finally:
                await page.close()

    async def ensure_login(self, *, timeout_s: Optional[int] = None) -> bool:
        """弹出有头浏览器让人扫码，轮询直到出现登录 cookie 或超时。"""

        site = self.site
        wait = timeout_s or site.login.wait_seconds or 180
        async with self.browser.lock(site.id):
            context = await self.browser.context(site.id, headless=False)
            # 复用已有标签页而不是新开一页，超时后也不关掉它：新开页面会把用户正在扫的二维码
            # 挤到后面，关掉唯一一页则让窗口变成空白，两种表现都是「界面闪一下、没法扫」。
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(site.login.url or site.homepage, wait_until="domcontentloaded")
            deadline = asyncio.get_running_loop().time() + wait
            while asyncio.get_running_loop().time() < deadline:
                # 扫码期间站点会自己跳转（登录页 → 推荐页），那一刻读 cookie 或读 DOM 都会抛
                # 「Execution context was destroyed」。它是一次正常刷新，不是失败，
                # 绝不能让它终止整个登录流程——否则用户还没扫完任务就已经死了。
                try:
                    cookies = {c["name"] for c in await context.cookies(site.homepage or None)}
                except Exception:
                    await asyncio.sleep(2)
                    continue
                if site.login.auth_cookies:
                    detected = any(name in cookies for name in site.login.auth_cookies)
                elif site.login.logged_in_selector:
                    try:
                        detected = bool(await page.query_selector(site.login.logged_in_selector))
                    except Exception:
                        detected = False
                else:
                    detected = True
                # 检测到 cookie 只是第一步，还要站点自己认这个登录态
                if detected and await self._session_ok(context):
                    return True
                await asyncio.sleep(3)
            return False

    # ---------- 诊断 ----------
    async def _page_snippet(self, page: Any, limit: int = 400) -> str:
        try:
            text = await page.inner_text("body")
        except Exception:
            return ""
        return " ".join((text or "").split())[:limit]

    async def _diagnose(self, page: Any, reason: str) -> dict[str, Any]:
        """抓取拿不到数据时留下现场（截图 + HTML + 落盘路径），便于更新站点配置。

        这是「配置驱动」方案的配套能力：改版后不用猜，直接看证据改 YAML。
        """

        info: dict[str, Any] = {"url": page.url, "reason": reason}
        try:
            info["title"] = await page.title()
        except Exception:
            pass
        try:
            info["snippet"] = await self._page_snippet(page)
        except Exception:
            pass
        if not self.cfg.scraping.dump_on_failure:
            return info
        try:
            from pathlib import Path

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            folder = Path(self.cfg.log_dir) / "debug"
            folder.mkdir(parents=True, exist_ok=True)
            stem = folder / f"{self.site.id}-{stamp}"
            await page.screenshot(path=f"{stem}.png", full_page=False)
            html = await page.content()
            Path(f"{stem}.html").write_text(html, encoding="utf-8")
            info["dump"] = f"{stem}.png"
        except Exception:
            pass
        return info

    # ---------- 搜索 ----------
    async def search(self, keyword: str, city: str, pages: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        scraper = self.cfg.scraping
        rules = self.site.search.responses
        collected: list[Any] = []
        stats = {"pages": 0, "mode": "", "total": 0, "warnings": []}

        async with self.browser.lock(self.site.id):
            context = await self.browser.context(self.site.id)
            page = await context.new_page()
            handler = None
            if rules:
                loop = asyncio.get_running_loop()
                handler = lambda resp: loop.create_task(self._capture(resp, rules, collected))  # noqa: E731
                page.on("response", handler)
            items: list[dict[str, Any]] = []
            try:
                for number in range(1, max(1, pages) + 1):
                    url = self.search_url(keyword, city, number)
                    failure: Optional[tuple[int, str]] = None
                    try:
                        await page.goto(url, wait_until="domcontentloaded")
                    except Exception as exc:
                        failure = (0, str(exc))
                    await asyncio.sleep(2.0)
                    if self.site.login.logged_out_markers:
                        body_text = ""
                        try:
                            body_text = await page.inner_text("body")
                        except Exception:
                            body_text = ""
                        for marker in self.site.login.logged_out_markers:
                            if marker in body_text[:3000]:
                                raise LoginRequired(
                                    f"{self.site.name} 页面出现「{marker}」，登录态可能已失效，请重新登录"
                                )
                    hit = self._risk_hit(page.url, failure[0] if failure else 200, "")
                    if hit:
                        raise RiskControl(f"{self.site.name} 触发风控：{hit}")

                    # 未登录时站点常把搜索页重定向到登录/通行证页面
                    redirect = next(
                        (m for m in self.site.login.redirect_markers if m and m.lower() in (page.url or "").lower()),
                        "",
                    )
                    if redirect:
                        stats["debug"] = await self._diagnose(page, f"redirect:{redirect}")
                        raise LoginRequired(
                            f"{self.site.name} 被重定向到登录页（{redirect}），请先在「站点」页完成扫码登录"
                        )

                    if self.site.search.scroll_to_load:
                        for _ in range(max(0, self.site.search.scroll_rounds)):
                            await page.mouse.wheel(0, 1600)
                            await asyncio.sleep(0.9)

                    fresh = self._drain(collected)
                    if fresh:
                        items.extend(fresh)
                        stats["mode"] = "response"
                    else:
                        dom_items = await self._dom_search(page)
                        if dom_items:
                            items.extend(dom_items)
                            stats["mode"] = stats["mode"] or "dom"
                        elif number == 1:
                            stats["debug"] = await self._diagnose(page, "no-items")
                            stats["warnings"].append(
                                "列表接口与 DOM 均未取到数据"
                                + (f"（页面标题：{stats['debug'].get('title') or '空'}）" if stats.get("debug") else "")
                                + "，多半是登录态失效或站点改版，请按 data/logs/debug 下的截图与 HTML 更新 config/sites/"
                            )
                    stats["pages"] = number
                    if number < pages:
                        await asyncio.sleep(random.uniform(scraper.delay_min_ms, scraper.delay_max_ms) / 1000)
            finally:
                if handler:
                    page.remove_listener("response", handler)
                await page.close()

        merged = _dedupe(items)
        stats["found"] = len(merged)
        return merged, stats

    def _drain(self, collected: list[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for record in collected:
            rule = record["rule"]
            if record["status"] and record["status"] in (self.site.risk.http_status or []):
                raise RiskControl(f"{self.site.name} 接口返回 HTTP {record['status']}")
            payload = record.get("body")
            if not isinstance(payload, (dict, list)):
                continue
            scoped = apply_root(payload, rule.root)
            for raw in pick_items(scoped, rule.items):
                mapped = map_fields(raw, rule.fields)
                if not mapped:
                    continue
                mapped["_raw"] = raw
                out.append(_normalize_record(mapped, urlparse(record["url"]).netloc))
            if rule.total:
                total = get_first(scoped, rule.total)
                if isinstance(total, (int, float)):
                    out_total = int(total)
                    if out_total:
                        self._last_total = out_total
        collected.clear()
        return out

    async def _dom_search(self, page: Any) -> list[dict[str, Any]]:
        dom = self.site.search.dom
        if not dom or not dom.item:
            return []
        payload = await page.evaluate(
            _DOM_JS,
            {
                "item": dom.item,
                "fields": {k: v.model_dump() for k, v in dom.fields.items()},
                "link": dom.link.model_dump() if dom.link else None,
                "idPattern": _JOB_ID_RE.pattern,
                "root": "",
            },
        )
        out = []
        template = (dom.url_template or "").strip()
        for record in payload or []:
            record = {k: v for k, v in record.items() if v not in (None, "", [])}
            # 列表页给不出可点链接时按模板补 URL，下游详情抓取只认 url/site_job_id
            if template and not record.get("url"):
                ident = str(record.get("site_job_id") or "")
                if ident:
                    record["url"] = template.replace("{site_job_id}", ident)
            if record:
                out.append(_normalize_record(record, urlparse(page.url).netloc))
        return out

    # ---------- 详情 ----------
    async def fetch_detail(self, job: dict[str, Any]) -> dict[str, Any]:
        detail = self.site.detail
        url = self.detail_url(job)
        if not detail or not url:
            return {}
        rules = detail.responses
        collected: list[Any] = []
        async with self.browser.lock(self.site.id):
            context = await self.browser.context(self.site.id)
            page = await context.new_page()
            handler = None
            try:
                if rules:
                    loop = asyncio.get_running_loop()
                    handler = lambda resp: loop.create_task(self._capture(resp, rules, collected))  # noqa: E731
                    page.on("response", handler)
                await page.goto(url, wait_until="domcontentloaded")
                await asyncio.sleep(1.6)
                text = ""
                try:
                    text = await page.inner_text("body")
                except Exception:
                    text = ""
                hit = self._risk_hit(page.url, 200, text)
                if hit:
                    raise RiskControl(f"{self.site.name} 触发风控：{hit}")

                result: dict[str, Any] = {}
                for record in collected:
                    rule = record["rule"]
                    payload = apply_root(record.get("body"), rule.root)
                    if isinstance(payload, list) and payload:
                        payload = payload[0]
                    mapped = map_fields(payload, rule.fields)
                    for key, value in mapped.items():
                        if not result.get(key):
                            result[key] = value
                if not result.get("jd_text") and detail.dom:
                    payload = await page.evaluate(
                        _DOM_JS,
                        {
                            "item": "",
                            "fields": {k: v.model_dump() for k, v in detail.dom.items()},
                            "link": None,
                            "root": "",
                        },
                    )
                    for record in payload or []:
                        for key, value in record.items():
                            if value and not result.get(key):
                                result[key] = value
                return result
            finally:
                if handler:
                    page.remove_listener("response", handler)
                await page.close()

    async def close(self) -> None:
        await self.browser.close(self.site.id)


def _normalize_record(record: dict[str, Any], host: str) -> dict[str, Any]:
    out = dict(record)
    url = str(out.get("url") or "")
    if url and not url.startswith("http"):
        url = urljoin(f"https://{host}", url)
        out["url"] = url
    if not out.get("site_job_id") and url:
        match = _JOB_ID_RE.search(url)
        if match:
            out["site_job_id"] = match.group(1)
    if out.get("labels") and not isinstance(out["labels"], list):
        out["labels"] = [str(out["labels"])]
    for key in ("title", "company", "salary_text", "city", "district", "experience", "education", "brief", "jd_text"):
        if key in out and not isinstance(out[key], str):
            out[key] = str(out[key])
    return out


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        key = str(item.get("site_job_id") or item.get("url") or f"{item.get('title')}|{item.get('company')}")
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
