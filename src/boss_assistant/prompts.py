"""默认提示词模板。

全部可在 Web「提示词」页里改，改完立刻生效；代码里只保留初值，
避免「想调一句话术就得改代码发版」。

模板变量语法：``{{variable}}``，渲染见 :func:`render_prompt`。
"""

from __future__ import annotations

import re
from typing import Any

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")

NO_FABRICATION_RULES = """【不可违反的事实边界】
1. 只能使用「事实库」中已存在的条目，禁止新增、推测、夸大或改写事实本身。
2. 允许的操作只有：挑选、排序、分组、换一种更贴合 JD 的说法、把长句拆成 STAR 结构、
   补全量词的表述形式（如把「3 年」写成「3 年+」需事实库确实写明 3 年，不得自行升级）。
3. 禁止出现事实库中没有的：公司名、项目名、时间、职级、人数、金额、百分比、技术栈、
   证书、学历、语言等级、工具名。
4. 数字必须原样引用事实库里的数字；事实库没有数字时，不要为了「显得专业」而造数字，
   改为如实描述或留空。
5. 每个 bullet 必须给出支撑它的 fact_refs；找不到支撑的 bullet 一律不要写。
6. JD 要求而你确实没有对应事实的，写进 gaps（缺口），不要写进简历正文。
"""

EXTRACT_SYSTEM = """你是简历结构化助手。把用户提供的简历原文转换为 JSON 事实库。
要求：
1. 忠实抽取，不美化、不补全、不推断原文没有的信息。
2. 每条事实都要独立、可读；时间用 YYYY-MM，未知留空字符串。
3. 量化信息（人数、金额、百分比、耗时、量级）必须单独保留在 metrics 中，便于后续引用。
4. 原文分点的内容拆成 bullets 数组，一条一个元素，保持原意与原数字。
5. 严格只输出 JSON，不要 markdown 代码块以外的解释。
"""

EXTRACT_USER = """请把下面简历原文转换为 JSON。

输出结构（字段缺失就用空串/空数组，不要省略外层字段）：
{
  "basic": {"name":"","phone":"","email":"","city":"","years_experience":"","intent_position":"","intent_city":"","homepage":""},
  "summary": {"text":""},
  "skills": [{"id":"skill-1","name":"","level":"","years":"","evidence":""}],
  "experiences": [{"id":"exp-1","company":"","title":"","start":"","end":"","city":"",
                   "description":"","bullets":[{"id":"exp-1.b1","text":"","metrics":[]}],
                   "tech_stack":[]}],
  "projects": [{"id":"proj-1","name":"","role":"","start":"","end":"","description":"",
                "bullets":[{"id":"proj-1.b1","text":"","metrics":[]}],"tech_stack":[]}],
  "education": [{"id":"edu-1","school":"","degree":"","major":"","start":"","end":"","notes":""}],
  "certificates": [{"id":"cert-1","name":"","year":""}],
  "awards": [{"id":"award-1","name":"","year":""}],
  "others": [{"id":"other-1","label":"","text":""}]
}

id 规则：skill-N / exp-N / exp-N.bM / proj-N / proj-N.bM / edu-N / cert-N / award-N / other-N，必须唯一且稳定。

简历原文：
<<<
{{resume_text}}
>>>
"""

JD_SYSTEM = """你是招聘 JD 分析助手。把职位描述拆解成可核对的要求清单，用于后续与候选人事实库做匹配。
要求：
1. requirement 用一句可判断满足与否的话表述。
2. category 取值：hard_skill / soft_skill / domain / tool / education / experience / nice_to_have。
3. weight：核心必备=3，重要=2，加分项=1。
4. keywords 给出中英文可能的同义写法（用于在事实库里检索），但不要臆造 JD 里没有的技术。
5. 严格只输出 JSON。
"""

JD_USER = """岗位名称：{{job_title}}
公司：{{company}}
城市：{{city}}
薪资：{{salary_text}}

职位描述原文：
<<<
{{jd_text}}
>>>

输出 JSON：
{
  "position_summary": "",
  "seniority": "",
  "requirements": [
    {"id":"r1","requirement":"","category":"hard_skill","weight":3,"keywords":[]}
  ],
  "company_signals": [],
  "screening_risks": []
}
"""

