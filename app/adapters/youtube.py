"""유튜브에서 최근 조회수가 많은 영상을 찾는다. 이슈 후보를 넓히는 관심 신호다.

하는 일
1. search.list 한 번으로 기간 안의 영상을 조회수 순으로 찾고, videos.list 한 번으로 조회수를 받는다.
2. 제목과 설명을 RSS와 같은 방법으로 거르고, 조회수를 metrics.views에 넣는다.
3. 인기 차트(mostPopular)는 쓰지 않는다. 음악·영화·게임 차트로 바뀌었기 때문이다.
4. 키는 헤더로만 보내 주소와 오류에 남지 않게 한다.

근거: docs/decisions/0009-youtube-as-interest-signal.md, docs/poc/01-youtube-api-facts.md

이력
2026-12-30  eple  처음 작성 — 영상 찾기와 조회수
"""
import re
from datetime import datetime, timedelta

import httpx

from app.adapters import quota
from app.adapters.feeds import FetchError, clean_html, in_window, normalize_url, parse_time, quarantine_record, screen
from app.config import SIGNAL_TEXT_CHARS
from app.domain.models import Request, Signal

API = "https://www.googleapis.com/youtube/v3"
MAX_RESULTS = 50
QUERIES = {
    "ai_dev": {"q": "인공지능|AI 뉴스|챗GPT|개발자", "videoCategoryId": "28"},
    "korea": {"q": "뉴스", "videoCategoryId": "25"},
}


def _get(client: httpx.Client, path: str, key: str, params: dict) -> list[dict]:
    response = client.get(f"{API}/{path}", params=params, headers={"X-Goog-Api-Key": key}, timeout=10)
    if response.status_code in (400, 401, 403):
        raise FetchError("키가 올바르지 않거나 한도를 넘음")
    if response.status_code != 200:
        raise FetchError(f"HTTP {response.status_code}")
    return response.json().get("items") or []


def search(request: Request, api_key: str, client: httpx.Client, now: datetime):
    """(신호 목록, 격리 기록). 신호는 조회수가 많은 순서다."""
    if not quota.take("youtube", api_key):
        raise FetchError("오늘 무료 한도에 닿음")
    since = (now - timedelta(hours=request.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = _get(client, "search", api_key, {
        "part": "id", "type": "video", "order": "viewCount", "publishedAfter": since, "regionCode": "KR",
        "relevanceLanguage": "ko", "maxResults": MAX_RESULTS, **QUERIES[request.field]})
    ids = [i["id"]["videoId"] for i in found if (i.get("id") or {}).get("videoId")]
    if not ids:
        return [], []
    signals, held = [], []
    for item in _get(client, "videos", api_key, {"part": "snippet,statistics", "id": ",".join(ids)}):
        info, url = item.get("snippet") or {}, normalize_url(f"https://www.youtube.com/watch?v={item.get('id', '')}")
        (title, text), finding = screen([info.get("title") or "", info.get("description") or ""])
        if finding:
            held.append(quarantine_record(url, now, finding))
            continue
        when = parse_time(info.get("publishedAt") or "")
        if not re.search("[가-힣]", title):  # 언어 조건을 줘도 해외 오락 영상이 섞여 온다
            continue
        if not in_window(when, now, request.hours):
            continue
        views = str((item.get("statistics") or {}).get("viewCount", ""))
        channel = clean_html(info.get("channelTitle") or "")[0][:60]
        signals.append(Signal(id="", source=f"YouTube/{channel or '알 수 없음'}", kind="video", title=title[:200],
                              text=text[:SIGNAL_TEXT_CHARS], url=url, domain="youtube.com",
                              published_at=when.isoformat(), metrics={"views": int(views)} if views.isdigit() else {}))
    signals.sort(key=lambda s: -int(s.metrics.get("views", 0)))
    return signals, held
