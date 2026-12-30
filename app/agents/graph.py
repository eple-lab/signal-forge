"""오케스트레이터-워커 그래프: collect → plan → worker(동시) → review → synthesize.

하는 일
1. collect: 신호를 모은다(스냅샷을 받으면 그대로 쓴다).
2. plan: 코디네이터가 이슈 1~5개로 나누고, 코드가 없는 번호와 겹친 신호를 뺀다.
3. worker: Send로 이슈마다 동시에 띄운다. 하나가 실패해도 실패 결과를 돌려줘 나머지를 살린다.
4. review: 코드로 근거를 점검하고 걸린 이슈만 한 번 더 맡긴다. 처음 결과도 남긴다.
5. synthesize: LLM은 순서만 정하고, 판정과 근거는 코드가 그대로 옮긴다.

근거: docs/02-architecture.md 흐름

이력
2026-12-30  eple  처음 작성 — 에이전트 팀
"""
import operator
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated, Callable, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.llm import RunStopped, describe_error, make_model, structured, usage_of
from app.agents.prompts import (ORDER_SYSTEM, PLAN_SYSTEM, WORKER_SYSTEM, format_request, format_signals,
                                wrap_external)
from app.agents.tools import WebSearch, make_tools
from app.config import (MAX_ISSUES, MAX_REDELEGATIONS, RECURSION_LIMIT, RUN_TOKEN_LIMIT, WORKER_TIMEOUT_S,
                        WORKER_TOOL_CALLS, WORKER_WEB_SEARCHES, get_settings)
from app.domain.checks import CHECK_TEXT, build_card, pick_best, review_result, signal_map, source_domains
from app.domain.models import (Board, OrderOut, PlanOut, Request, Review, Run, Signal, Snapshot, Task, TaskOut,
                               Trace, WorkerOut, WorkerResult)

VERDICT_ORDER = {"cover": 0, "watch": 1, "drop": 2}


class TeamState(TypedDict, total=False):
    snapshot: Snapshot
    tasks: list[Task]
    results: Annotated[list[WorkerResult], operator.add]
    reviews: Annotated[list[Review], operator.add]
    retry_ids: list[str]


class WorkerJob(TypedDict):
    task: Task
    snapshot: Snapshot
    others: list[str]
    attempt: int
    feedback: str
    found: list[Signal]  # 앞선 시도가 웹에서 찾은 신호


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def clean_tasks(raw: list[TaskOut], signal_ids: set[str]) -> list[Task]:
    """없는 번호, 다른 과제와 겹친 신호, 빈 과제를 빼고 수를 제한한다."""
    tasks, used = [], set()
    for t in raw:
        ids = [i for i in dict.fromkeys(t.signal_ids) if i in signal_ids and i not in used]
        if not ids or not t.title.strip():
            continue
        used.update(ids)
        tasks.append(Task(id=f"t{len(tasks) + 1}", title=t.title.strip()[:200],
                          instruction=t.instruction.strip()[:1000], signal_ids=ids))
        if len(tasks) == MAX_ISSUES:
            break
    return tasks


def limits(tool_calls: int, web_searches: int) -> list:
    """전체 도구 호출과, 그 안에서 웹 검색 횟수를 막는다. 단일 에이전트도 같은 함수를 쓴다."""
    out = [ToolCallLimitMiddleware(run_limit=tool_calls)]
    if web_searches:
        out.append(ToolCallLimitMiddleware(tool_name="web_search", run_limit=web_searches))
    return out


