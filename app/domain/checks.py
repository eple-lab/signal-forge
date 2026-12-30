"""워커 결과를 LLM 없이 점검하고 보드 카드로 옮긴다.

하는 일
1. 근거 문장이 맡은 신호의 원문에 그대로 있는지 본다(공백과 따옴표·줄표 모양 차이만 무시).
2. "다룬다" 판정에는 서로 다른 출처가 둘 이상 있는지 본다. 검색 트렌드와 영상은 관심 신호라 출처로 세지 않는다.
3. 끝까지 통과하지 못한 "다룬다"는 "지켜본다"로 낮추고 이유를 남긴다.
4. 주소는 신호에서 가져온다. LLM이 쓴 주소는 쓰지 않는다.

근거: docs/02-architecture.md 분업 구조의 점검 기준

이력
2026-12-30  eple  처음 작성 — 근거 점검과 카드 조립
2026-12-30  eple  따옴표 모양만 다른 인용을 틀렸다고 하던 오탐 수정, 영상은 출처로 세지 않음
"""
from app.config import MIN_SOURCES
from app.domain.models import Card, CardEvidence, Evidence, Review, Signal, Task, WorkerResult

CHECK_TEXT = {
    "worker_failed": "워커가 결과를 돌려주지 못했습니다",
    "no_evidence": "근거 문장이 없습니다",
    "quote_not_found": "원문에서 찾을 수 없는 근거 문장이 있습니다",
    "few_sources": f"서로 다른 출처가 {MIN_SOURCES}곳보다 적습니다",
}


def signal_map(signals: list[Signal], results: list[WorkerResult]) -> dict[str, Signal]:
    """수집한 신호와 워커가 웹 검색으로 더 찾은 신호를 번호로 찾게 합친다."""
    return {s.id: s for s in [*signals, *(f for r in results for f in r.found)]}


INTEREST_KINDS = {"trend", "video"}
_SHAPES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def squash(text: str) -> str:
    return " ".join(text.translate(_SHAPES).split())


def quote_ok(evidence: Evidence, signals: dict[str, Signal]) -> bool:
    signal = signals.get(evidence.signal_id)
    quote = squash(evidence.quote)
    if signal is None or not quote:
        return False
    return quote in squash(signal.title) or quote in squash(signal.text)


def source_domains(evidence: list[Evidence], signals: dict[str, Signal]) -> set[str]:
    """원문이 확인된 근거의 출처만 센다."""
    return {signals[e.signal_id].domain for e in evidence
            if quote_ok(e, signals) and signals[e.signal_id].kind not in INTEREST_KINDS}


def review_result(result: WorkerResult, signals: dict[str, Signal]) -> Review:
    failed: list[str] = []
    if result.status == "failed":
        failed.append("worker_failed")
    elif not result.evidence:
        failed.append("no_evidence")
    else:
        if not all(quote_ok(e, signals) for e in result.evidence):
            failed.append("quote_not_found")
        if result.verdict == "cover" and len(source_domains(result.evidence, signals)) < MIN_SOURCES:
            failed.append("few_sources")
    return Review(task_id=result.task_id, attempt=result.attempt, passed=not failed, failed_checks=failed)


def build_card(task: Task, result: WorkerResult, review: Review, signals: dict[str, Signal],
               enforce: bool = True) -> Card:
    """enforce=False면 판정을 낮추지 않는다(단일 에이전트의 원래 결과를 보여 줄 때)."""
    evidence = []
    for e in result.evidence:
        s = signals.get(e.signal_id)
        if s is None:
            continue
        evidence.append(CardEvidence(signal_id=e.signal_id, quote=e.quote, title=s.title, url=s.url,
                                     source=s.source, domain=s.domain, published_at=s.published_at,
                                     verified=quote_ok(e, signals)))
    verdict = result.verdict
    if enforce and not review.passed and verdict == "cover":
        verdict = "watch"
    return Card(task_id=task.id, title=task.title, verdict=verdict, original_verdict=result.verdict,
                reason=result.reason, evidence=evidence, not_found=result.not_found,
                warnings=[CHECK_TEXT[c] for c in review.failed_checks])


def pick_best(attempts: list[tuple[WorkerResult, Review]]) -> tuple[WorkerResult, Review]:
    """통과한 가장 최근 결과, 없으면 실패하지 않은 최근 결과, 그것도 없으면 마지막 결과."""
    ordered = sorted(attempts, key=lambda p: p[0].attempt)
    for pair in reversed(ordered):
        if pair[1].passed:
            return pair
    for pair in reversed(ordered):
        if pair[0].status == "ok":
            return pair
    return ordered[-1]
