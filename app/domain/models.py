"""수집, 에이전트, 비교, 화면이 함께 쓰는 데이터 형식.

하는 일
1. 입력(Request)을 검사하고 신호, 과제, 결과, 보드, 실행 기록의 칸을 정한다.
2. LLM이 채우는 형식(…Out)과 코드가 만드는 형식을 나눈다. 주소는 LLM이 쓰지 않는다.

근거: docs/03-data-and-api.md

이력
2026-12-30  eple  처음 작성 — 공통 데이터 형식
2026-12-30  eple  단일 에이전트 답의 order_reason 자리 실수를 되돌림 (비교가 불공정했음)
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Field_ = Literal["ai_dev", "korea"]
Verdict = Literal["cover", "watch", "drop"]
Kind = Literal["article", "video", "trend"]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=300)
    field: Field_ = "ai_dev"
    hours: Literal[24, 48, 72] = 48
    audience: str = Field(default="일반 독자", max_length=50)

    @field_validator("query", mode="before")
    @classmethod
    def _strip_query(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("audience", mode="before")
    @classmethod
    def _default_audience(cls, v):
        if v is None:
            return "일반 독자"
        return (v.strip() or "일반 독자") if isinstance(v, str) else v


class Signal(BaseModel):
    id: str
    source: str
    kind: Kind = "article"
    title: str
    text: str = ""
    url: str
    domain: str
    published_at: str
    metrics: dict[str, int | str] = Field(default_factory=dict)


class Snapshot(BaseModel):
    id: str
    created_at: str
    field: Field_
    hours: int
    signals: list[Signal]
    source_errors: list[str] = Field(default_factory=list)
    quarantined: list[dict[str, str]] = Field(default_factory=list)


class Evidence(BaseModel):
    signal_id: str = Field(description="근거가 있는 신호 번호")
    quote: str = Field(description="그 신호의 제목이나 본문에서 글자 그대로 옮긴 문장")


class TaskOut(BaseModel):
    title: str = Field(description="이슈 제목")
    instruction: str = Field(description="워커가 확인할 것")
    signal_ids: list[str] = Field(description="이 이슈에 속한 신호 번호")


class PlanOut(BaseModel):
    tasks: list[TaskOut]


class WorkerOut(BaseModel):
    verdict: Verdict = Field(description="cover=다룬다, watch=지켜본다, drop=버린다")
    reason: str = Field(description="판정 이유 2~3문장")
    evidence: list[Evidence]
    not_found: list[str] = Field(description="확인하지 못한 점")


class IssueOut(WorkerOut):
    title: str = Field(description="이슈 제목")


class SingleOut(BaseModel):
    issues: list[IssueOut]
    order_reason: str

    @model_validator(mode="before")
    @classmethod
    def _move_order_reason(cls, data):
        """모델이 order_reason을 issues의 마지막 칸에 넣는 일이 잦다. 내용은 그대로 두고 자리만 되돌린다."""
        if isinstance(data, dict) and "order_reason" not in data and isinstance(data.get("issues"), list):
            issues = data["issues"]
            if issues and isinstance(issues[-1], dict) and set(issues[-1]) == {"order_reason"}:
                return {**data, "issues": issues[:-1], "order_reason": issues[-1]["order_reason"]}
        return data


class OrderOut(BaseModel):
    task_ids: list[str] = Field(description="먼저 다룰 순서대로 적은 과제 번호")
    order_reason: str


class Task(BaseModel):
    id: str
    title: str
    instruction: str
    signal_ids: list[str]


class Trace(BaseModel):
    instruction: str = ""
    tool_calls: list[dict[str, str]] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    started_at: str = ""
    ended_at: str = ""
    error: str = ""


class WorkerResult(BaseModel):
    task_id: str
    attempt: int = 1
    status: Literal["ok", "failed"] = "ok"
    verdict: Verdict = "watch"
    reason: str = ""
    evidence: list[Evidence] = Field(default_factory=list)
    not_found: list[str] = Field(default_factory=list)
    found: list[Signal] = Field(default_factory=list)  # 웹 검색으로 더 찾은 신호
    trace: Trace = Field(default_factory=Trace)


class Review(BaseModel):
    task_id: str
    attempt: int
    passed: bool
    failed_checks: list[str] = Field(default_factory=list)


class CardEvidence(Evidence):
    title: str
    url: str
    source: str
    domain: str
    published_at: str
    verified: bool


class Card(BaseModel):
    task_id: str
    title: str
    verdict: Verdict
    original_verdict: Verdict
    reason: str
    evidence: list[CardEvidence]
    not_found: list[str]
    warnings: list[str] = Field(default_factory=list)


class Board(BaseModel):
    cards: list[Card]
    order_reason: str = ""
    warnings: list[str] = Field(default_factory=list)


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    web_searches: int = 0
    elapsed_s: float = 0


class Run(BaseModel):
    id: str
    mode: Literal["team", "single"] = "team"
    status: Literal["queued", "running", "done", "failed"] = "queued"
    stage: Literal["queued", "collect", "plan", "work", "review", "synthesize", "done"] = "queued"
    created_at: str = ""
    request: Request
    model: str = ""
    snapshot_id: str = ""
    signal_count: int = 0
    tasks: list[Task] = Field(default_factory=list)
    results: list[WorkerResult] = Field(default_factory=list)
    reviews: list[Review] = Field(default_factory=list)
    board: Board | None = None
    usage: Usage = Field(default_factory=Usage)
    source_errors: list[str] = Field(default_factory=list)
    quarantined: list[dict[str, str]] = Field(default_factory=list)
    error: str = ""
