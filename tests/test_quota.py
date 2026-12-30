"""누적 한도 테스트. 임시 파일에만 센다.

이력
2026-12-30  eple  처음 작성 — 한도, 기간, 동시 호출, 사용자 키, 고장
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
import pytest

from app.adapters import feeds, quota, tavily
from app.agents import tools
from app.domain.models import Request
from tests.helpers import SIGNALS

NOW = datetime(2026, 12, 30, 3, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "own-t")
    monkeypatch.setenv("YOUTUBE_API_KEY", "own-y")
    monkeypatch.setattr(quota, "TAVILY_MONTHLY_LIMIT", 3)
    monkeypatch.setattr(quota, "YOUTUBE_DAILY_LIMIT", 2)


def test_limit_and_reset():
    assert [quota.take("tavily", "own-t", NOW) for _ in range(5)] == [True] * 3 + [False] * 2
    assert quota.used("tavily", NOW) == (3, 3)
    assert quota.take("tavily", "own-t", datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert [quota.take("youtube", "own-y", NOW) for _ in range(3)] == [True, True, False]
    assert not quota.take("youtube", "own-y", NOW.replace(hour=7, minute=59))  # 태평양 시간으로 아직 29일
    assert quota.take("youtube", "own-y", NOW.replace(hour=8))


def test_parallel_never_exceeds():
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda _: quota.take("tavily", "own-t", NOW), range(24))) == 3


def test_visitor_key_not_counted_and_key_not_stored():
    assert all(quota.take("tavily", "visitor", NOW) for _ in range(9)) and quota.used("tavily", NOW)[0] == 0
    quota.take("tavily", "own-t", NOW)
    assert b"own-t" not in quota.DB.read_bytes()


def test_broken_store_blocks(tmp_path, monkeypatch):
    broken = tmp_path / "x.db"
    broken.write_bytes(b"not a database" * 100)
    monkeypatch.setattr(quota, "DB", broken)
    assert quota.take("tavily", "own-t", NOW) is False


def test_exhausted_tavily_makes_no_request(monkeypatch):
    monkeypatch.setattr(quota, "TAVILY_MONTHLY_LIMIT", 0)
    monkeypatch.setattr(tavily.httpx, "post", lambda *a, **k: pytest.fail("요청을 보내면 안 됨"))
    web = tools.WebSearch("own-t", 24)
    find = {t.name: t for t in tools.make_tools(SIGNALS, [], web)}["web_search"]
    assert "무료 한도" in find.invoke({"query": "x"})


def test_exhausted_youtube_keeps_rss(monkeypatch):
    monkeypatch.setattr(quota, "YOUTUBE_DAILY_LIMIT", 0)

    def handler(request):
        assert request.url.host != "www.googleapis.com"
        return httpx.Response(404)
    snap = feeds.collect(Request(query="a"), now=NOW, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert any(e.startswith("YouTube: ") and "무료 한도" in e for e in snap.source_errors)
