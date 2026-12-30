"""입력 검사와 근거 점검 규칙 테스트.

이력
2026-12-30  eple  처음 작성 — 정상과 일부러 틀린 결과
"""
import pytest
from pydantic import ValidationError

from app.domain.checks import build_card, pick_best, review_result
from app.domain.models import Evidence, Request, Review, SingleOut, Task, WorkerResult
from tests.helpers import SIGNALS

BY_ID = {s.id: s for s in SIGNALS}
Q1 = Evidence(signal_id="s1", quote="원격  실행 취약점을\n고친 패치")
Q2 = Evidence(signal_id="s2", quote="즉시 업데이트를 권고했다.")
Q3 = Evidence(signal_id="s3", quote="새 코딩 에이전트를 무료로 공개했다.")


def res(evidence, verdict="cover", **kw):
    return WorkerResult(task_id="t1", verdict=verdict, evidence=evidence, **kw)


@pytest.mark.parametrize("bad", [
    {"query": ""}, {"query": "   "}, {"query": "가" * 301}, {"query": "a", "field": "x"},
    {"query": "a", "hours": 25}, {"query": "a", "audience": "가" * 51}, {"query": None}, {"query": "a", "x": 1}])
def test_request_rejects(bad):
    with pytest.raises(ValidationError):
        Request(**bad)


def test_request_defaults():
    r = Request(query="  글감 ", audience=" ")
    assert (r.query, r.audience, r.hours) == ("글감", "일반 독자", 48)
    assert len(Request(query="가" * 300).query) == 300


@pytest.mark.parametrize("result,failed", [
    (res([Q1, Q2]), []),
    (res([Q1]), ["few_sources"]),
    (res([Q1, Q3]), ["few_sources"]),  # 신호는 둘이지만 같은 출처
    (res([Q1], "watch"), []),
    (res([Q1, Evidence(signal_id="s4", quote="검색 급상승")]), ["few_sources"]),  # 트렌드는 안 셈
    (res([Evidence(signal_id="s5", quote="it's a \"new\" fix - now")], "watch"), []),  # 따옴표 모양만 다름
    (res([]), ["no_evidence"]),
    (res([Q1, Evidence(signal_id="s2", quote="지어낸 문장")]), ["quote_not_found", "few_sources"]),
    (res([Evidence(signal_id="s99", quote="없음")], "drop"), ["quote_not_found"]),
    (res([Evidence(signal_id="s1", quote="  ")], "drop"), ["quote_not_found"]),
    (res([], status="failed"), ["worker_failed"]),
])
def test_review(result, failed):
    review = review_result(result, BY_ID)
    assert review.failed_checks == failed and review.passed == (not failed)


def test_card_downgrades_and_uses_signal_url():
    task = Task(id="t1", title="제목", instruction="", signal_ids=["s1"])
    r = res([Q1, Evidence(signal_id="s99", quote="x")])
    review = review_result(r, BY_ID)
    card = build_card(task, r, review, BY_ID)
    assert (card.verdict, card.original_verdict) == ("watch", "cover")
    assert [e.url for e in card.evidence] == ["https://a.example/1"] and card.warnings
    assert build_card(task, r, review, BY_ID, enforce=False).verdict == "cover"


def test_pick_best():
    def pair(n, ok, status="ok"):
        return res([], attempt=n, status=status), Review(task_id="t1", attempt=n, passed=ok)
    assert pick_best([pair(1, True), pair(2, False)])[0].attempt == 1
    assert pick_best([pair(1, False), pair(2, False)])[0].attempt == 2
    assert pick_best([pair(1, False), pair(2, False, "failed")])[0].attempt == 1
    assert pick_best([pair(1, False, "failed"), pair(2, False, "failed")])[0].attempt == 2


def test_single_out_moves_misplaced_order_reason():
    issue = {"title": "가", "verdict": "watch", "reason": "나", "evidence": [], "not_found": []}
    out = SingleOut.model_validate_json(__import__("json").dumps({"issues": [issue, {"order_reason": "순서"}]}))
    assert (len(out.issues), out.order_reason) == (1, "순서")
    for bad in ({"issues": [issue]}, {"issues": [{"order_reason": "x", "title": "y"}]}, {"issues": []}):
        with pytest.raises(ValidationError):
            SingleOut.model_validate(bad)
