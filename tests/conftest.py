"""테스트가 개발자의 .env 키로 실제 서비스를 부르지 않게 막는다.

이력
2026-12-30  eple  처음 작성 — 키 비우기
2026-12-30  eple  사용 횟수 파일도 임시로
"""
import pytest

from app.adapters import quota


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch, tmp_path):
    for name in ("OPENAI_API_KEY", "TAVILY_API_KEY", "YOUTUBE_API_KEY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(quota, "DB", tmp_path / "usage.db")  # 실제 사용 횟수를 건드리지 않게
