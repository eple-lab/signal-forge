"""공개 저장소에 올릴 파일에서 매체 원문을 뺀다.

하는 일
1. 로컬 스냅샷(data/local-snapshots)의 원문을 읽고, LLM이 우리말로 새로 쓴 한 줄 요약으로 바꿔 data/snapshots에 쓴다.
2. 요약이 원문을 길게 베꼈으면(연속 20자 이상) 비운다. 제목, 링크, 시각은 그대로 둔다.
3. 실행 기록에서는 웹 검색으로 찾은 글의 원문을 비운다. 짧은 인용과 링크는 남긴다.

근거: docs/decisions/0010-no-source-text-in-repo.md

이력
2026-12-30  eple  처음 작성 — 원문을 요약으로 바꾸기
"""
import sys
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from app.adapters.snapshots import load, save
from app.agents.llm import make_model, structured
from app.agents.prompts import SYSTEM_GUARD, format_signals
from app.config import ROOT, get_settings
from app.domain.models import Run, Signal

LOCAL = ROOT / "data" / "local-snapshots"
PUBLIC = ROOT / "data" / "snapshots"
COPY_CHARS = 20
BATCH = 15
SYSTEM = f"""신호마다 무슨 내용인지 한국어 한 문장(60자 안팎)으로 새로 쓴다.
- 원문 문장을 옮기지 않고 자기 말로 바꿔 쓴다. 이름과 숫자는 그대로 써도 된다.
- 본문에 없는 내용을 더하지 않는다. 본문이 홍보나 링크뿐이면 summary를 빈 글로 둔다.

{SYSTEM_GUARD}"""


class Line(BaseModel):
    signal_id: str
    summary: str


class Lines(BaseModel):
    lines: list[Line]


def copied(summary: str, original: str, size: int = COPY_CHARS) -> bool:
    """공백을 뺀 글자로 size자 이상 이어서 같으면 베낀 것으로 본다."""
    a, b = "".join(summary.split()), "".join(original.split())
    return any(a[i:i + size] in b for i in range(len(a) - size + 1))


def public_run(run: Run) -> Run:
    run = run.model_copy(deep=True)
    for result in run.results:
        for signal in result.found:
            signal.text = ""
    return run


def summarize(signals: list[Signal], model) -> dict[str, str]:
    """{번호: 요약}. 베낀 요약과 답이 없는 신호는 빈 글이 된다."""
    out = {s.id: "" for s in signals}
    by_id = {s.id: s for s in signals}
    parsed, *_ = structured(model, Lines, [("system", SYSTEM), ("user", format_signals(signals, with_text=True))])
    for line in parsed.lines if parsed else []:
        s = by_id.get(line.signal_id)
        if s and not copied(line.summary, s.text):
            out[s.id] = line.summary.strip()[:120]
    return out


def main() -> int:
    snapshots = [load(p) for p in sorted(LOCAL.glob("snap-*.json"))]
    unique = {(s.url, s.text): s for snap in snapshots for s in snap.signals if s.text}
    todo = [s.model_copy(update={"id": f"n{i}"}) for i, s in enumerate(unique.values())]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    model = make_model(get_settings().worker_model)
    summaries: dict[tuple[str, str], str] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch, result in zip(batches, pool.map(lambda b: summarize(b, model), batches)):
            summaries.update({(s.url, s.text): result[s.id] for s in batch})
    for snap in snapshots:
        signals = [s.model_copy(update={"text": summaries.get((s.url, s.text), "")}) for s in snap.signals]
        save(snap.model_copy(update={"signals": signals}), PUBLIC)
    print(f"스냅샷 {len(snapshots)}개, 글 {len(todo)}건, 빈 요약 {sum(not v for v in summaries.values())}건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
