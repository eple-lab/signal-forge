"""서버의 상태 코드, 한도, 입력 방어, 비밀값 노출을 확인한다. 팀 실행은 가짜를 넣는다.

근거: docs/05-security-and-cost.md 공개 전 확인

이력
2026-12-30  eple  처음 작성 — 웹 테스트
"""
import logging
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.models import Run, Task, Trace, WorkerResult
from app.web.server import STATIC_DIR, create_app

FIXTURES = Path(__file__).parent / "fixtures"
KEY = "sk-test-SECRET-0123456789"
TAVILY_KEY = "tvly-test-SECRET-9876543210"
USER_KEY = "sk-user-FAKE-abcdefghij1234567890"
USER_TAVILY = "tvly-user-FAKE-zyxwvutsrq0987654321"


def settings(key=KEY, daily=10):
    return lambda: Settings(openai_api_key=key, coordinator_model="m", worker_model="m",
                            demo_daily_runs=daily, tavily_api_key=TAVILY_KEY)


def ok_runner(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
    run = Run(id="team-own-id", request=request, status="running", stage="work")
    on_update(run)
    return run.model_copy(update={"status": "done"})


class Clock:
    def __init__(self):
        self.seconds = 0.0
        self.now_value = datetime(2026, 12, 30, 23, 0, tzinfo=timezone.utc)

    def mono(self):
        return self.seconds

    def now(self):
        return self.now_value


def make(tmp_path, runner=ok_runner, clock=None, **kw):
    clock = clock or Clock()
    kw.setdefault("settings_fn", settings())
    app = create_app(runner=runner, examples_dir=kw.pop("examples_dir", tmp_path), clock=clock.mono,
                     now_fn=clock.now, **kw)
    return TestClient(app), app.state.jobs


def start(client, query="이번 주 글감", **headers):
    return client.post("/api/runs", json={"query": query}, headers=headers)


def remaining(client):
    return client.get("/api/status").json()["remaining_today"]


def test_basic_pages_and_headers(tmp_path):
    client, _ = make(tmp_path)
    assert client.get("/healthz").json() == {"status": "ok"}
    for path in ["/", "/static/app.js", "/static/style.css", "/api/status", "/api/runs/x", "/nope"]:
        response = client.get(path)
        assert "default-src 'self'" in response.headers["content-security-policy"], path
        assert "unsafe" not in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        if path.startswith("/api/"):
            assert response.headers["cache-control"] == "no-store"
    assert start(client).headers["cache-control"] == "no-store"
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(path).status_code == 404


def test_run_flow(tmp_path):
    client, jobs = make(tmp_path)
    assert client.get("/api/status").json() == {"server_key": True, "remaining_today": 10, "busy": False}
    response = start(client)
    assert response.status_code == 202
    run_id = response.json()["id"]
    jobs.wait()
    run = client.get(f"/api/runs/{run_id}").json()
    assert (run["id"], run["status"], run["stage"]) == (run_id, "done", "done")
    assert client.get("/api/status").json() == {"server_key": True, "remaining_today": 9, "busy": False}
    assert client.get("/api/runs/unknown").status_code == 404


def test_no_key_anywhere_is_400(tmp_path):
    client, _ = make(tmp_path, settings_fn=settings(key=""))
    response = start(client)
    assert response.status_code == 400 and "API 키를 입력해 주세요" in response.json()["error"]
    assert client.get("/api/status").json()["server_key"] is False


def test_concurrent_requests_only_one_accepted(tmp_path):
    release = threading.Event()

    def slow(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        release.wait(5)
        return ok_runner(request, on_update=on_update)

    client, jobs = make(tmp_path, runner=slow, trust_proxy=True)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: start(client, **{"x-forwarded-for": f"10.0.0.{i}"}).status_code, range(8)))
    assert sorted(codes) == [202] + [429] * 7
    assert client.get("/api/status").json() == {"server_key": True, "remaining_today": 9, "busy": True}
    assert start(client, **{"x-openai-key": USER_KEY, "x-forwarded-for": "10.0.1.1"}).status_code == 429
    release.set()
    jobs.wait()


@pytest.mark.parametrize("headers", [{}, {"x-openai-key": USER_KEY}])
def test_client_cooldown(tmp_path, headers):
    clock = Clock()
    client, jobs = make(tmp_path, clock=clock)
    assert start(client, **headers).status_code == 202
    jobs.wait()
    clock.seconds = 59
    assert start(client, **headers).status_code == 429
    clock.seconds = 60
    assert start(client, **headers).status_code == 202
    jobs.wait()


