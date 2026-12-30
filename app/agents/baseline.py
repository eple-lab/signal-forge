"""비교 대상인 단일 에이전트. 팀과 같은 신호, 도구, 판정 기준으로 보드를 만든다.

하는 일
1. 팀이 실제로 쓴 도구 호출 수를 예산으로 받아 create_agent 하나를 돌린다.
2. 결과를 팀과 같은 형식(Task, WorkerResult, Review, Board)으로 바꾼다.
3. 점검 경고는 남기되 판정은 낮추지 않는다(원래 결과를 비교하기 위해).

근거: docs/02-architecture.md 비교 대상, docs/04-evaluation-plan.md 공정한 조건

이력
2026-12-30  eple  처음 작성 — 단일 에이전트
"""
import time
from datetime import datetime, timezone
from uuid import uuid4

from langchain.agents import create_agent

from app.agents.llm import RunStopped, describe_error, make_model, usage_of
from app.agents.prompts import SYSTEM_GUARD, VERDICT_RULES, format_request, format_signals
from app.agents.graph import limits
from app.agents.tools import WebSearch, make_tools
from app.config import MAX_ISSUES, MIN_SOURCES, RUN_TOKEN_LIMIT, get_settings
from app.domain import checks
from app.domain.models import Board, Request, Run, SingleOut, Snapshot, Task, Trace, Usage, WorkerResult

SINGLE_TIMEOUT_S = 300


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _notify(on_update, run: Run) -> None:
    if on_update:
        on_update(run)


def _system_prompt(budget: int, web_budget: int) -> str:
    tools = (f"도구(read_signals, search_signals)는 모두 합쳐 {budget}번까지 쓸 수 있다. 목록에는 제목만 있으니 "
             "read_signals로 본문을 읽고(한 번에 6개까지) search_signals로 다른 출처를 교차 확인한 뒤 답한다."
             + (f" 그래도 다른 출처가 없으면 web_search로 찾는다(전체 횟수 안에서 {web_budget}번까지)." if web_budget else "")
             if budget else "도구는 없다. 아래에 주어진 신호 목록만 보고 답한다.")
    return "\n\n".join([
        "너는 편집자가 다룰 이슈를 고르는 것을 돕는다. 같은 사건을 다루는 신호를 묶어 이슈로 나누고, "
        "이슈마다 판정, 이유, 근거, 확인하지 못한 점을 적는다.",
        f"- 이슈는 최대 {MAX_ISSUES}개다. 요청이 하나만 원하면 하나만 낸다. 수를 채우려고 약한 이슈를 넣지 않는다.\n"
        "- 여러 출처가 다룬 이슈를 우선하되, 요청과 독자에게 맞는 것을 고른다. video의 조회수(views)와 trend는 "
        "관심이 큰 이슈를 찾는 단서로 쓴다.\n"
        f"- cover는 서로 다른 출처(도메인)가 {MIN_SOURCES}곳 이상인 근거가 있어야 한다.\n"
        "- signal_id는 목록에 있는 번호만 쓴다.\n"
        "- issues는 먼저 다룰 순서대로 적고, order_reason에 그 순서의 이유를 적는다.",
        VERDICT_RULES,
        SYSTEM_GUARD,
        tools,
    ])


def _tokens(state: dict) -> tuple[int, int]:
    used = [usage_of(m) for m in state.get("messages", [])]
    return sum(u[0] for u in used), sum(u[1] for u in used)


def _fill(run: Run, out: SingleOut, snapshot: Snapshot, log: list[dict[str, str]],
          found: list) -> None:
    signals = {s.id: s for s in [*snapshot.signals, *found]}
    cards = []
    for i, issue in enumerate(out.issues[:MAX_ISSUES], start=1):
        task = Task(id=f"t{i}", title=issue.title, instruction="",
                    signal_ids=list(dict.fromkeys(e.signal_id for e in issue.evidence)))
        result = WorkerResult(task_id=task.id, verdict=issue.verdict, reason=issue.reason,
                              evidence=issue.evidence, not_found=issue.not_found)
        if i == 1:  # 도구 기록은 이슈별로 나눌 수 없어 첫 결과에 통째로 남긴다
            result.found = list(found)
            result.trace = Trace(instruction="단일 에이전트 전체 실행의 도구 기록", tool_calls=list(log))
        review = checks.review_result(result, signals)
        run.tasks.append(task)
        run.results.append(result)
        run.reviews.append(review)
        cards.append(checks.build_card(task, result, review, signals, enforce=False))
    warnings = []
    if len(out.issues) > MAX_ISSUES:
        warnings.append(f"이슈 {len(out.issues)}개 중 앞의 {MAX_ISSUES}개만 남겼습니다")
    run.board = Board(cards=cards, order_reason=out.order_reason, warnings=warnings)


def run_single(request: Request, snapshot: Snapshot, tool_budget: int, on_update=None, model=None,
               api_key: str | None = None, web_budget: int = 0, tavily_key: str | None = None) -> Run:
    started = time.monotonic()
    settings = get_settings()
    budget = max(0, tool_budget)
    now = _now()
    run = Run(id=f"single-{now[:19].replace(':', '').replace('-', '')}-{uuid4().hex[:6]}", mode="single",
              status="running", stage="work", created_at=now, request=request, model=settings.worker_model,
              snapshot_id=snapshot.id, signal_count=len(snapshot.signals),
              source_errors=list(snapshot.source_errors), quarantined=list(snapshot.quarantined))
    log: list[dict[str, str]] = []
    key = (tavily_key or "").strip() or settings.tavily_api_key
    web = WebSearch(key, request.hours) if key and budget and web_budget > 0 else None
    state: dict = {}
    try:
        _notify(on_update, run)
        agent = create_agent(
            model if model is not None else make_model(settings.worker_model, api_key),
            tools=make_tools(snapshot.signals, log, web) if budget else [],
            system_prompt=_system_prompt(budget, web_budget if web else 0),
            middleware=limits(budget, web_budget if web else 0) if budget else [],
            response_format=SingleOut,
        )
        message = (f"{format_request(request)}\n\n신호 목록:\n{format_signals(snapshot.signals)}")
        # 단계마다 상태를 받아 두면, 중간에 실패해도 그때까지 쓴 토큰이 남는다.
        for state in agent.stream({"messages": [("user", message)]}, {"recursion_limit": 4 * budget + 30},
                                  stream_mode="values"):
            if state.get("structured_response") is None:
                if time.monotonic() - started > SINGLE_TIMEOUT_S:
                    raise TimeoutError
                if sum(_tokens(state)) >= RUN_TOKEN_LIMIT:
                    raise RunStopped("실행 토큰 한도에 닿아 멈췄습니다.")
        out = state.get("structured_response")
        if out is None:
            raise RunStopped("정해진 형식으로 답하지 못했습니다.")
        _fill(run, out, snapshot, log, web.found if web else [])
        run.status = "done"
    except Exception as exc:  # 내부 메시지와 키가 새지 않게 종류만 남긴다
        run.status = "failed"
        run.error = describe_error(exc)
    run.stage = "done"
    run.quarantined += web.quarantined if web else []
    tokens_in, tokens_out = _tokens(state)
    run.usage = Usage(input_tokens=tokens_in, output_tokens=tokens_out, tool_calls=len(log),
                      web_searches=sum(c["tool"] == "web_search" for c in log),
                      elapsed_s=round(time.monotonic() - started, 2))
    _notify(on_update, run)
    return run
