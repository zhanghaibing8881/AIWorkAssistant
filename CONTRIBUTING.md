# 参与贡献

先说一句：这个项目的价值不在代码量，而在几条**不能被悄悄破坏的约定**。
提 PR 之前请读完本页，尤其是「项目铁律」。

## 环境准备

```bash
git clone https://github.com/zhanghaibing8881/AIWorkAssistant.git
cd AIWorkAssistant

python -m venv .venv
.venv\Scripts\activate          # Linux/macOS 用 source .venv/bin/activate

pip install -e ".[dev]"         # 顺带装上 pytest
playwright install chromium     # 只有要真跑抓取或导出 PDF 时才需要
```

跑测试（不需要联网，也不需要真实浏览器）：

```bash
pytest -q
```

起服务：

```bash
ai-work-assistant init
ai-work-assistant serve            # http://127.0.0.1:8765
```

## 项目铁律

改动只要碰到下面任何一条，PR 大概率会被要求返工。

1. **硬编码是红线。** URL、CSS 选择器、接口字段映射、城市码、风控标识，全部写在
   `config/sites/<站点>.yaml` 里，Python 代码不得出现任何站点专有写法。
   这条有测试守着：`tests/test_sites_config.py::test_python_sources_contain_no_site_hostnames`。
2. **所有等待外部服务的地方必须有硬超时。** 浏览器导航、响应拦截、单站点总控、
   LLM 调用、PDF 渲染，一个都不许裸等。超时要有明确的中文原因，不能只抛异常。
3. **排队与执行是两件事。** 抓取任务的 `status` 回答「排到哪了」，`stage` 回答「正在做什么」，
   界面不许把「排队中」显示成「执行中」。
4. **先查库，再抓网。** 命中 `scraping.cache_ttl_minutes` 时间窗内必须直接复用库内数据，
   不发起网络请求；抓到的数据要落库，不要只留在内存里。
5. **零虚构不可退化。** 改写结果的每一条内容必须回指事实库 id，回指不上的由本地代码裁剪。
   裁剪与告警都写进 `audit`，不许静默丢弃。改这块必须同步更新
   `tests/test_zero_fabrication.py`。
6. **所有 `/api/*` 请求都要留痕。** 方法、路径、参数、耗时、状态码入库，
   密钥字段自动打码（见 `src/ai_work_assistant/api/app.py` 的中间件）。
7. **中文优先。** 面向用户的文字、代码注释、日志、提交信息、文档一律中文。
   标识符保持英文。
8. **不写临时脚本进仓库。** 取证、复现、调试脚本放本地并被 `.gitignore` 覆盖；
   要沉淀的能力必须进 `cli.py` 或正式模块。
9. **不承诺做不到的事。** README 和界面文案里不写没实现的功能、没验证过的站点。

## 新增或维护站点适配

站点适配是最常见的贡献，也是最容易做错的一种。正确姿势：

1. **抄字典，别凭印象。** 城市码、接口路径必须从站点自己的字典接口或真实响应里取。
   写错的码会**静默抓到别的城市**，比直接报错更难发现。
   例：boss 的城市码来自 `https://www.zhipin.com/wapi/zpgeek/common/data/city/site.json`，
   逐条核对后写进 [config/sites/boss.yaml](config/sites/boss.yaml)。
2. **优先拦 XHR，DOM 只做兜底。** `search.responses` 拦站点自己的列表接口，
   `search.dom` 在拦截失败时按选择器抽。改版时 DOM 先坏，JSON 通常还能活。
3. **登录判据要问站点，不能只看 cookie。** 很多站点扫码前就发会话 cookie，
   光看 cookie 会误报「已登录」。配 `login.verify`（一个返回码值稳定的同源接口）
   做真实校验，参考 boss 的 `getUserInfo.json` → `code == "0"`。
4. **有头取证再改配置。** `scraping.dump_on_failure: true` 时抓取失败会在
   `data/logs/debug/` 落下截图与 HTML；照着现场改 YAML，然后
   `curl -X POST http://127.0.0.1:8765/api/sites/reload` 热加载，不用重启。
5. **模板默认关闭。** `config/sites/_template.yaml` 里 `enabled: false`，
   真跑通一次再打开，避免误抓。

改完站点 YAML 请至少提供：命中风控时的表现、抓到的条数、一条样例记录的字段完整度。

## 提交流程

- 从 `main` 切分支，一个分支只解决一件事。
- 提交信息用中文，第一行说「改了什么」，正文说「为什么」——
  贴错误类型、接口返回、复现步骤比形容词有用。
- **`pytest -q` 必须全绿**，CI 也会跑它。修 bug 请先加一个能复现该 bug 的测试。
- 新增可调参数时三处同步：`config.py` 的模型、`config/settings.example.yaml`、
  以及 `api/routes/system.py` 的 `TUNABLE` 白名单（含中文名与说明，界面上才看得见）。

## 版本与发布

版本号在 `pyproject.toml` 的 `[project] version`，遵循语义化版本，
每次发布在 [CHANGELOG.md](CHANGELOG.md) 顶部补一段，写清**行为变化**而不是文件清单。

## 报问题

用 [issue 模板](https://github.com/zhanghaibing8881/AIWorkAssistant/issues/new/choose)。
抓取类问题请务必附上 `data/logs/debug/` 里的截图/HTML（先自行打码掉个人信息）
和「设置 → 接口日志」的相关行——没有现场证据的「抓不到」基本无法定位。