def test_forwarded_for_cannot_bypass_cooldown(tmp_path):
    client, jobs = make(tmp_path, trust_proxy=True)
    assert start(client, **{"x-forwarded-for": "1.1.1.1, 9.9.9.9"}).status_code == 202
    jobs.wait()
    assert start(client, **{"x-forwarded-for": "2.2.2.2, 9.9.9.9"}).status_code == 429
    direct, jobs = make(tmp_path, trust_proxy=False)
    assert start(direct, **{"x-forwarded-for": "1.1.1.1"}).status_code == 202
    jobs.wait()
    assert start(direct, **{"x-forwarded-for": "2.2.2.2"}).status_code == 429
    assert all("testclient" not in k for k in jobs._last_by_client)


def test_daily_limit_counts_only_server_key_and_resets_on_utc_date(tmp_path):
    clock = Clock()
    client, jobs = make(tmp_path, clock=clock, settings_fn=settings(daily=2))
    for i in range(2):
        clock.seconds = i * 100
        assert start(client).status_code == 202
        jobs.wait()
    clock.seconds = 300
    assert start(client).status_code == 429
    assert remaining(client) == 0
    assert start(client, **{"x-openai-key": USER_KEY}).status_code == 202
    jobs.wait()
    assert remaining(client) == 0
    clock.seconds = 400
    clock.now_value += timedelta(hours=2)
    assert start(client).status_code == 202
    jobs.wait()
    assert remaining(client) == 1


def test_keeps_only_20_runs(tmp_path):
    clock = Clock()
    client, jobs = make(tmp_path, clock=clock, settings_fn=settings(daily=100))
    ids = []
    for i in range(21):
        clock.seconds = i * 100
        ids.append(start(client).json()["id"])
        jobs.wait()
    assert client.get(f"/api/runs/{ids[0]}").status_code == 404
    assert client.get(f"/api/runs/{ids[1]}").status_code == 200


