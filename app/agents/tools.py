"""워커와 단일 에이전트가 쓰는 도구 두 개. 스냅샷 안의 신호만 읽는다.

하는 일
1. read_signals: 번호로 신호 본문을 읽는다(한 번에 6개까지).
2. search_signals: 낱말이 겹치는 신호를 찾는다.
3. 부를 때마다 기록을 남긴다. 인터넷 주소를 여는 도구는 만들지 않는다.

근거: docs/03-data-and-api.md 워커 도구

이력
2026-12-30  eple  처음 작성 — 읽기와 찾기
"""
import re

from langchain_core.tools import tool

from app.agents.prompts import format_signals, wrap_external
from app.domain.models import Signal

READ_LIMIT = 6
SEARCH_LIMIT = 6


def _grams(text: str) -> set[str]:
    out = set()
    for word in re.findall(r"\w+", text.lower()):
        out.update({word} if len(word) < 2 else {word[i:i + 2] for i in range(len(word) - 1)})
    return out


def search(signals: list[Signal], query: str) -> list[Signal]:
    wanted = _grams(query)
    if not wanted:
        return []
    scored = []
    for s in signals:
        score = 2 * len(wanted & _grams(s.title)) + len(wanted & _grams(s.text))
        if score >= max(2, len(wanted) * 0.6):
            scored.append((score, s))
    scored.sort(key=lambda p: -p[0])
    return [s for _, s in scored[:SEARCH_LIMIT]]


def make_tools(signals: list[Signal], log: list[dict[str, str]]) -> list:
    by_id = {s.id: s for s in signals}

    @tool
    def read_signals(signal_ids: list[str]) -> str:
        """신호 번호(예: ["s1","s2"])로 제목과 본문을 읽는다. 한 번에 6개까지."""
        log.append({"tool": "read_signals", "input": ", ".join(signal_ids)[:200]})
        found = [by_id[i] for i in dict.fromkeys(signal_ids) if i in by_id][:READ_LIMIT]
        return format_signals(found, with_text=True) if found else "해당 번호의 신호가 없습니다."

    @tool
    def search_signals(query: str) -> str:
        """핵심 낱말로 수집된 신호 전체에서 관련 신호를 찾아 제목과 본문을 돌려준다."""
        log.append({"tool": "search_signals", "input": query[:200]})
        found = search(signals, query[:200])
        return format_signals(found, with_text=True) if found else wrap_external("관련 신호 없음")

    return [read_signals, search_signals]