REWRITE_SYSTEM = (
    "你是资深简历顾问。目标：让一份**真实**的简历更贴合目标 JD。\n"
    "你的手法只有四种：换序、取舍、重述、把已有事实组织成 JD 使用的语言。\n"
    + NO_FABRICATION_RULES
    + """
输出规范：
1. 严格只输出 JSON，结构与给定 schema 完全一致。
2. 每个 bullet 带 fact_refs（数组），值必须是事实库里出现过的 id；一条 bullet 可以有多个。
3. 无法用事实支撑的表述，宁可不写。
4. gaps 面向用户本人（“建议你补充/确认……”），不是简历正文。
5. 关键词对齐要自然，不要为了堆词把句子写成读不通的关键词串。
"""
)

REWRITE_USER = """【目标岗位】
{{job_block}}

【JD 拆解出的要求】
{{requirements_json}}

【候选人事实库（唯一可用信息源）】
{{facts_json}}

【输出偏好】
目标语言：{{language}}
篇幅：{{length_hint}}
强调方向（按重要度）：{{emphasis}}

请输出 JSON：
{
  "headline": "一句话定位（只能用事实库信息）",
  "summary": {"text":"","fact_refs":[]},
  "skills": [{"group":"","items":[{"name":"","note":"","fact_refs":[]}]}],
  "experiences": [{
      "company":"","title":"","start":"","end":"","subtitle":"",
      "bullets":[{"text":"","fact_refs":[]}],
      "keywords":[],
      "dropped":[],
      "dropped_reason":""
  }],
  "projects": [{"name":"","role":"","start":"","end":"","bullets":[{"text":"","fact_refs":[]}]}],
  "education": [{"school":"","degree":"","major":"","start":"","end":""}],
  "certificates": [{"name":"","year":"","fact_refs":[]}],
  "keywords": [],
  "match_notes": [],
  "gaps": [{"requirement":"","why":"","how_to_fill":""}]
}

注意：experiences 里 company/title/start/end 必须与事实库逐字一致，你只能改 bullets 的组织与措辞。
"""

CHECK_SYSTEM = """你是简历合规审查员，负责拦截虚构。
给定「事实库」和「改写后的若干 bullet」，逐条判断该 bullet 是否完全被其引用的事实覆盖。
判定标准：出现事实库中不存在的实体、数字、时间、职级、技术或成果 → unsupported。
只输出 JSON：{"results":[{"index":0,"verdict":"supported|partial|unsupported","reason":"","missing":""}]}
"""

CHECK_USER = """【事实库】
{{facts_json}}

【待审 bullet】
{{bullets_json}}
"""

DEFAULTS: list[dict[str, Any]] = [
    {
        "key": "resume_extract",
        "name": "简历结构化提取",
        "description": "上传简历后，把原文转成带 fact id 的结构化事实库。",
        "system": EXTRACT_SYSTEM,
        "user": EXTRACT_USER,
        "variables": ["resume_text"],
    },
    {
        "key": "jd_analyze",
        "name": "JD 要求拆解",
        "description": "把职位描述拆成可核对、带权重的要求清单。",
        "system": JD_SYSTEM,
        "user": JD_USER,
        "variables": ["job_title", "company", "city", "salary_text", "jd_text"],
    },
    {
        "key": "resume_rewrite",
        "name": "简历定向改写",
        "description": "只用事实库里的内容，让简历贴合 JD；每个 bullet 必须引用 fact_refs。",
        "system": REWRITE_SYSTEM,
        "user": REWRITE_USER,
        "variables": ["job_block", "requirements_json", "facts_json", "language", "length_hint", "emphasis"],
    },
    {
        "key": "fact_check",
        "name": "虚构拦截复核",
        "description": "对改写结果逐条复核是否被所引事实覆盖。",
        "system": CHECK_SYSTEM,
        "user": CHECK_USER,
        "variables": ["facts_json", "bullets_json"],
    },
]


def render_prompt(template: str, variables: dict[str, Any]) -> str:
    """只替换已知变量，保留其它花括号（JSON schema 里大量存在）。"""

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in variables:
            value = variables[name]
            if isinstance(value, str):
                return value
            import json

            return json.dumps(value, ensure_ascii=False, indent=2)
        return match.group(0)

    return _VAR_RE.sub(_sub, template)


def default_template(key: str) -> dict[str, Any] | None:
    for item in DEFAULTS:
        if item["key"] == key:
            return item
    return None
