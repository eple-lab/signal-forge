"""팀과 단일 에이전트를 고정 스냅샷으로 돌려 비교표를 만든다.

하는 일
1. 입력마다 팀을 돌리고, 팀이 실제로 쓴 도구 수를 예산으로 단일 에이전트를 돌린다.
2. 끝난 실행부터 기록해 중간에 끊겨도 남기고, --resume으로 이어 돌린다.
3. 평균과 원래 값을 함께 마크다운 표로 낸다. 실패한 실행도 빼지 않는다.

사용
  python -m eval.compare --estimate
  python -m eval.compare --repeats 2 [--inputs I-1,I-2] [--out output/compare.json] [--resume]

근거: docs/04-evaluation-plan.md

이력
2026-12-30  eple  처음 작성 — 비교 실행
"""
import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.config import ROOT
from app.domain.models import Request, Run, Snapshot
from eval.metrics import score
from eval.publish import public_run

INPUTS = ROOT / "data" / "inputs.json"
SNAPSHOTS = ROOT / "data" / "snapshots"  # 공개용: 본문 칸이 우리가 쓴 요약
LOCAL_SNAPSHOTS = ROOT / "data" / "local-snapshots"  # 매체 원문. 있으면 이것으로 잰다
DEFAULT_OUT = ROOT / "output" / "compare.json"
MODES = {"team": "팀", "single": "단일"}
METRICS = [
    ("quote_match_rate", "근거 일치율"), ("domains_per_issue", "이슈당 출처 수"),
    ("duplicate_signal_rate", "중복 신호 비율"), ("supported_cover", "근거 갖춘 '다룬다'"),
    ("cover_total", "전체 '다룬다'"), ("issues", "이슈 수"), ("input_tokens", "입력 토큰"),
    ("output_tokens", "출력 토큰"), ("total_tokens", "전체 토큰"), ("tool_calls", "도구 호출"), ("web_searches", "그중 웹 검색"),
    ("elapsed_s", "걸린 시간(초)"),
]


class CompareError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


def load_inputs(path: Path, snapshot_dir: Path, only: list[str] | None = None) -> list[dict]:
    items = json.loads(path.read_text(encoding="utf-8"))
    if only:
        unknown = set(only) - {i["id"] for i in items}
        if unknown:
            raise CompareError(f"inputs.json에 없는 입력: {', '.join(sorted(unknown))}")
        items = [i for i in items if i["id"] in only]
    loaded = []
    for item in items:
        name = (item.get("snapshot") or "").strip()
        if not name:
            raise CompareError(f"{item['id']}의 snapshot이 비어 있습니다. 스냅샷을 고정한 뒤 "
                               f"data/snapshots의 파일 이름을 {path.name}에 적으세요.")
        file = snapshot_dir / Path(name).name
        if not file.suffix == ".json":
            file = file.with_name(file.name + ".json")
        if not file.is_file():
            raise CompareError(f"{item['id']}의 스냅샷 파일이 없습니다: data/snapshots/{file.name}")
        snapshot = Snapshot.model_validate_json(file.read_text(encoding="utf-8"))
        request = Request(**item["request"])
        if snapshot.field != request.field:
            raise CompareError(f"{item['id']}: 요청 분야({request.field})와 스냅샷 분야({snapshot.field})가 다릅니다.")
        loaded.append({"id": item["id"], "request": request, "snapshot": snapshot})
    return loaded


def estimate(items: list[dict], repeats: int) -> str:
    lines = []
    for item in items:
        signals = item["snapshot"].signals
        chars = sum(len(s.title) + len(s.text) for s in signals)
        lines.append(f"{item['id']}: 신호 {len(signals)}개, 글자 {chars}자 ({item['snapshot'].id})")
    lines.append(f"계획한 실행: 입력 {len(items)} × 방식 2 × 반복 {repeats} = {len(items) * 2 * repeats}회")
    return "\n".join(lines)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_records(out: Path) -> list[dict]:
    return json.loads(out.read_text(encoding="utf-8"))["records"] if out.is_file() else []


def _crashed(mode: str, item: dict, exc: Exception) -> Run:
    return Run(id=f"{mode}-failed-{uuid4().hex[:8]}", mode=mode, status="failed", stage="done",
               created_at=datetime.now(timezone.utc).isoformat(), request=item["request"],
               snapshot_id=item["snapshot"].id, signal_count=len(item["snapshot"].signals),
               error=type(exc).__name__)


