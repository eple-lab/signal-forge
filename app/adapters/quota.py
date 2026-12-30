"""로컬 .env 키의 누적 사용 횟수를 세어 무료 한도 안에서 멈춘다.

하는 일
1. 부르기 전에 한 번을 먼저 센다. 실패한 호출도 센다(적게 세는 것보다 안전하다).
2. 횟수를 로컬 파일에 두어 서버를 다시 켜도, 비교 스크립트와 같이 돌려도 이어서 센다.
3. 사용자가 화면에 넣은 키는 세지 않는다. 그 키의 한도는 주인의 것이다.
4. 횟수를 읽거나 쓰지 못하면 막는다. 키 값은 저장하지 않는다.

근거: docs/decisions/0011-local-free-quota.md

이력
2026-12-30  eple  처음 작성 — 유튜브 하루, Tavily 한 달 한도
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from app.config import ROOT, TAVILY_MONTHLY_LIMIT, YOUTUBE_DAILY_LIMIT, get_settings

DB = ROOT / "data" / "local-usage.db"


def _rule(name: str, now: datetime) -> tuple[str, int]:
    if name == "youtube":
        # 유튜브 한도는 태평양 시간 자정에 풀린다. 서머타임 때는 한 시간 늦게 풀리는 셈이라 안전한 쪽이다.
        return (now - timedelta(hours=8)).strftime("%Y-%m-%d"), YOUTUBE_DAILY_LIMIT
    return now.strftime("%Y-%m"), TAVILY_MONTHLY_LIMIT


def _own_key(name: str) -> str:
    settings = get_settings()
    return settings.youtube_api_key if name == "youtube" else settings.tavily_api_key


def take(name: str, api_key: str, now: datetime | None = None) -> bool:
    """한 번 써도 되면 세고 True, 한도에 닿았으면 False."""
    if not api_key or api_key != _own_key(name):
        return True
    period, limit = _rule(name, now or datetime.now(timezone.utc))
    try:
        DB.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB, timeout=10, isolation_level=None)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS usage (name TEXT, period TEXT, count INTEGER, PRIMARY KEY (name, period))")
            db.execute("BEGIN IMMEDIATE")  # 여러 워커와 프로세스가 동시에 세도 한도를 넘지 않게 한다
            row = db.execute("SELECT count FROM usage WHERE name=? AND period=?", (name, period)).fetchone()
            used = row[0] if row else 0
            if used < limit:
                db.execute("INSERT OR REPLACE INTO usage VALUES (?,?,?)", (name, period, used + 1))
            db.execute("COMMIT")
            return used < limit
    except (sqlite3.Error, OSError):
        return False


def used(name: str, now: datetime | None = None) -> tuple[int, int]:
    """(이번 기간에 쓴 횟수, 한도)"""
    period, limit = _rule(name, now or datetime.now(timezone.utc))
    if not DB.is_file():
        return 0, limit
    with closing(sqlite3.connect(DB, timeout=10)) as db:
        row = db.execute("SELECT count FROM usage WHERE name=? AND period=?", (name, period)).fetchone()
    return (row[0] if row else 0), limit


if __name__ == "__main__":
    for service, label in (("youtube", "유튜브 검색(오늘)"), ("tavily", "Tavily 검색(이번 달)")):
        count, cap = used(service)
        print(f"{label}: {count} / {cap}")