class Team:
    """실행 하나의 기록과 한도를 맡는다. 워커 스레드가 함께 쓰므로 잠금을 둔다."""

    def __init__(self, request: Request, on_update: Callable[[Run], None] | None, coordinator, worker,
                 model_name: str, tavily_key: str = "", youtube_key: str = ""):
        self.request, self.on_update = request, on_update
        self.coordinator, self.worker_model = coordinator, worker
        self.tavily_key, self.youtube_key = tavily_key, youtube_key
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.run = Run(id=f"run-{uuid.uuid4().hex[:12]}", mode="team", status="running", stage="collect",
                       created_at=now_iso(), request=request, model=model_name)

    # 기록
    def update(self, **fields) -> None:
        with self.lock:
            for key, value in fields.items():
                setattr(self.run, key, value)
            self._publish()

    def _publish(self) -> None:
        self.run.usage.elapsed_s = round(time.monotonic() - self.started, 2)
        if self.on_update:
            self.on_update(self.run.model_copy(deep=True))

    def add_tokens(self, tokens_in: int, tokens_out: int) -> None:
        with self.lock:
            self.run.usage.input_tokens += tokens_in
            self.run.usage.output_tokens += tokens_out

    def check_budget(self) -> None:
        with self.lock:
            used = self.run.usage.input_tokens + self.run.usage.output_tokens
        if used >= RUN_TOKEN_LIMIT:
            raise RunStopped("실행 토큰 한도에 닿아 멈췄습니다.")

    def ask(self, schema, system: str, user: str):
        self.check_budget()
        parsed, tokens_in, tokens_out = structured(self.coordinator, schema, [("system", system), ("user", user)])
        self.add_tokens(tokens_in, tokens_out)
        return parsed

    # 노드
    def collect(self, state: TeamState) -> dict:
        snapshot = state.get("snapshot")
        if snapshot is None:
            from app.adapters.feeds import collect
            snapshot = collect(self.request, youtube_key=self.youtube_key)
        self.update(stage="plan", snapshot_id=snapshot.id, signal_count=len(snapshot.signals),
                    source_errors=snapshot.source_errors, quarantined=snapshot.quarantined)
        if not snapshot.signals:
            raise RunStopped("모은 신호가 없습니다. 기간을 늘리거나 잠시 뒤 다시 시도해 주세요.")
        return {"snapshot": snapshot}

    def plan(self, state: TeamState) -> dict:
        snapshot = state["snapshot"]
        user = f"{format_request(self.request)}\n\n신호 목록:\n{format_signals(snapshot.signals)}"
        ids = {s.id for s in snapshot.signals}
        for _ in range(2):
            parsed = self.ask(PlanOut, PLAN_SYSTEM, user)
            tasks = clean_tasks(parsed.tasks, ids) if parsed else []
            if tasks:
                self.update(stage="work", tasks=tasks)
                return {"tasks": tasks}
        raise RunStopped("요청에 맞는 이슈를 나누지 못했습니다. 요청을 바꿔 보세요.")

    def fan_out(self, state: TeamState) -> list[Send]:
        return [self._send(state, t, 1, "") for t in state["tasks"]]

    def _send(self, state: TeamState, task: Task, attempt: int, feedback: str) -> Send:
        return Send("worker", {"task": task, "snapshot": state["snapshot"], "attempt": attempt, "feedback": feedback,
                               "found": [f for r in state.get("results", []) if r.task_id == task.id for f in r.found],
                               "others": [t.title for t in state["tasks"] if t.id != task.id]})

    def worker(self, job: WorkerJob) -> dict:
        task, snapshot = job["task"], job["snapshot"]
        mine = [s for s in snapshot.signals if s.id in task.signal_ids] + job["found"]
        prompt = (f"{format_request(self.request)}\n\n맡은 이슈: {task.title}\n확인할 것: {task.instruction}\n"
                  f"다른 워커가 맡은 이슈: {'; '.join(job['others']) or '없음'}\n\n맡은 신호:\n{format_signals(mine)}")
        if job["feedback"]:
            prompt += f"\n\n[다시 맡긴 이유]\n{job['feedback']}"
        trace = Trace(instruction=prompt, started_at=now_iso())
        web = (WebSearch(self.tavily_key, self.request.hours, f"w{task.id[1:]}-{job['attempt']}")
               if self.tavily_key else None)
        result = WorkerResult(task_id=task.id, attempt=job["attempt"], status="failed", trace=trace)
        try:
            out = self._run_worker(prompt, snapshot.signals + job["found"], trace, web)
            result = result.model_copy(update={"status": "ok", "verdict": out.verdict, "reason": out.reason,
                                               "evidence": out.evidence, "not_found": out.not_found})
        except Exception as exc:  # 워커 하나의 실패가 팀을 멈추지 않게 한다
            trace.error = describe_error(exc)
        trace.ended_at = now_iso()
        if web:
            result.found = web.found
        with self.lock:
            self.run.results.append(result)
            self.run.usage.tool_calls += len(trace.tool_calls)
            self.run.usage.web_searches += sum(c["tool"] == "web_search" for c in trace.tool_calls)
            self.run.quarantined += web.quarantined if web else []
            self._publish()
        return {"results": [result]}

    def _run_worker(self, prompt: str, signals: list[Signal], trace: Trace,
                    web: WebSearch | None) -> WorkerOut:
        agent = create_agent(
            self.worker_model, make_tools(signals, trace.tool_calls, web), system_prompt=WORKER_SYSTEM,
            middleware=limits(WORKER_TOOL_CALLS, WORKER_WEB_SEARCHES if web else 0), response_format=WorkerOut)
        deadline = time.monotonic() + WORKER_TIMEOUT_S
        out = None
        self.check_budget()
        for step in agent.stream({"messages": [("user", prompt)]}, {"recursion_limit": RECURSION_LIMIT},
                                 stream_mode="updates"):
            for change in step.values():
                for message in (change or {}).get("messages", []):
                    tokens_in, tokens_out = usage_of(message)
                    trace.input_tokens += tokens_in
                    trace.output_tokens += tokens_out
                    self.add_tokens(tokens_in, tokens_out)
                out = (change or {}).get("structured_response") or out
            if out is None:
                if time.monotonic() > deadline:
                    raise TimeoutError()
                self.check_budget()
        if out is None:
            raise RunStopped("워커가 정해진 형식으로 답하지 못했습니다.")
        return out

    def review(self, state: TeamState) -> dict:
        signals = signal_map(state["snapshot"].signals, state["results"])
        done = {(r.task_id, r.attempt) for r in state.get("reviews", [])}
        new = [review_result(r, signals) for r in state["results"] if (r.task_id, r.attempt) not in done]
        retry = [r.task_id for r in new if not r.passed and r.attempt <= MAX_REDELEGATIONS]
        self.update(stage="work" if retry else "synthesize", reviews=self.run.reviews + new)
        return {"reviews": new, "retry_ids": retry}

    def after_review(self, state: TeamState):
        if not state["retry_ids"]:
            return "synthesize"
        sends = []
        for task in state["tasks"]:
            if task.id not in state["retry_ids"]:
                continue
            last = max((r for r in state["reviews"] if r.task_id == task.id), key=lambda r: r.attempt)
            feedback = ("; ".join(CHECK_TEXT[c] for c in last.failed_checks)
                        + ". 원문을 다시 읽고 고친다. 출처를 더 찾지 못하면 watch로 판정한다.")
            sends.append(self._send(state, task, last.attempt + 1, feedback))
        return sends

    def synthesize(self, state: TeamState) -> dict:
        signals = signal_map(state["snapshot"].signals, state["results"])
        reviews = {(r.task_id, r.attempt): r for r in state["reviews"]}
        cards, strength = [], {}
        for task in state["tasks"]:
            attempts = [(r, reviews[(r.task_id, r.attempt)]) for r in state["results"] if r.task_id == task.id]
            result, review = pick_best(attempts)
            cards.append(build_card(task, result, review, signals))
            strength[task.id] = len(source_domains(result.evidence, signals))
        if all(r.status == "failed" for r in state["results"]):
            raise RunStopped(state["results"][0].trace.error or "모든 워커가 실패했습니다.")
        cards.sort(key=lambda c: (VERDICT_ORDER[c.verdict], -strength[c.task_id]))
        reason, warnings = "판정과 확인된 출처 수로 정한 기본 순서입니다.", []
        if len(cards) > 1:
            try:
                listing = "\n".join(f"[{c.task_id}] {c.title} | {c.verdict} | {c.reason}" for c in cards)
                order = self.ask(OrderOut, ORDER_SYSTEM,
                                 f"{format_request(self.request)}\n\n이슈:\n{wrap_external(listing)}")
                if order and sorted(order.task_ids) == sorted(c.task_id for c in cards):
                    rank = {tid: n for n, tid in enumerate(order.task_ids)}
                    cards.sort(key=lambda c: (VERDICT_ORDER[c.verdict], rank[c.task_id]))
                    reason = order.order_reason
                else:
                    warnings.append("코디네이터의 순서가 맞지 않아 기본 순서를 썼습니다.")
            except Exception as exc:  # 순서를 못 정해도 검증된 카드는 보여 준다
                warnings.append(f"기본 순서를 썼습니다: {describe_error(exc)}")
        self.update(board=Board(cards=cards, order_reason=reason, warnings=warnings))
        return {}

    def build(self):
        g = StateGraph(TeamState)
        for name in ("collect", "plan", "worker", "review", "synthesize"):
            g.add_node(name, getattr(self, name))
        g.add_edge(START, "collect")
        g.add_edge("collect", "plan")
        g.add_conditional_edges("plan", self.fan_out, ["worker"])
        g.add_edge("worker", "review")
        g.add_conditional_edges("review", self.after_review, ["worker", "synthesize"])
        g.add_edge("synthesize", END)
        return g.compile()


