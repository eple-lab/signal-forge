"""비교 지표, 단일 에이전트의 도구 예산, 비교 실행을 모델과 네트워크 없이 확인한다.

이력
2026-12-30  eple  처음 작성 — 비교 테스트
"""
import json
import sys
from types import ModuleType

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from app.agents import baseline
from app.domain import checks
from app.domain.models import Board, Evidence, Request, Run, Task, Usage, WorkerResult
from eval import compare as cmp
from eval.metrics import score
from tests.helpers import snapshot

SNAP = snapshot()
REQ = Request(query="개발 블로그 글감")
GOOD1 = Evidence(signal_id="s1", quote="원격 실행 취약점을 고친 패치")
GOOD2 = Evidence(signal_id="s2", quote="즉시 업데이트를 권고했다")


def make_run(results, mode="team", **usage):
    signals = {s.id: s for s in SNAP.signals}
    run = Run(id=f"{mode}-x", mode=mode, status="done", request=REQ, usage=Usage(**usage))
    run.results = results
    run.reviews = [checks.review_result(r, signals) for r in results]
    cards = []
    for task_id in dict.fromkeys(r.task_id for r in results):
        result, review = checks.pick_best([p for p in zip(run.results, run.reviews) if p[0].task_id == task_id])
        task = Task(id=task_id, title=task_id, instruction="", signal_ids=[])
        cards.append(checks.build_card(task, result, review, signals))
    run.board = Board(cards=cards)
    return run


def test_score_matches_hand_calculation():
    run = make_run([
        # t1: 처음은 지어낸 문장, 재위임 결과가 채택된다
        WorkerResult(task_id="t1", verdict="cover", evidence=[Evidence(signal_id="s1", quote="지어낸 문장")]),
        WorkerResult(task_id="t1", attempt=2, verdict="cover", evidence=[GOOD1, GOOD2]),
        # t2: 없는 신호 번호 1개 + s1 중복 사용
        WorkerResult(task_id="t2", verdict="cover", evidence=[GOOD1, Evidence(signal_id="s99", quote="x")]),
        # t3: 근거 0개
        WorkerResult(task_id="t3", verdict="drop"),
    ], input_tokens=10, output_tokens=5, tool_calls=3, elapsed_s=1.5)
    m = score(run, SNAP)
    assert m["quote_match_rate"] == 3 / 4
    assert m["domains_per_issue"] == (2 + 1 + 0) / 3
    assert m["duplicate_signal_rate"] == 1 / 2
    assert (m["supported_cover"], m["cover_total"], m["issues"]) == (1, 2, 3)
    assert (m["total_tokens"], m["tool_calls"], m["elapsed_s"], m["status"]) == (15, 3, 1.5, "done")


def test_score_without_evidence_is_not_applicable():
    m = score(make_run([WorkerResult(task_id="t1")]), SNAP)
    assert m["quote_match_rate"] is None and m["duplicate_signal_rate"] is None
    empty = score(Run(id="e", request=REQ), SNAP)
    assert empty["domains_per_issue"] is None and empty["issues"] == 0


class FakeModel(BaseChatModel):
    """rounds번 도구를 부른 뒤 SingleOut을 낸다. 한 번에 per_turn개씩 부른다."""
    rounds: int = 3
    per_turn: int = 2
    turns: int = 0
    fail: bool = False

    @property
    def _llm_type(self):
        return "fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.fail and self.turns:
            raise RuntimeError("sk-secret 내부 메시지")
        self.turns += 1
        if self.turns <= self.rounds:
            calls = [{"name": "read_signals", "args": {"signal_ids": ["s1"]}, "id": f"c{self.turns}-{i}"}
                     for i in range(self.per_turn)]
        else:
            issue = {"title": "가나 DB", "verdict": "cover", "reason": "r", "not_found": [],
                     "evidence": [{"signal_id": "s1", "quote": "원격 실행 취약점"}]}
            calls = [{"name": "SingleOut", "args": {"issues": [issue] * 7, "order_reason": "o"},
                      "id": f"f{self.turns}"}]
        msg = AIMessage(content="", tool_calls=calls,
                        usage_metadata={"input_tokens": 7, "output_tokens": 2, "total_tokens": 9})
        return ChatResult(generations=[ChatGeneration(message=msg)])


def module(name, **attrs):
    mod = ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


