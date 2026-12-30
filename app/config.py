"""환경변수와 코드로 막는 상한을 한곳에 모은다.

하는 일
1. .env와 환경변수에서 키와 모델 이름을 읽는다. 키 값은 출력하지 않는다.
2. 이슈 수, 도구 호출, 재위임, 토큰, 데모 실행 상한을 정한다.

근거: docs/02-architecture.md 상한과 이유, docs/05-security-and-cost.md 비용 한도

이력
2026-12-30  eple  처음 작성 — 설정과 상한
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

MAX_ISSUES = 5
WORKER_TOOL_CALLS = 4
WORKER_WEB_SEARCHES = 2
MAX_REDELEGATIONS = 1
MAX_TEAM_TOOL_CALLS = MAX_ISSUES * WORKER_TOOL_CALLS * (1 + MAX_REDELEGATIONS)
WORKER_TIMEOUT_S = 90
RUN_TOKEN_LIMIT = 150_000
RECURSION_LIMIT = 25
MIN_SOURCES = 2
MAX_SIGNALS = 80
SIGNAL_TEXT_CHARS = 300


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    coordinator_model: str
    worker_model: str
    demo_daily_runs: int
    tavily_api_key: str = ""
    youtube_api_key: str = ""


def get_settings() -> Settings:
    """부를 때마다 환경변수를 다시 읽는다(테스트에서 바꾸기 쉽게)."""
    try:
        daily = max(0, int(os.getenv("DEMO_DAILY_RUNS") or 10))
    except ValueError:
        daily = 10
    return Settings(
        openai_api_key=(os.getenv("OPENAI_API_KEY") or "").strip(),
        coordinator_model=os.getenv("COORDINATOR_MODEL") or "gpt-5.6-luna",
        worker_model=os.getenv("WORKER_MODEL") or "gpt-5.6-luna",
        demo_daily_runs=daily,
        youtube_api_key=(os.getenv("YOUTUBE_API_KEY") or "").strip(),
        tavily_api_key=(os.getenv("TAVILY_API_KEY") or "").strip(),
    )
