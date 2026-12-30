"""Tavily 웹 검색. 워커가 다른 출처를 찾을 때만 쓴다.

하는 일
1. 최근 뉴스를 5건까지 찾아 신호 형식으로 바꾼다.
2. RSS와 같은 방법으로 숨은 지시문을 걸러 내고 주소를 정리한다.
3. AI 이용을 막은 것으로 확인한 사이트는 결과에서 뺀다.
4. 키는 헤더로만 보내고 오류에 남기지 않는다.

근거: docs/decisions/0007-tavily-worker-tool.md, docs/poc/02-rss-sources.md 제외

이력
2026-12-30  eple  처음 작성 — 워커 웹 검색
"""
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from app.adapters import quota
from app.adapters.feeds import normalize_url, quarantine_record, screen
from app.config import SIGNAL_TEXT_CHARS
from app.domain.models import Signal

URL = "https://api.tavily.com/search"
MAX_RESULTS = 5
EXCLUDED = ["khan.co.kr", "lobste.rs", "techcrunch.com", "arstechnica.com", "theverge.com"]


class SearchError(RuntimeError):
    """밖에 보여도 되는 짧은 이유만 담는다."""


def _domain(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for prefix in ("www.", "m."):
        host = host.removeprefix(prefix)
    return host


def _time(value) -> str:
    if not value:
        return ""
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return ""
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def search_web(query: str, api_key: str, hours: int, client: httpx.Client | None = None):
    """(신호 목록, 격리 기록)을 돌려준다. 번호는 부르는 쪽에서 붙인다."""
    if not quota.take("tavily", api_key):
        raise SearchError("이번 달 무료 한도에 닿았습니다")
    body = {"query": query, "topic": "news", "days": max(1, math.ceil(hours / 24)), "max_results": MAX_RESULTS,
            "search_depth": "basic", "exclude_domains": EXCLUDED}
    try:
        response = (client or httpx).post(URL, json=body, headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
        if response.status_code in (401, 403):
            raise SearchError("검색 키가 올바르지 않습니다")
        if response.status_code in (429, 432, 433):
            raise SearchError("검색 한도를 넘었습니다")
        if response.status_code != 200:
            raise SearchError(f"검색 실패(HTTP {response.status_code})")
        results = response.json().get("results") or []
    except (httpx.HTTPError, ValueError) as exc:
        raise SearchError("검색 서버에 연결하지 못했습니다") from exc
    signals, held = [], []
    for item in results[:MAX_RESULTS]:
        url = normalize_url(item.get("url") or "")
        domain = _domain(url)
        if not url or any(domain == d or domain.endswith("." + d) for d in EXCLUDED):
            continue
        (title, text), finding = screen([item.get("title") or "", item.get("content") or ""])
        if finding:
            held.append(quarantine_record(url, datetime.now(timezone.utc), finding))
        elif title:
            signals.append(Signal(id="", source=domain, title=title[:200], text=text[:SIGNAL_TEXT_CHARS], url=url,
                                  domain=domain, published_at=_time(item.get("published_date"))))
    return signals, held
