# AI 工作助手（ai-work-assistant）

本地运行的 AI 工作助手（当前能力集中在求职环节）：从 **boss直聘 / 前程无忧(51job) / 智联招聘** 等站点抓取职位、按条件筛选，
再依据目标岗位的 JD **改写你的简历**——让它更贴合岗位，但**绝不编造你没有的东西**。

- 界面：内置 Web 控制台（抓取队列、职位库、事实库、改写工作台、设置）
- LLM：界面里配置，支持任意 OpenAI 兼容端点 / Anthropic / Ollama，可配多级兜底链
- 简历：上传 docx / pdf / md / txt，解析成结构化「事实库」后由你逐条确认
- 产出：Markdown / HTML / **docx** / **PDF**，投递版与核对版分开
- 开源：MIT License，全部代码与站点配置均可自行修改

> ⚠️ 请先阅读 [合规与使用边界](#合规与使用边界)。抓取招聘网站涉及对方服务条款与 robots 约定。
> 本项目只提供技术手段与可维护的配置层：**必须你本人在弹出的浏览器里扫码登录后才能抓到数据**，
> 内置限速、页数上限与缓存时间窗，但使用责任在你。

[![许可证](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)](pyproject.toml)
[![CI](https://github.com/zhanghaibing8881/AIWorkAssistant/actions/workflows/ci.yml/badge.svg)](https://github.com/zhanghaibing8881/AIWorkAssistant/actions/workflows/ci.yml)

> **名称对照**：仓库 `AIWorkAssistant`、中文全称「AI 工作助手」、包名与命令行
> `ai-work-assistant` 指的是同一个东西，只是三种书写形态。`git clone` 得到的目录是
> `AIWorkAssistant`，`pip install -e .` 之后敲的命令是 `ai-work-assistant`。
> 另外注意：站点标识仍叫 `boss`（即 boss直聘），所以会看到
> `ai-work-assistant login boss` 这种句子——前面是程序名，后面是招聘网站，两者无关。

---

## 目录

- [给谁用，收不收费](#给谁用收不收费)
- [它解决什么问题](#它解决什么问题)
- [安装](#安装)
- [快速开始](#快速开始)
- [零虚构是怎么做到的](#零虚构是怎么做到的)
- [界面说明](#界面说明)
- [配置 LLM](#配置-llm)
- [命令行](#命令行)
- [配置文件](#配置文件)
- [新增/维护站点适配](#新增维护站点适配)
- [架构](#架构)
- [测试](#测试)
- [合规与使用边界](#合规与使用边界)
- [数据与隐私](#数据与隐私)
- [常见问题](#常见问题)
- [参与贡献](#参与贡献)
- [变更日志与许可证](#变更日志与许可证)

---

## 给谁用，收不收费

**免费**。这是给失业中、正在求职的老铁用的工具：没有付费版、没有会员、没有广告、
没有二维码引流，也没有作者的服务器 —— 全部跑在你自己的电脑上，简历和职位数据不出本机。
MIT 协议，你可以自用、改代码、fork 出去自己维护。

| 你会花多少钱 | 说明 |
| --- | --- |
| 软件本身 | 0 元，克隆下来 `pip install -e .` 就用，不用注册 |
| 大模型调用 | **唯一可能的开销**。接云端模型（DeepSeek、通义、Kimi 等）要自己的 API key，按量计费，改写一份简历通常几分钱级别；改用本地 [Ollama](https://ollama.com) 则完全 0 成本、简历也不出本机，代价是效果弱一些 |
| 网络与电脑 | 你自己的 |

它替你省下的是**时间**：一份简历按不同 JD 手工调表述，十几份下来就是整整一天；
这里抓取、筛选、按 JD 改写、导出 docx/PDF 是一条流水线，你只负责逐条确认事实。

它也**不做**这些事，免得你期待错：不代投、不打招呼、不保证面试率、不绕过站点验证码，
也不提供「内推」「包就业」之类任何东西。工具只把「按岗位诚实调整表述」这件事做顺手。

## 它解决什么问题

海投的痛点不是「找不到岗位」，而是**一份简历打天下**。真正有效的做法是按 JD 调整表述，
但手写容易漏、让模型直接改又经常开始「合理想象」。所以本项目把两件事拆开：

| 环节 | 做法 |
| --- | --- |
| 找岗位 | 多站点抓取入本地库，之后靠筛选引擎反复过滤，不再重复请求站点 |
| 改简历 | 简历先固化成「事实库」；改写时每条内容必须回指事实 id，回指不上的**本地直接裁剪** |

被裁剪的内容不会悄悄消失：审计面板会列出「模型想写但没事实支撑」的原句和被拦原因，
你可以决定是补充事实，还是放弃这条表述。

![流水线示意](docs/pipeline.svg)

---

## 安装

要求 Python 3.10 及以上（含 Windows PowerShell）。

```bash
git clone https://github.com/zhanghaibing8881/AIWorkAssistant.git
cd AIWorkAssistant

python -m venv .venv
.venv\Scripts\activate            # Linux/macOS 用 source .venv/bin/activate

pip install -r requirements.txt
pip install -e .                  # 提供 ai-work-assistant 命令
```

抓取需要 Playwright 的 Chromium（只做简历 PDF 导出也需要它）：

```bash
playwright install chromium
```

自检环境是否就绪：

```bash
ai-work-assistant doctor
```

`doctor` 会检查配置是否加载、依赖是否齐全、数据目录、站点 YAML 是否可解析、LLM 兜底链是否可用。

### 没配过 Python 环境？照着敲（Windows 10 / 11）

不需要懂命令行，逐行复制粘贴即可。

1. **装 Git**（<https://git-scm.com/download/win>，一路下一步）。不想装也可以：
   在仓库页面点绿色 **Code → Download ZIP**，解压后进到 `AIWorkAssistant` 目录，后面一样能跑。
2. **装 Python 3.12**（<https://www.python.org/downloads/>）。安装第一屏**必须勾选**
   `Add python.exe to PATH`，否则后面全都敲不了。已经装过但敲 `python` 提示「未找到命令」的，
   下文所有 `python` 都换成 `py -3`。
3. 在 `AIWorkAssistant` 文件夹的地址栏里输入 `powershell` 回车（会开一个当前目录的终端），
   把下面整段粘进去回车：

   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1

   pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
   pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple
   python -m playwright install chromium

   python -m ai_work_assistant.cli init
   python -m ai_work_assistant.cli serve
   ```

   这里故意用 `python -m ai_work_assistant.cli` 而不是 `ai-work-assistant`：
   如果 `Scripts` 目录不在 PATH，命令名会「不是内部或外部命令」，而前者一定能跑。
4. 浏览器打开 <http://127.0.0.1:8765>，接着看[快速开始](#快速开始)。

Linux / macOS 只有一处不同：激活虚拟环境用 `source .venv/bin/activate`。

常见拦路问题：

| 现象 | 原因与解法 |
| --- | --- |
| `Activate.ps1` 报「禁止运行脚本」 | PowerShell 执行策略拦的。执行 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` 后重开终端；或者改用 cmd：`.venv\Scripts\activate.bat` |
| `pip` 卡住不动 / `ReadTimeoutError` | 官方源慢。确认带上了上面的 `-i` 镜像参数，仍失败再加 `--timeout 120` 重试 |
| `playwright install` 下载失败或极慢 | 重试一次通常就好；持续失败就换镜像：`$env:PLAYWRIGHT_DOWNLOAD_HOST="https://npmmirror.com/mirrors/playwright/"` 然后再执行安装命令 |
| `ai-work-assistant` 不是内部或外部命令 | `Scripts` 不在 PATH，改用 `python -m ai_work_assistant.cli <子命令>`，功能完全一致 |
| 服务起了但网页打不开 | 先看终端有没有打印启动成功；地址必须是 `127.0.0.1:8765`；端口被占用说明之前已经起过一个，别重复起 |
| 首次搜索没弹浏览器 / 弹了扫完仍显示未登录 | 见[常见问题](#常见问题)。登录态存在 `data/browser/<站点>`，可以用 `python -m ai_work_assistant.cli login boss` 重新扫码 |

---

## 快速开始

```bash
ai-work-assistant init      # 生成 data/ 目录与默认配置
ai-work-assistant serve     # 启动 http://127.0.0.1:8765
```

浏览器打开 <http://127.0.0.1:8765>，按顺序做四件事：

1. **设置 → 模型服务**：填一个 OpenAI 兼容端点（DeepSeek / 通义 / Kimi / OpenRouter / 本地 Ollama 都行），
   点「测试」。不想用 LLM 也可以——简历可以直接在事实库里手工补全，改写会走规则兜底。
2. **简历 → 上传简历**：上传现有 docx / pdf / txt，解析完成后逐项确认事实库。
   这一步是「不胡编」的基础：**库里没有的，简历上就不会出现**。
3. **职位搜索**：填关键词与城市，勾选站点，点「入队搜索」。
   首次抓取某个站点会弹出有头浏览器让你扫码登录，登录态持久化在 `data/browser/<站点>`，之后复用。
   也可以先点「粘贴职位入库」，直接粘一段 JD 跳过抓取。
4. **改写工作台**：选简历 + 选职位 → 先看 JD 拆解出的要求清单 → 发起改写 →
   看审计面板 → 导出 docx / PDF / Markdown。

---

## 零虚构是怎么做到的

链路里每一环都在为同一件事服务：**产出的每一句话都能回指到事实库里的某条事实**。

```
简历原文 ──解析──▶ 事实库 Profile ──fact_index──▶ { "skill-1": "Python …", "exp-1.b1": "QPS 提升 3 倍 …" }
                                                        │
JD 原文 ──拆解──▶ requirements[] ──┐                     │
                                   ▼                     ▼
                            LLM 改写（提示词里写死：只允许用事实库内容，
                                   │        每个 bullet 必须给 fact_refs）
                                   ▼
                    validate_result()  本地校验，不经模型
                       ├─ 没有 fact_refs            → 丢弃，记入 audit.blocked
                       ├─ 引用了不存在的 id          → 记入 audit.warnings
                       ├─ 数字在事实库中查无此数      → 丢弃，记入 audit.blocked
                       └─ 数字只是别的数字的子串      → 记入 audit.warnings（人工确认）
                                   ▼
                    deep_check()  可选：再让模型逐条复核是否被所引事实覆盖
                                   ▼
                    渲染 Markdown → docx / PDF / HTML（投递版会剔除全部审计段落）
```

三道防线，越靠前越可靠：

1. **提示词约束**（`NO_FABRICATION_RULES`）——明确禁止编造公司、时间、数字、技术栈。
2. **本地溯源校验**（`resume/rewrite.py::validate_result`）——纯代码判断，模型再能吹也过不了这关。
   数字会做「字面量 + 单位折算（万/k/千）+ 子串」三档核对。
3. **LLM 复核**（`fact_check` 提示词）——可选的第四只眼，判定 `unsupported` 的条目同样丢弃。

因此界面上看到的「拦截 N 条」是**本地代码**数出来的，不是模型自报的。
相关测试见 [tests/test_zero_fabrication.py](tests/test_zero_fabrication.py)。

---

## 界面说明

| 标签页 | 用途 |
| --- | --- |
| 职位搜索 | 选站点/关键词/城市/页数发起抓取；下方是抓取执行列表 |
| 职位库 | 本地已抓职位的多条件筛选、详情、JD 拆解、收藏、标记投递状态 |
| 简历 | 上传/粘贴简历、编辑结构化事实库、确认事实 |
| 改写工作台 | 选简历与职位 → JD 拆解 → 改写 → 审计面板 → 预览与导出 |
| 设置 | 模型服务、兜底链、连通性测试、站点 YAML、运行参数、提示词、接口日志 |

几个刻意的设计：

- **排队中与执行中分开显示**。抓取任务入队后先显示「排队中」，worker 真正取到任务才切到「执行中」，
  并附带阶段文案（检查本地缓存 / 抓取列表中 / 补抓详情中 / 入库中）。
- **先查库，再抓网**。命中缓存时间窗（默认 720 分钟）时直接标记「命中缓存」，不发起网络请求。
- **接口全留痕**。所有 `/api/*` 请求记录方法、路径、参数、耗时、状态码，密钥字段自动打码，
  在「设置 → 接口日志」里可查可清。
- **硬超时**。单站点抓取有看门狗，LLM 调用、PDF 渲染都有超时，不会把队列钉死。
- **资源互斥**。每个站点一把锁，站点之间由 `max_browsers` 信号量限流，避免同时开一堆浏览器。

---

## 配置 LLM

「设置 → 模型服务」可配置多个 Provider，字段：

| 字段 | 说明 |
| --- | --- |
| 名称 | 自定义标识，改写记录里会显示用了哪个 |
| 类型 | `openai_compat` / `anthropic` / `ollama` |
| Base URL | 例如 `https://api.deepseek.com/v1`；`ollama` 类型留空则用 `http://127.0.0.1:11434` |
| API Key | 直接填，或填环境变量名（如 `DEEPSEEK_API_KEY`）——密钥不会明文出现在日志里 |
| 模型 | 如 `deepseek-chat`、`kimi-k2-0711-preview`、`qwen3-max` |
| 温度 / 超时 / 最大 token | 逐模型可调 |

多个 Provider 可组成**兜底链**（`llm.chain`）：主模型限流或超时会自动降级到下一个，
界面上的审计面板会显示本次调用的尝试次数与实际命中的模型。

命令行等价操作：

```bash
ai-work-assistant llm --name deepseek --model deepseek-chat --base-url https://api.deepseek.com/v1 --api-key-env DEEPSEEK_API_KEY
```

提示词本身也可编辑：「设置 → 提示词」提供 4 个模板
（`resume_extract` 简历结构化、`jd_analyze` JD 拆解、`resume_rewrite` 定向改写、`fact_check` 虚构复核），
改错了一键恢复默认。

---

## 命令行

界面能做的事都有 CLI 等价命令，方便脚本化和排障：

```bash
ai-work-assistant doctor                     # 环境自检
ai-work-assistant sites                      # 站点 YAML 概览
ai-work-assistant login boss                 # 弹有头浏览器扫码登录
ai-work-assistant check                      # 检查各站点登录态
ai-work-assistant search "后端开发" 杭州 --sites boss --pages 2
ai-work-assistant jobs --keyword python --salary-min 30 --exclude 外包 --limit 20
ai-work-assistant resume add ./我的简历.pdf
ai-work-assistant resume list
ai-work-assistant resume use 1
ai-work-assistant rewrite 1 42 --format docx # 简历1 × 职位42，并直接导出
ai-work-assistant rewrite 1 --jd-file jd.txt --length two_page
ai-work-assistant rewrites
ai-work-assistant serve --reload
ai-work-assistant reset                      # 清库清导出（需 --yes 确认）
```

`search` 会在当前进程内把队列跑完并实时打印每个站点的阶段与结果。

---

## 配置文件

优先级：**环境变量 > `config/settings.yaml` > `config/settings.example.yaml` 默认值**。
环境变量前缀 `AI_WORK_ASSISTANT_`，嵌套用双下划线，例如 `AI_WORK_ASSISTANT_SCRAPING__HEADLESS=true`。

```yaml
server:
  host: 127.0.0.1        # 只监听本机；改 0.0.0.0 前请自行加反代与鉴权
  port: 8765

paths:
  data_dir: ./data       # 数据库、上传件、导出件、浏览器 profile、日志的根目录
  sites_dir: ./config/sites

scraping:
  enabled: true          # 置 false 可整体停用抓取，只保留简历改写功能
  headless: false        # 首次登录要看到二维码，故默认有头
  site_timeout_s: 120    # 单站点看门狗
  max_browsers: 1        # 同时最多几个浏览器
  cache_ttl_minutes: 720 # 命中缓存就不重复请求站点
  delay_min_ms: 1500     # 请求间隔，对站点友好也是风控第一道防线
  delay_max_ms: 4000
  dump_on_failure: true  # 抓不到数据时存截图与 HTML 到 data/logs/debug，便于改 YAML

rewrite:
  require_fact_refs: true  # 关闭后只做数字核对（不推荐）

logging:
  api_log: true            # 记录所有 /api/* 请求
```

完整项见 [config/settings.example.yaml](config/settings.example.yaml)。
界面「设置 → 运行参数」只暴露标注为可调的项，改完立即写回 `config/settings.yaml`。

`data/` 已在 `.gitignore` 中——**简历原文、Cookie、登录会话、数据库都不应该进版本库**。

---

## 新增/维护站点适配

站点差异**全部写在 YAML 里**，Python 代码不含任何站点专有选择器（这条有测试守着：
`test_python_sources_contain_no_site_hostnames`）。新增站点不需要写代码：

```bash
copy config/sites\_template.yaml config/sites\newsite.yaml
# 改完热加载，不用重启
curl -X POST http://127.0.0.1:8765/api/sites/reload
```

关键结构（完整字段速查见 [_template.yaml](config/sites/_template.yaml) 顶部注释）：

```yaml
id: newsite
name: 新站点
enabled: false               # 模板默认关闭，验证过再打开，避免误抓
homepage: https://example.com

login:
  url: https://example.com/login
  auth_cookies: [SESSIONID]  # 出现即视为已登录
  logged_in_selector: ".job-list"
  redirect_markers: ["/login"]
  wait_seconds: 180

search:
  url: "https://example.com/search?kw={keyword}&city={city}&page={page}"
  scroll_to_load: true       # 瀑布流站点需要滚动触发
  scroll_rounds: 3
  responses:                 # 首选：拦截站点自己的列表 XHR JSON
    - match: /api/search
      items: "data.list"     # 列表在 JSON 中的路径
      total: "data.total"
      fields:                # 业务字段 -> JSON 路径，竖线表示「取不到就换下一个」
        site_job_id: "id | jobId"
        title: "jobName | name"
        company: "compName"
        salary_text: "salary"
        url: "jobUrl"
  dom:                       # 兜底：JSON 拦截失败时按 DOM 抽取
    item: ".job-item"
    fields:
      title: { selector: ".title", text: true }
      company: { selector: ".company", text: true }
    link: { selector: "a", attr: "href" }

detail:                      # 详情页补全 JD 全文
  url: "https://example.com/job/{site_job_id}.html"
  dom:
    jd_text: { selector: ".job-desc", text: true }

risk:                        # 风控特征，命中即中止本站点任务而不是硬试
  captcha_markers: ["安全验证", "访问过于频繁"]
  http_status: [403, 429]

cities:                      # 城市名 -> 站点城市码
  全国: ""
  北京: "010"
```

现成示例见 [boss.yaml](config/sites/boss.yaml)、[job51.yaml](config/sites/job51.yaml)、
[zhaopin.yaml](config/sites/zhaopin.yaml)。

**站点改版怎么办**：保持 `dump_on_failure: true`，抓取失败时会在 `data/logs/debug/` 落下截图与 HTML，
照着现场改 YAML 即可；「设置 → 站点」里能直接看每个站点的生效 YAML。

---

## 架构

```
src/ai_work_assistant/
├─ config.py          分层配置：env > settings.yaml > example，路径自动锚定项目根
├─ sites.py           站点 YAML 的数据模型
├─ prompts.py         4 个提示词模板与 {{变量}} 渲染
├─ cli.py             ai-work-assistant 命令行
├─ db/                SQLAlchemy 模型与会话（Job/Resume/Rewrite/SearchRun/ApiLog/LlmProvider/…）
├─ scraping/
│  ├─ browser.py      Playwright 持久化上下文、站点锁与并发信号量
│  ├─ base.py         配置驱动的适配器：URL → XHR 拦截 → DOM 兜底 → 归一化 → 风控探测
│  ├─ mapping.py      "a.b | c.d" 字段映射、列表定位
│  └─ registry.py     站点注册表与适配器工厂
├─ jobs/
│  ├─ service.py      「先查库后抓取」、抓取队列（SearchRun 行即队列）、后台 worker、看门狗
│  ├─ filter.py       筛选引擎（关键词/站点/城市/薪资/经验/学历/包含排除/排序分页）
│  ├─ salary.py       薪资归一化（K/万/日薪/年薪 → 月薪区间）
│  └─ match.py        JD 拆解与匹配打分
├─ resume/
│  ├─ models.py       Profile 事实库模型、fact_index、关键词抽取
│  ├─ parse.py        pdf/docx/txt/md 抽取、结构化解析、补 id
│  ├─ store.py        上传入库、激活、确认
│  ├─ rewrite.py      零虚构改写：validate_result / deep_check
│  └─ render.py       Markdown → HTML → docx → PDF，投递版裁剪
├─ llm/
│  ├─ service.py      调用、兜底链、超时、JSON 解析容错
│  ├─ store.py        Provider 增删改查与密钥解析
│  └─ prompts.py      提示词的数据库版本化
├─ api/
│  ├─ app.py          FastAPI 装配、/api 日志中间件、静态界面挂载
│  └─ routes/         sites / jobs / resumes / rewrites / llm / prompts / system / exports
└─ web/               无构建依赖的原生 ES 单文件 SPA（index.html / app.js / styles.css）
```

几个刻意坚持的约定：

- **硬编码是红线**：URL、选择器、字段映射、城市码、风控标识一律在 `config/sites/*.yaml`。
- **抓取是正式模块**，不是临时脚本；界面、CLI、worker 走同一套代码。
- **所有等待外部服务的地方都有硬超时**：浏览器导航、响应拦截、站点总控、LLM、PDF 渲染。
- **状态与阶段分离**：`status` 回答「排到哪了」，`stage` 回答「正在做什么」。
- 面向用户的文字、注释、日志一律中文。

---

## 测试

```bash
pip install pytest
pytest -q
```

覆盖：薪资解析、筛选引擎、事实库 id 与索引、零虚构校验的拦截/告警分支、
Markdown→HTML→docx 渲染与投递版裁剪、站点 YAML 完整性与硬编码守卫、
以及 API 契约（`/api/*` 日志、密钥打码、排队/执行状态分离）。

测试使用独立的临时数据目录，不会读写你真实的 `data/`。

---

## 合规与使用边界

你在使用前应知道并同意：

1. **遵守目标网站的服务条款与 robots 约定**。多数招聘平台禁止自动化访问，账号可能被封。
   开启抓取即视为你已自行评估并承担后果；不需要该能力时把 `scraping.enabled` 置为 `false` 即可整体停用。
2. **仅用于个人求职**，控制频率（内置 1.5–4 秒随机延时、页数上限、缓存时间窗），
   不做大规模采集、不转售数据、不骚扰招聘方。
3. **不绕过验证码与反爬机制**。风控命中时适配器直接中止该站点任务并留下现场（截图 + HTML），
   不会尝试规避；站点模板 `enabled` 默认为 `false`，未验证过的站点不会误抓。
4. **数据只留在本机**。简历原文、Cookie、登录态、数据库都在 `data/` 且已 gitignore；
   服务端只监听 `127.0.0.1`。若你改成对外监听，请自行加鉴权。
5. **LLM 会把简历内容发给所配置的模型服务商**。介意请先换成本地 Ollama。
6. **导出前务必人工复核**。本项目降低虚构风险，但不替代你对简历真实性的最终责任。

---

## 常见问题

**点「搜索」提示需要登录？**
运行 `ai-work-assistant login boss`（或在界面「设置 → 站点」点登录），扫码后登录态会持久化，之后不用重复扫。

**抓到 0 条？**
先看 `data/logs/debug/` 下的截图和 HTML——通常是站点改版导致选择器或 XHR 路径变了，
改对应 YAML 即可，不用动代码。`ai-work-assistant check` 能确认登录态。

**改写结果一片红（全是拦截）？**
说明事实库太薄。到「简历」页把经历、项目、技能的每一条补充完整并勾选确认，
尤其带上可核对的数字（年限、规模、指标）。

**PDF 导出失败？**
PDF 复用 Playwright 的 Chromium，先执行 `playwright install chromium`。
只想要 docx 则不依赖浏览器。

**不想用任何外部 LLM？**
可以。简历可以完全手工录入事实库；改写会按事实库与 JD 关键词做规则拼装，
数字核对与溯源裁剪这些保障逻辑仍然生效。

---

## 数据与隐私

这个项目处理的是两样最敏感的东西：**你的简历**和**你在招聘网站的登录态**。

| 内容 | 位置 | 是否进版本库 |
| --- | --- | --- |
| 简历原文、事实库 | `data/uploads/`、`data/ai_work_assistant.db` | 否 |
| 站点 Cookie / 登录会话 | `data/browser/<站点>` | 否 |
| 导出件 | `data/exports/`、数据库 | 否 |
| 接口调用日志（含参数） | 数据库 | 否 |
| LLM 密钥 | 建议只填**环境变量名**，密钥不落库 | 否 |

- 默认只监听 `127.0.0.1`，无遥测、无自动更新、不上传任何使用统计。
- 所有 `/api/*` 请求都会留痕，但 `api_key`、`token`、`secret`、`password`
  一类字段在落库前自动打码。
- 配了外部模型服务，简历事实与 JD 就会发给该服务商；介意请换本地 Ollama。
- `config/settings.yaml` 可能含你写的密钥，已在 `.gitignore` 里，仓库只有 example 模板。

完整边界、密钥处置与漏洞报告方式见 [SECURITY.md](SECURITY.md)。

---

## 参与贡献

站点适配失效是最常见的issue，也是最容易改错的一类——**城市码必须照站点自己的字典抄**，
写错会静默抓到别的城市，比直接报错更难发现。改之前请读
[CONTRIBUTING.md](CONTRIBUTING.md)，里面有取证方法、九条项目铁律和 PR 自查清单。

- 报缺陷 / 提功能 / 报站点问题：[新建 issue](https://github.com/zhanghaibing8881/AIWorkAssistant/issues/new/choose)
- 安全漏洞请走 [私下发报告](https://github.com/zhanghaibing8881/AIWorkAssistant/security/advisories/new)，不要开公开 issue
- 提交前 `pytest -q` 必须全绿；修 bug 请先加一个能复现它的测试

---

## 变更日志与许可证

- [CHANGELOG.md](CHANGELOG.md)：行为层面的变更记录，不写文件清单。
- [MIT](LICENSE)
