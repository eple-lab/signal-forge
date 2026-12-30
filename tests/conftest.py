"""테스트가 개발자의 .env 키로 실제 서비스를 부르지 않게 막는다.

이력
2026-12-30  eple  처음 작성 — 키 비우기
"""
import pytest


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY", "YOUTUBE_API_KEY"):
        monkeypatch.setenv(name, "")
