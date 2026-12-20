# 变更日志

本项目的所有值得注意的变更都记录在这里。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

### 修复

- **扫码登录页反复闪烁，导致根本扫不上**：后台登录态复检会新建标签页跳转登录 URL，
  把用户正在扫的二维码刷掉。现在配置了 `login.auth_cookies` 的站点只读 cookie 与调用
  `login.verify`，不再打开任何页面。
- **扫码途中登录任务自行终止**：站点在扫码后自己跳转（登录页 → 推荐页）会抛
  `Execution context was destroyed`，轮询把它当失败处理，任务约 5 秒即死。
  现在逐轮兜住该异常，cookie 判据优先且完全不碰 DOM。
- **登录态误报「已登录」**：boss 在扫码前就下发 `bst`/`boot` 一类 cookie，
  只看 cookie 会让界面显示已登录、真去搜索时站点回「当前登录状态已失效」。
  新增 `login.verify`，用站点自己的接口确认会话真的有效。
- **`/api/sites/<id>/config` 一律 500**：站点配置对象被塞进自己的 `raw` 形成循环引用，
  JSON 序列化失败。改为返回深拷贝快照，并附带 `path` / `exists` / `yaml` 对齐前端的 YAML 弹窗。
- **队列角标只看历史失败**：`/api/jobs/queue` 原先只返回累计失败数，早已修好的旧问题
  会让红色提示一直赖在界面上。新增按 `scraping.queue_recent_hours`（默认 24 小时）
  统计的近期成功/失败计数，角标只看近期。
- **前端请求没有超时上限**：`api()` 里所有 fetch 都没有硬超时，后端等待 LLM 或浏览器卡住时
  按钮永远转圈。现按端点分级设置超时（改写与 LLM 类 5 分钟、抓取解析类 3 分钟、
  登录态检查 2 分钟、其余 30 秒），超时给出中文提示并指向日志页。
- **「运行参数」表单渲染为空**：`/api/system/settings` 的 `tunable` 只下发范围值，
  而前端按 `分组.字段` 的扁平键渲染，导致整张表单空白且只有英文参数名。
  现在下发 `{kind, min, max, label, help}`，中文名与说明补齐。
- **核对版导出与投递版同名同内容**：溯源信息在核对版里被一起剥掉了。
- **投递版残留事实溯源角标**：投递版现在剥离全部审计与溯源段落，核对版保留。
- **界面四个阻断缺陷**：路由注册顺序、`hidden` 属性被样式覆盖、事实编辑器崩溃、状态徽标语义错误。
- **时区与状态机缺陷**：时间戳统一为带时区的 UTC 存储；`status`（排到哪了）与
  `stage`（正在做什么）彻底分离，不再把「排队中」显示成「执行中」。

### 变更

- **产品更名为「AI 工作助手」**：不再叫「BOSS 助手」，避免与招聘站点 boss直聘混淆。
  Python 包目录 `boss_assistant` → `ai_work_assistant`，命令行
  `boss-assistant` → `ai-work-assistant`，环境变量前缀 `BOSS_ASSISTANT_` →
  `AI_WORK_ASSISTANT_`（含 `BOSS_ASSISTANT_CONFIG` → `AI_WORK_ASSISTANT_CONFIG`）。
  **不向后兼容**：升级后请改一遍 shell 配置里的环境变量名并重装
  `pip install -e .` 以获得新命令；`data/` 下的库、登录态与导出文件不受影响，
  站点标识仍为 `boss` / `51job` / `zhilian`（`ai-work-assistant login boss` 不变）。
- **boss 城市码按官方字典逐条重抄**（400 个城市，来源
  `wapi/zpgeek/common/data/city/site.json`），修正重庆、大连等错码；
  新增锚定测试，防止凭印象再写错。
- **51job 抓取按真实载荷校准**：列表接口字段映射、城市码、详情页均按实际响应核对。
- `boss.login.wait_seconds` 由 180 提升到 300，给手机端确认留足余量。

### 新增

- `scraping.queue_recent_hours` 可调参数（配置文件、示例、界面白名单三处同步）。
- `tests/`：登录态真实校验、站点配置契约、时间戳、浏览器上下文、API 契约等回归用例。

## [0.1.0] - 2026-12

首个公开版本。

### 新增

- **配置驱动的多站点抓取层**：boss直聘 / 前程无忧(51job) / 智联招聘。
  站点差异全部写在 `config/sites/*.yaml`（URL、XHR 字段映射、DOM 兜底、风控标识、城市码），
  新增站点不需要写 Python；Playwright 持久化上下文保存登录态，按站点加锁、跨站点限流。
- **「先查库后抓取」的职位队列**：`SearchRun` 行即队列，命中缓存时间窗直接复用库内数据；
  单站点看门狗超时，失败落下截图与 HTML 现场便于改配置。
- **本地筛选引擎**：关键词、站点、城市、薪资、经验、学历、包含/排除词、排序与分页，
  薪资归一化支持 K / 万 / 日薪 / 年薪。
- **零虚构简历改写**：简历固化为带 id 的事实库；改写结果每条内容必须回指事实 id，
  回指不上或数字查无此数的由本地代码裁剪并计入 `audit`，可选再让模型逐条复核。
- **多格式导出**：Markdown / HTML / docx / PDF，投递版与核对版分开产出。
- **LLM 配置层**：任意 OpenAI 兼容端点 / Anthropic / Ollama，多级兜底链自动降级，
  提示词四个模板可在界面编辑并版本化、一键恢复默认。
- **内置 Web 控制台**：职位搜索、职位库、简历、改写工作台、设置五大标签页；
  所有 `/api/*` 请求留痕且密钥字段自动打码。
- **命令行**：`doctor` / `init` / `serve` / `sites` / `login` / `check` / `search` /
  `jobs` / `resume` / `rewrite` / `rewrites` / `reset`，与界面走同一套代码。
- MIT 许可证、站点适配模板与全套中文文档。