def run_team(request: Request, snapshot: Snapshot | None = None, on_update: Callable[[Run], None] | None = None,
             models: tuple | None = None, api_key: str | None = None,
             tavily_key: str | None = None, youtube_key: str | None = None) -> Run:
    """팀을 끝까지 돌린다. 실패해도 예외 대신 status="failed"인 기록을 돌려준다."""
    settings = get_settings()
    names = list(dict.fromkeys([settings.coordinator_model, settings.worker_model]))
    # 접속자가 자기 키로 돌릴 때는 서버의 Tavily·유튜브 키를 쓰지 않는다(하루 한도 없이 할당량이 나가는 것을 막기 위해)
    web_key = (tavily_key or "").strip() or ("" if api_key else settings.tavily_api_key)
    video_key = (youtube_key or "").strip() or ("" if api_key else settings.youtube_api_key)
    team = Team(request, on_update, None, None, " / ".join(names), web_key, video_key)
    try:
        team.coordinator, team.worker_model = models or (make_model(settings.coordinator_model, api_key),
                                                         make_model(settings.worker_model, api_key))
        team.update()
        start = {"snapshot": snapshot} if snapshot else {}
        team.build().invoke(start, {"recursion_limit": RECURSION_LIMIT, "max_concurrency": MAX_ISSUES})
        team.update(status="done", stage="done")
    except Exception as exc:
        team.update(status="failed", error=describe_error(exc))
    return team.run
