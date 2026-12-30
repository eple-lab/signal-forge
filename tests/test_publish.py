"""공개 파일에서 원문을 빼는 규칙 테스트.

이력
2026-12-30  eple  처음 작성 — 베낀 글 찾기, 실행 기록 비우기
"""
from app.domain.models import Request, Run, WorkerResult
from eval import publish
from tests.helpers import SIGNALS


def test_copied():
    text = "가나 DB가 원격 실행 취약점을 고친 패치를 냈다. 사용자는 바로 올려야 한다."
    assert publish.copied("가나 DB가  원격 실행 취약점을 고친 패치를 냈다.", text)
    assert not publish.copied("가나 DB, 원격 실행 문제를 패치로 해결", text)
    assert not publish.copied("", text)


def test_summaries_drop_copies_and_unknown_ids(monkeypatch):
    lines = publish.Lines(lines=[publish.Line(signal_id="s1", summary=SIGNALS[0].text), publish.Line(signal_id="s2", summary="빠른 갱신 권고"),
                                 publish.Line(signal_id="zz", summary="x")])
    monkeypatch.setattr(publish, "structured", lambda *a: (lines, 0, 0))
    assert publish.summarize(SIGNALS[:3], None) == {"s1": "", "s2": "빠른 갱신 권고", "s3": ""}


def test_public_run_keeps_link_drops_text():
    run = Run(id="r", request=Request(query="a"), results=[WorkerResult(task_id="t1", found=[SIGNALS[0]])])
    out = publish.public_run(run).results[0].found[0]
    assert (out.text, out.url) == ("", SIGNALS[0].url) and run.results[0].found[0].text
