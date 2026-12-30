"""테스트가 함께 쓰는 지어낸 신호.

이력
2026-12-30  eple  처음 작성 — 가짜 신호
"""
from app.domain.models import Signal, Snapshot


def sig(i, title, text, domain, kind="article"):
    return Signal(id=f"s{i}", source=domain, kind=kind, title=title, text=text, url=f"https://{domain}/{i}",
                  domain=domain, published_at="2026-12-30T00:00:00+00:00")


SIGNALS = [
    sig(1, "가나 데이터베이스 보안 패치 공개", "가나 DB가 원격 실행 취약점을 고친 패치를 냈다.", "a.example"),
    sig(2, "가나 DB 취약점, 업데이트 권고", "보안 업체는 즉시 업데이트를 권고했다.", "b.example"),
    sig(3, "새 코딩 에이전트 출시", "다라가 새 코딩 에이전트를 무료로 공개했다.", "a.example"),
    sig(5, "Fix", "Today it’s a “new” fix – now.", "c.example"),
    sig(4, "코딩 에이전트", "검색 급상승", "trends.example", "trend"),
]


def snapshot():
    return Snapshot(id="snap-test", created_at="2026-12-30T00:00:00+00:00", field="ai_dev", hours=48,
                    signals=SIGNALS)
