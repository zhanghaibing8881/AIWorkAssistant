"""pytest 公共夹具：把 src 加入导入路径，并提供内存数据库会话。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """隔离数据目录起 TestClient：测试绝不碰用户真实的 data/。"""

    settings = tmp_path / "settings.yaml"
    settings.write_text(
        "\n".join(
            [
                "paths:",
                f"  data_dir: {tmp_path.as_posix()}/data",
                "server:",
                "  host: 127.0.0.1",
                "  port: 8123",
                "scraping:",
                "  enabled: false",
                "logging:",
                "  api_log: true",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_WORK_ASSISTANT_CONFIG", str(settings))

    from ai_work_assistant.config import get_config
    from ai_work_assistant.db import dispose

    dispose()
    get_config(reload=True)

    from fastapi.testclient import TestClient

    from ai_work_assistant.api.app import create_app

    with TestClient(create_app()) as c:
        yield c

    dispose()
    monkeypatch.delenv("AI_WORK_ASSISTANT_CONFIG", raising=False)
    get_config(reload=True)


@pytest.fixture()
def profile_raw() -> dict:
    """一份「有 id / 无 id 混合」的最小事实库，覆盖 ensure_ids 的两条分支。"""

    return {
        "basic": {"name": "张三", "phone": "13800000000", "email": "z@x.com", "city": "杭州", "years_experience": "5"},
        "summary": {"text": "5 年后端开发经验"},
        "skills": [{"name": "Python"}, {"id": "skill-9", "name": "Kubernetes"}],
        "experiences": [
            {
                "company": "A公司",
                "title": "后端工程师",
                "start": "2020-01",
                "end": "2024-06",
                "bullets": [{"text": "负责订单系统，QPS 提升 3 倍"}, {"id": "exp-1.b9", "text": "带 4 人小组"}],
                "tech_stack": ["Python", "MySQL"],
            }
        ],
        "projects": [{"name": "对账平台", "bullets": [{"text": "日均处理 200 万单"}]}],
        "education": [{"school": "某大学", "degree": "本科", "major": "计算机"}],
        "certificates": [{"name": "系统架构设计师", "year": "2023"}],
    }


@pytest.fixture()
def profile(profile_raw):
    from ai_work_assistant.resume.parse import ensure_ids

    return ensure_ids(profile_raw)


@pytest.fixture()
def facts(profile):
    from ai_work_assistant.resume.models import fact_index

    return fact_index(profile)
