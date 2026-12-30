"""팀과 단일 에이전트의 실행 기록을 같은 코드로 채점한다.

하는 일
1. 이슈마다 최종 채택된 워커 결과를 고른다(재위임 포함).
2. 근거 일치율, 출처 수, 중복 신호, 근거가 받쳐 주는 "다룬다" 수, 비용과 시간을 낸다.

근거: docs/04-evaluation-plan.md 지표

이력
2026-12-30  eple  처음 작성 — 비교 지표
"""
from app.config import MIN_SOURCES
from app.domain import checks
from app.domain.models import Review, Run, Snapshot, WorkerResult


def _picked(run: Run) -> dict[str, WorkerResult]:
    reviews = {(r.task_id, r.attempt): r for r in run.reviews}
    attempts: dict[str, list] = {}
    for result in run.results:
        review = reviews.get((result.task_id, result.attempt)) or Review(
            task_id=result.task_id, attempt=result.attempt, passed=False)
        attempts.setdefault(result.task_id, []).append((result, review))
    return {task_id: checks.pick_best(pairs)[0] for task_id, pairs in attempts.items()}


def score(run: Run, snapshot: Snapshot) -> dict:
    signals = checks.signal_map(snapshot.signals, run.results)
    picked = _picked(run)
    evidence = [e for r in picked.values() for e in r.evidence]
    domains = [len(checks.source_domains(r.evidence, signals)) for r in picked.values()]

    uses: dict[str, int] = {}
    for result in picked.values():
        for signal_id in {e.signal_id for e in result.evidence if e.signal_id in signals}:
            uses[signal_id] = uses.get(signal_id, 0) + 1

    cover = [c for c in (run.board.cards if run.board else []) if c.original_verdict == "cover"]
    supported = 0
    for card in cover:
        # 카드는 없는 신호 번호를 빼고 만들므로 워커 결과의 근거를 본다.
        found = picked[card.task_id].evidence if card.task_id in picked else []
        if (found and all(checks.quote_ok(e, signals) for e in found)
                and len(checks.source_domains(found, signals)) >= MIN_SOURCES):
            supported += 1

    usage = run.usage
    return {
        "quote_match_rate": sum(checks.quote_ok(e, signals) for e in evidence) / len(evidence) if evidence else None,
        "domains_per_issue": sum(domains) / len(domains) if domains else None,
        "duplicate_signal_rate": sum(n > 1 for n in uses.values()) / len(uses) if uses else None,
        "supported_cover": supported,
        "cover_total": len(cover),
        "issues": len(picked),
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "total_tokens": usage.input_tokens + usage.output_tokens,
        "tool_calls": usage.tool_calls,
        "web_searches": usage.web_searches,
        "elapsed_s": usage.elapsed_s,
        "status": run.status,
    }