@pytest.mark.parametrize("server_key", [KEY, ""])
def test_user_keys_reach_runner_and_are_never_stored(tmp_path, caplog, server_key):
    received = []

    def leaky(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        received.append((api_key, tavily_key))
        both = f"{api_key} {tavily_key}"
        run = Run(id="x", request=request, status="running", source_errors=[both], quarantined=[{api_key: tavily_key}],
                  results=[WorkerResult(task_id="t1", reason=both,
                                        trace=Trace(error=both, tool_calls=[{"input": both}]))])
        on_update(run)
        return run.model_copy(update={"status": "failed", "error": f"401 {both}"})

    caplog.set_level(logging.DEBUG)
    client, jobs = make(tmp_path, runner=leaky, settings_fn=settings(key=server_key))
    response = start(client, **{"x-openai-key": USER_KEY, "x-tavily-key": USER_TAVILY})
    assert response.status_code == 202
    jobs.wait()
    run_id = response.json()["id"]
    assert received == [(USER_KEY, USER_TAVILY)]
    stored = jobs.get(run_id)
    assert stored.status == "failed"
    texts = [stored.model_dump_json(), caplog.text]
    for r in [response, client.get(f"/api/runs/{run_id}"), client.get("/api/status"), client.get("/api/examples")]:
        texts += [r.text, str(r.headers)]
    for text in texts:
        assert USER_KEY not in text and USER_TAVILY not in text
    assert remaining(client) == 10


def test_server_key_run_passes_no_key_to_runner(tmp_path):
    received = []

    def spy(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        received.append((api_key, tavily_key))
        return ok_runner(request, on_update=on_update)

    client, jobs = make(tmp_path, runner=spy)
    assert start(client).status_code == 202
    jobs.wait()
    assert received == [(None, None)]


@pytest.mark.parametrize("bad", ["short", "x" * 19, "x" * 301, "sk-has space-0123456789012345",
                                 "sk-tab\t0123456789012345678", "sk-é0123456789012345678"])
@pytest.mark.parametrize("header", ["x-openai-key", "x-tavily-key", "x-youtube-key"])
def test_bad_key_is_400_and_not_echoed(tmp_path, caplog, bad, header):
    client, _ = make(tmp_path)
    response = client.post("/api/runs", json={"query": "q"}, headers={header: bad.encode("latin-1")})
    assert response.status_code == 400
    assert bad not in response.text and bad not in caplog.text
    assert client.get("/api/status").json()["busy"] is False


def test_key_in_body_is_rejected(tmp_path):
    client, _ = make(tmp_path)
    response = client.post("/api/runs", json={"query": "q", "api_key": USER_KEY})
    assert response.status_code == 400 and USER_KEY not in response.text


def test_runner_exception_hides_internal_message(tmp_path, caplog):
    def boom(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        on_update(Run(id="x", request=request, status="running", stage="work",
                      tasks=[Task(id="t1", title="a", instruction="b", signal_ids=[])],
                      results=[WorkerResult(task_id="t1", trace=Trace(error="C:\\secret\\path"))]))
        raise RuntimeError(f"INTERNAL {api_key} {KEY} C:\\secret\\path")

    client, jobs = make(tmp_path, runner=boom)
    run_id = start(client, **{"x-openai-key": USER_KEY}).json()["id"]
    jobs.wait()
    response = client.get(f"/api/runs/{run_id}")
    assert response.json()["status"] == "failed"
    assert response.json()["stage"] == "work"
    assert response.json()["error"]
    for leak in ["INTERNAL", KEY, USER_KEY, "secret"]:
        assert leak not in response.text
        assert leak not in caplog.text
    assert client.get("/api/status").json()["busy"] is False


def test_server_keys_never_in_responses(tmp_path):
    def leaky(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        return Run(id="x", request=request, status="done", source_errors=[f"{KEY} {TAVILY_KEY}"])

    saved = Run(id="s", request={"query": "q"}, error=KEY, status="done")
    (tmp_path / "leak.json").write_text(saved.model_dump_json(), encoding="utf-8")
    client, jobs = make(tmp_path, runner=leaky)
    run_id = start(client).json()["id"]
    jobs.wait()
    for path in ["/", "/static/app.js", "/api/status", "/api/examples", "/api/examples/leak",
                 f"/api/runs/{run_id}", "/healthz"]:
        text = client.get(path).text
        assert KEY not in text and TAVILY_KEY not in text, path


@pytest.mark.parametrize("body", [
    {}, {"query": ""}, {"query": "   "}, {"query": "가" * 301}, {"query": 1}, {"query": None},
    {"query": "q", "field": "x"}, {"query": "q", "hours": 12}, {"query": "q", "audience": "a" * 51},
    {"query": "q", "extra": 1}, [], "text",
])
def test_bad_input_is_400_in_korean(tmp_path, body):
    client, _ = make(tmp_path)
    response = client.post("/api/runs", json=body)
    assert response.status_code == 400
    assert any("가" <= ch <= "힣" for ch in response.json()["error"])
    assert remaining(client) == 10


@pytest.mark.parametrize("raw", [b"", b"{", b"\xff\xfe", b"[" * 5000, b'{"query":"\\ud800"}',
                                 b'{"query":"' + b"a" * 11000 + b'"}'])
def test_broken_or_huge_body_is_400(tmp_path, raw):
    client, _ = make(tmp_path)
    response = client.post("/api/runs", content=raw, headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_chunked_body_over_limit_and_wrong_content_type(tmp_path):
    client, _ = make(tmp_path)
    chunks = (b" " * 1000 for _ in range(12))
    response = client.post("/api/runs", content=chunks, headers={"content-type": "application/json"})
    assert response.status_code == 400 and "10KB" in response.json()["error"]
    response = client.post("/api/runs", content=b'{"query":"q"}', headers={"content-type": "text/plain"})
    assert response.status_code == 400


def test_special_characters_round_trip(tmp_path):
    client, jobs = make(tmp_path)
    query = "<img src=x onerror=alert(1)> \"'; DROP TABLE -- 😀 " + "가" * 200
    run_id = start(client, query).json()["id"]
    jobs.wait()
    assert client.get(f"/api/runs/{run_id}").json()["request"]["query"] == query


def test_examples_list_detail_and_broken_files(tmp_path):
    shutil.copy(FIXTURES / "run_demo.json", tmp_path / "demo.json")
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "wrong.json").write_text('{"id": 1}', encoding="utf-8")
    client, _ = make(tmp_path)
    items = client.get("/api/examples").json()
    assert [(i["id"], i["issues"], i["status"]) for i in items] == [("demo", 3, "done")]
    assert set(items[0]) == {"id", "query", "field", "hours", "audience", "mode", "status", "created_at", "issues"}
    assert client.get("/api/examples/demo").json()["id"] == "demo"
    assert client.get("/api/examples/broken").status_code == 404


def test_missing_examples_folder(tmp_path):
    client, _ = make(tmp_path, examples_dir=tmp_path / "none")
    assert client.get("/api/examples").json() == []
    assert client.get("/api/examples/x").status_code == 404


def test_path_traversal(tmp_path):
    folder = tmp_path / "examples"
    folder.mkdir()
    shutil.copy(FIXTURES / "run_demo.json", tmp_path / "outside.json")
    client, _ = make(tmp_path, examples_dir=folder)
    for path in ["/api/examples/..%2Foutside", "/api/examples/..%5Coutside", "/api/examples/%2E%2E%2Foutside",
                 "/api/examples/outside", "/static/..%2Fserver.py", "/static/..%5Cserver.py",
                 "/static/%2e%2e/%2e%2e/config.py"]:
        assert client.get(path).status_code == 404, path


def test_demo_fixture_has_the_cases_the_screen_needs():
    run = Run.model_validate_json((FIXTURES / "run_demo.json").read_text(encoding="utf-8"))
    assert len(run.board.cards) == 3
    assert any(r.attempt == 2 for r in run.results)
    assert any(c.original_verdict != c.verdict for c in run.board.cards)
    assert sum(not e.verified for c in run.board.cards for e in c.evidence) == 1
    spans = [(r.trace.started_at, r.trace.ended_at) for r in run.results]
    assert spans[1][0] < spans[0][1]
    assert all(e.url.split("/")[2].endswith("example.com") for c in run.board.cards for e in c.evidence)


def test_static_files_do_not_use_html_injection_or_storage():
    files = list(STATIC_DIR.iterdir())
    assert {f.name for f in files} == {"index.html", "app.js", "style.css"}
    for path in files:
        text = path.read_text(encoding="utf-8")
        for banned in ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                       "localStorage", "sessionStorage", "document.cookie", "indexedDB"]:
            assert banned not in text, (path.name, banned)
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html and "style=" not in html
    for field_id in ["key", "tavily", "youtube"]:
        key_input = next(line for line in html.splitlines() if f'id="{field_id}"' in line)
        assert 'type="password"' in key_input and 'autocomplete="off"' in key_input and "name=" not in key_input


def test_deployed_server_ignores_own_keys(monkeypatch):
    from app.config import get_settings
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY", "YOUTUBE_API_KEY"):
        monkeypatch.setenv(name, "server-secret-key-000000")
    assert get_settings().openai_api_key and get_settings().youtube_api_key
    monkeypatch.setenv("RENDER", "true")
    s = get_settings()
    assert (s.openai_api_key, s.tavily_api_key, s.youtube_api_key) == ("", "", "")


def test_youtube_key_reaches_runner_and_never_leaks(tmp_path, monkeypatch):
    from app.web.server import create_app as make
    user = "AIza-user-FAKE-youtube-000"
    got = []

    def runner(request, snapshot=None, on_update=None, api_key=None, tavily_key=None, youtube_key=None):
        got.append(youtube_key)
        return Run(id="x", request=request, status="done", source_errors=[f"x {youtube_key}"])
    app = make(runner=runner, examples_dir=tmp_path)
    c = TestClient(app)
    r = c.post("/api/runs", json={"query": "a"}, headers={"x-openai-key": "k" * 30, "x-youtube-key": user})
    app.state.jobs.wait()
    assert r.status_code == 202 and got == [user]
    assert user not in c.get("/api/runs/" + r.json()["id"]).text


def test_cooldown_uses_cloudflare_address_behind_proxy(tmp_path):
    def runner(request, **kw):
        return Run(id="x", request=request, status="done")
    app = create_app(runner=runner, examples_dir=tmp_path, trust_proxy=True)
    c = TestClient(app)

    def go(ip, hop):
        r = c.post("/api/runs", json={"query": "a"}, headers={
            "x-openai-key": "k" * 30, "cf-connecting-ip": ip, "x-forwarded-for": f"{ip}, {hop}"})
        app.state.jobs.wait()
        return r.status_code
    assert [go("203.0.113.1", "10.0.0.1"), go("203.0.113.1", "10.0.0.2"), go("203.0.113.9", "10.0.0.2")] == [202, 429, 202]