def compare(items: list[dict], repeats: int, out: Path, resume: bool = False) -> list[dict]:
    records = _load_records(out)
    if records and not resume:
        raise CompareError(f"{out.name}에 이전 결과가 있습니다. 이어 돌리려면 --resume, 새로 재려면 --out을 바꾸세요.")
    for item in items:
        if any(r["input"] == item["id"] and r["snapshot_id"] != item["snapshot"].id for r in records):
            raise CompareError(f"{item['id']}: 이전 결과와 스냅샷이 다릅니다. --out을 바꿔 새로 재세요.")
    lock = threading.Lock()

    def one_input(item: dict) -> None:
        for repeat in range(1, repeats + 1):
            budget, web_budget, team_status = 0, 0, ""
            for mode in MODES:
                with lock:
                    old = next((r for r in records if (r["input"], r["repeat"], r["mode"])
                                == (item["id"], repeat, mode)), None)
                if old:
                    if mode == "team":
                        budget, team_status = old["metrics"]["tool_calls"], old["metrics"]["status"]
                        web_budget = old["metrics"].get("web_searches", 0)
                    continue
                try:
                    if mode == "team":
                        from app.agents.graph import run_team
                        run = run_team(item["request"], item["snapshot"])
                    else:
                        from app.agents.baseline import run_single
                        run = run_single(item["request"], item["snapshot"], budget, web_budget=web_budget)
                except Exception as exc:
                    run = _crashed(mode, item, exc)
                metrics = score(run, item["snapshot"])
                if mode == "team":
                    budget, team_status = metrics["tool_calls"], metrics["status"]
                    web_budget = metrics["web_searches"]
                record = {"input": item["id"], "repeat": repeat, "mode": mode, "run_id": run.id,
                          "model": run.model, "snapshot_id": item["snapshot"].id, "error": run.error,
                          "metrics": metrics}
                if mode == "single":
                    record.update(tool_budget=budget, web_budget=web_budget, team_status=team_status)
                _write(out.parent / "tmp" / "runs-full" / f"{run.id}.json", run.model_dump_json(indent=2))
                _write(out.parent / "runs" / f"{run.id}.json", public_run(run).model_dump_json(indent=2))
                with lock:
                    records.append(record)
                    _write(out, json.dumps({"records": records}, ensure_ascii=False, indent=2))
                print(f"{item['id']} 반복 {repeat} {MODES[mode]}: {run.status} {run.error}".rstrip(), flush=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(one_input, items))
    return records


def _fmt(value) -> str:
    if value is None:
        return "해당 없음"
    return str(value) if isinstance(value, int) else f"{value:.2f}"


def _cell(values: list) -> str:
    numbers = [v for v in values if v is not None]
    mean = f"{sum(numbers) / len(numbers):.2f}" if numbers else "해당 없음"
    return f"{mean} ({', '.join(_fmt(v) for v in values)})"


def table(records: list[dict]) -> str:
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in sorted(records, key=lambda r: (r["input"], list(MODES).index(r["mode"]), r["repeat"])):
        groups.setdefault((r["input"], r["mode"]), []).append(r["metrics"])
    head = ["지표"] + [f"{i} {MODES[m]}" for i, m in groups]
    rows = [head, ["---"] * len(head)]
    rows += [[label] + [_cell([m[key] for m in g]) for g in groups.values()] for key, label in METRICS]
    rows.append(["상태"] + [", ".join(m["status"] for m in g) for g in groups.values()])
    lines = ["| " + " | ".join(row) + " |" for row in rows]
    note = ("칸은 `평균 (반복 순서의 원래 값)`이다. 실패한 실행도 평균에 들어 있다. "
            "평균은 \"해당 없음\"을 뺀 값으로 낸다.")
    if any(r.get("team_status") == "failed" for r in records):
        note += " 주의: 팀이 실패한 반복의 단일 실행은 도구 예산이 정상 값이 아니다."
    models = [f"{MODES[m]} {', '.join(sorted({r.get('model') or '기록 없음' for r in records if r['mode'] == m}))}"
              for m in MODES if any(r["mode"] == m for r in records)]
    return "\n".join(["# 팀과 단일 에이전트 비교", "", note, f"모델: {' · '.join(models)}", "", *lines, ""])


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m eval.compare")
    parser.add_argument("--estimate", action="store_true", help="모델을 부르지 않고 규모만 출력")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--inputs", default="", help="쉼표로 구분한 입력 번호")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.repeats <= 10:
            raise CompareError("--repeats는 1에서 10 사이여야 합니다.")
        if args.out.suffix != ".json":
            raise CompareError("--out은 .json 파일이어야 합니다.")
        only = [i.strip() for i in args.inputs.split(",") if i.strip()]
        folder = LOCAL_SNAPSHOTS if LOCAL_SNAPSHOTS.is_dir() else SNAPSHOTS
        print(f"재료: {folder.name}", file=sys.stderr)
        items = load_inputs(INPUTS, folder, only)
        if args.estimate:
            print(estimate(items, args.repeats))
            return 0
        text = table(compare(items, args.repeats, args.out, args.resume))
        _write(args.out.with_suffix(".md"), text)
        print(text)
        return 0
    except CompareError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