@pytest.mark.parametrize("budget", [1, 3, 4])
def test_tool_budget_is_enforced(budget):
    run = baseline.run_single(REQ, SNAP, budget, model=FakeModel(rounds=4))
    assert run.status == "done", run.error
    assert run.usage.tool_calls == budget
    assert (run.usage.input_tokens, run.usage.output_tokens) == (35, 10)
    # 최대 5개, "다룬다"는 출처가 하나라 경고만 남고 낮추지 않는다
    assert len(run.board.cards) == 5 and run.board.warnings
    assert run.board.cards[0].verdict == "cover" and run.board.cards[0].warnings


def test_zero_budget_has_no_tools():
    run = baseline.run_single(REQ, SNAP, 0, model=FakeModel(rounds=0))
    assert run.status == "done" and run.usage.tool_calls == 0 and run.mode == "single"


def test_exception_gives_failed_without_message():
    run = baseline.run_single(REQ, SNAP, 3, model=FakeModel(fail=True))
    assert run.status == "failed" and "RuntimeError" in run.error
    assert run.usage.tool_calls == 2 and run.usage.input_tokens == 7
    assert "sk-secret" not in run.model_dump_json()


def test_missing_key_and_token_limit(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert baseline.run_single(REQ, SNAP, 2).error == "API 키가 없습니다."
    monkeypatch.setattr(baseline, "RUN_TOKEN_LIMIT", 20)
    run = baseline.run_single(REQ, SNAP, 8, model=FakeModel(rounds=4))
    assert run.status == "failed" and "토큰 한도" in run.error and run.usage.input_tokens == 21


def test_endless_tool_calls_stop():
    run = baseline.run_single(REQ, SNAP, 2, model=FakeModel(rounds=10_000))
    assert run.status == "failed" and run.usage.tool_calls == 2


def test_compare_passes_budget_records_failures_and_resumes(tmp_path, monkeypatch):
    calls = []

    def run_team(request, snap, on_update=None, models=None):
        calls.append("team")
        return make_run([WorkerResult(task_id="t1", evidence=[GOOD1])], tool_calls=7).model_copy(
            update={"id": f"team-{len(calls)}"})

    def run_single(request, snap, tool_budget, on_update=None, model=None, web_budget=0):
        calls.append(tool_budget)
        raise RuntimeError("x")

    monkeypatch.setitem(sys.modules, "app.agents.graph", module("app.agents.graph", run_team=run_team))
    monkeypatch.setattr(baseline, "run_single", run_single)
    items = [{"id": "I-1", "request": REQ, "snapshot": SNAP}]
    out = tmp_path / "compare.json"
    records = cmp.compare(items, 1, out)
    assert calls == ["team", 7]
    assert records[1]["metrics"]["status"] == "failed" and records[1]["tool_budget"] == 7
    assert len(list((tmp_path / "runs").glob("*.json"))) == 2

    with pytest.raises(cmp.CompareError):
        cmp.compare(items, 1, out)
    # 단일 기록만 지우면 팀은 다시 돌리지 않고 기록의 도구 수를 예산으로 쓴다
    out.write_text(json.dumps({"records": records[:1]}), encoding="utf-8")
    calls.clear()
    assert len(cmp.compare(items, 1, out, resume=True)) == 2 and calls == [7]
    calls.clear()
    cmp.compare(items, 1, out, resume=True)
    assert calls == []
    text = cmp.table(records)
    assert "I-1 팀" in text and "1.00 (1.00)" in text and "failed" in text


def test_load_inputs_and_estimate(tmp_path):
    (tmp_path / "snap.json").write_text(SNAP.model_dump_json(), encoding="utf-8")
    inputs = tmp_path / "inputs.json"
    item = {"id": "I-1", "request": {"query": "q"}, "snapshot": ""}
    inputs.write_text(json.dumps([item]), encoding="utf-8")
    with pytest.raises(cmp.CompareError, match="snapshot이 비어"):
        cmp.load_inputs(inputs, tmp_path)
    inputs.write_text(json.dumps([{**item, "snapshot": "snap"}]), encoding="utf-8")
    text = cmp.estimate(cmp.load_inputs(inputs, tmp_path), 2)
    assert "신호 4개" in text and "= 4회" in text
    with pytest.raises(cmp.CompareError):
        cmp.load_inputs(inputs, tmp_path, ["I-9"])
