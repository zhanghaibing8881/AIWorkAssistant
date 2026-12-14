"""API 契约测试：用临时数据目录起 TestClient，锁定界面依赖的字段与状态取值。

这里锁定的不是实现细节，而是**前后端契约**：字段名或状态枚举一旦改动，
界面就会显示空白、或把「排队中」渲染成「执行中」，必须由测试拦住。
"""

from __future__ import annotations

from pathlib import Path

import pytest


def _web(name: str) -> str:
    """读界面源文件：前端没有运行时测试，结构性契约只能静态锁定。"""

    return (Path(__file__).resolve().parents[1] / "src" / "boss_assistant" / "web" / name).read_text(encoding="utf-8")


def test_frontend_is_served(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "助手" in resp.text or "boss" in resp.text.lower()


def test_css_honours_the_hidden_attribute() -> None:
    """界面全靠 hidden 控制显隐；一旦某条 display 规则压过 UA 样式，弹窗会常驻挡点击。"""

    css = _web("styles.css")
    assert "[hidden]" in css and "display: none" in css


def test_sidebar_version_badge_exists(client) -> None:
    """app.js 会写 #app-version；节点缺失时 init 抛错，版本号永远不显示。"""

    assert 'id="app-version"' in client.get("/").text


def test_fact_editor_passes_parent_item_to_bullet_block() -> None:
    """真实崩溃：调用点传了单条 bullet，而函数内部按 item.bullets[index] 取值 → TypeError。

    同时成果数组必须挂回 S.profile，否则「+ 增加一条成果」「删除这条」改了个副本，
    界面一刷新就丢。
    """

    js = _web("app.js")
    assert "bulletBlock(section.key, path, item, i)" in js
    assert "bullets[i], i)" not in js
    assert "if (!Array.isArray(item.bullets)) item.bullets = [];" in js
    assert "item.bullets.forEach" in js

    css = (Path(__file__).resolve().parents[1] / "src" / "boss_assistant" / "web" / "styles.css").read_text(encoding="utf-8")
    assert "[hidden]" in css and "display: none" in css


def test_healthz_is_not_shadowed_by_static_mount(client) -> None:
    """根路径挂载静态目录会吃掉后注册的路由；界面启动第一句就是 /healthz，必须 200。"""

    resp = client.get("/healthz")
    assert resp.status_code == 200, resp.text
    assert resp.json().get("ok") is True
    assert resp.json().get("version")


def test_health_reports_dependencies(client) -> None:
    data = client.get("/api/system/health").json()
    assert data.get("ok") is True, data
    assert data.get("version")
    assert "data_dir" in data


def test_tests_do_not_touch_the_real_data_dir(client, tmp_path) -> None:
    """守住隔离底线：测试用的数据目录必须落在临时目录里。"""

    data = client.get("/api/system/health").json()
    assert Path(data["data_dir"]).resolve().is_relative_to(Path(tmp_path).resolve()), data["data_dir"]


def test_stats_shape(client) -> None:
    data = client.get("/api/system/stats").json()
    assert isinstance(data, dict) and data


def test_queue_counts_are_flat_and_separate(client) -> None:
    """排队数与执行数必须分开返回，界面才能区分「排队中」和「执行中」。"""

    data = client.get("/api/jobs/queue").json()
    for key in ("queued", "running", "succeeded", "failed", "skipped"):
        assert isinstance(data.get(key), int), f"/api/jobs/queue 缺少整数字段 {key}：{data}"


def test_runs_separate_status_and_stage(client) -> None:
    allowed_status = {"queued", "running", "succeeded", "failed", "skipped"}
    data = client.get("/api/jobs/runs?limit=50").json()
    for run in data.get("runs") or []:
        assert run["status"] in allowed_status, run
        assert run.get("stage"), run
        assert run.get("stage_label"), run
        if run["status"] == "queued":
            assert run["stage_label"] == "排队中", run
            assert run["queued"] is True, run


def test_sites_endpoint_lists_configured_sites(client) -> None:
    data = client.get("/api/sites").json()
    items = data.get("items") or data.get("sites")
    assert items, "站点列表为空"
    assert {"id", "name"} <= set(items[0])


def test_jobs_endpoint_tolerates_unknown_sort(client) -> None:
    """未知排序值应回落到默认列而不是 500。"""

    resp = client.get("/api/jobs?sort=nonsense&limit=5")
    assert resp.status_code == 200


def test_rewrite_without_resume_fails_with_readable_error(client) -> None:
    resp = client.post("/api/rewrites", json={"job_id": 999999, "jd_text": "x" * 10})
    assert resp.status_code in (400, 404)
    assert resp.json().get("error") or resp.json().get("detail")


def test_api_calls_are_logged(client) -> None:
    """/api/* 必须留痕，这是用户明确要求。"""

    client.get("/api/system/stats")
    data = client.get("/api/system/logs?limit=20").json()
    items = data.get("items") or []
    assert items, "接口日志为空"
    assert any("/api/system/stats" in str(i.get("path")) for i in items)


def test_logs_never_store_api_keys_in_clear(client) -> None:
    secret = "sk-secret-1234567890"
    client.post(
        "/api/llm/providers",
        json={"name": "t", "kind": "openai_compat", "base_url": "https://x/y", "api_key": secret, "model": "m"},
    )
    body = client.get("/api/system/logs?limit=10").text
    assert secret not in body
