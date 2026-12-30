"""워커와 단일 에이전트가 함께 쓰는 도구. 수집한 신호를 읽고, 키가 있으면 웹에서 더 찾는다.

하는 일
1. read_signals: 번호로 신호 본문을 읽는다(한 번에 6개까지).
2. search_signals: 낱말이 겹치는 신호를 찾는다.
3. web_search: Tavily로 최근 뉴스를 찾아 found에 새 신호로 더한다. 키가 있을 때만 만든다.
4. 부를 때마다 기록을 남긴다. 받은 주소를 직접 여는 도구는 만들지 않는다.

근거: docs/03-data-and-api.md 워커 도구

이력
2026-12-30  eple  처음 작성 — 읽기와 찾기
2026-12-30  eple  Tavily 웹 검색 추가
"""
import re
from dataclasses import dataclass, field

from langchain_core.tools import tool

from app.adapters.tavily import SearchError, search_web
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


@dataclass
class WebSearch:
    """웹 검색에 필요한 것과 찾은 결과. prefix로 워커끼리 번호가 겹치지 않게 한다."""
    api_key: str
    hours: int
    prefix: str = "w"
    found: list[Signal] = field(default_factory=list)
    quarantined: list[dict[str, str]] = field(default_factory=list)


def make_tools(signals: list[Signal], log: list[dict[str, str]], web: WebSearch | None = None) -> list:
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

    @tool
    def web_search(query: str) -> str:
        """수집된 신호에 다른 출처가 없을 때 웹에서 최근 뉴스를 찾는다. 결과의 번호(w…)를 근거에 쓸 수 있다."""
        log.append({"tool": "web_search", "input": query[:200]})
        try:
            found, held = search_web(query[:200], web.api_key, web.hours)
        except SearchError as exc:
            return f"웹 검색을 쓰지 못했습니다: {exc}. 지금까지 읽은 신호로 판정하세요."
        web.quarantined += held
        known = {s.url: s for s in [*signals, *web.found]}
        shown = []
        for s in found:
            if s.url not in known:
                known[s.url] = s.model_copy(update={"id": f"{web.prefix}-{len(web.found) + 1}"})
                web.found.append(known[s.url])
            shown.append(known[s.url])
        return format_signals(shown, with_text=True) if shown else wrap_external("관련 뉴스 없음")

    return [read_signals, search_signals] + ([web_search] if web else [])
