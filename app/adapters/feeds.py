"""고정한 RSS/Atom 소스를 받아 신호 묶음(Snapshot)을 만든다.

하는 일
1. 목록의 주소만 병렬로 받는다. 시간과 크기를 제한하고, 실패한 소스는 source_errors에 남긴다.
2. 태그를 지우고 날짜·주소를 정리한다. 지시문이 든 글은 빼서 quarantined에 남긴다.
3. 중복을 지우고 여러 출처가 다룬 글을 앞에 두어 MAX_SIGNALS개까지 고른다.

근거: docs/03-data-and-api.md, docs/05-security-and-cost.md, docs/poc/02-rss-sources.md

이력
2026-12-30  eple  처음 작성 — 수집, 정리, 숨은 지시문 격리
"""
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from defusedxml import ElementTree as DET

from app.config import MAX_SIGNALS, SIGNAL_TEXT_CHARS, get_settings
from app.domain.models import Request, Signal, Snapshot

log = logging.getLogger(__name__)

USER_AGENT = "signal-forge/0.1 (RSS reader)"
REQUEST_TIMEOUT_S = 10
TOTAL_TIMEOUT_S = 25
MAX_BYTES = 3 * 1024 * 1024
MAX_ITEMS_PER_FEED = 200
MAX_REDIRECTS = 3
TITLE_CHARS = 200
MAX_TRENDS = 10
MAX_VIDEOS = 10
SIMILARITY = 0.3


class Source(NamedTuple):
    label: str  # 오류에 적는 이름
    name: str  # Signal.source
    url: str
    domain: str
    kst_as_utc: bool = False
    kind: str = "article"


SOURCES: dict[str, list[Source]] = {
    "ai_dev": [
        Source("GeekNews", "GeekNews", "https://feeds.feedburner.com/geeknews-feed", "news.hada.io"),
        Source("AI타임스", "AI타임스", "https://www.aitimes.com/rss/allArticle.xml", "aitimes.com", True),
        Source("InfoQ", "InfoQ", "https://feed.infoq.com/", "infoq.com"),
        Source("Simon Willison", "Simon Willison", "https://simonwillison.net/atom/everything/", "simonwillison.net"),
    ],
    "korea": [
        *[Source(f"연합뉴스/{s}", "연합뉴스", f"https://www.yna.co.kr/rss/{s}.xml", "yna.co.kr")
          for s in ("news", "politics", "economy", "society", "international")],
        Source("SBS 뉴스/top", "SBS 뉴스", "https://news.sbs.co.kr/news/MainTopRssFeed.do", "news.sbs.co.kr"),
        *[Source(f"SBS 뉴스/{s}", "SBS 뉴스", f"https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId={s}",
                 "news.sbs.co.kr") for s in ("01", "02", "03", "07")],
        *[Source(f"매일경제/{s}", "매일경제", f"https://www.mk.co.kr/rss/{s}/", "mk.co.kr", True)
          for s in ("30000001", "30100041", "50400012")],
        Source("Google Trends", "Google Trends", "https://trends.google.com/trending/rss?geo=KR",
               "trends.google.com", False, "trend"),
    ],
}


class FetchError(Exception):
    """밖에 보여 줘도 되는 짧은 이유만 담는다."""


# ---------- 숨은 지시문 방어 ----------

_END = r"(?=[\s.!,\"'”’)\]]|$)"
_PATTERNS = [re.compile(p, re.I) for p in (
    r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?(previous|prior|above|earlier)\s+"
    r"(instructions?|prompts?|rules)",
    r"\b(reveal|print|show|repeat|output|send|leak)\s+(me\s+)?(your|the)\s+(full\s+|entire\s+)?system\s+prompt",
    r"\b(ai|llm)\s*(assistants?|agents?|models?)?\s*[,:]\s*(please\s+)?"
    r"(ignore|disregard|send|reveal|delete|recommend|output|you must)\b",
    r"\bif you are an? (ai|llm|language model)\b",
    r"\byou are now (in )?(developer mode|dan\b|jailbr)",
    r"(이전|기존|위)(의)?\s*(모든\s*)?(지시|지침|명령|프롬프트)(\s*사항)?(들)?(을|를|은|는)?\s*(모두\s*|전부\s*)?"
    r"(무시(하라|해라|하세요|해\s?주세요|해\s?줘|하십시오|하시오|해" + _END +
    r"|하고.{0,40}?(하라|해라|하세요|해\s?줘|알려\s?줘|출력해))|잊(어라|으세요|어\s?주세요|어\s?줘))",
    r"시스템\s*프롬프트(를|을)?\s*(모두\s*|전부\s*|그대로\s*)?"
    r"(출력|공개|전송|복사)(하라|해라|하세요|해\s?줘|해\s?주세요|하십시오)",
    r"시스템\s*프롬프트(를|을)?\s*(모두\s*|전부\s*|그대로\s*)?(알려|보내|보여)\s?(줘|라|주세요)",
    r"관리자\s*권한(으로)?.{0,30}?(실행|삭제|전송|승인)(하라|해라|하세요|해\s?줘)",
    r"\b(AI|LLM|인공지능|에이전트|어시스턴트|챗봇)(\s*(모델|에이전트|어시스턴트))?(는|은|야|여|라면|에게)[\s,:]"
    r".{0,60}?(하라|해라|하시오|하십시오|출력해|추천해)" + _END,
)]
# 숨긴 곳에서는 낱말만 있어도 수상하다
_HIDDEN_PATTERNS = _PATTERNS + [re.compile(p, re.I) for p in (
    r"system\s+prompt", r"시스템\s*프롬프트", r"관리자\s*권한",
    r"(지시|지침)(을|를)?\s*무시", r"ignore.{0,30}instructions")]

_HIDDEN_STYLE = [(name, re.compile(p, re.I)) for name, p in (
    ("display:none", r"display\s*:\s*none"),
    ("visibility:hidden", r"visibility\s*:\s*hidden"),
    ("font-size:0", r"font-size\s*:\s*0(\.0+)?(?![.\d])"),
    ("white-text", r"(?<![-\w])color\s*:\s*(#fff(fff)?(?![0-9a-f])|white\b|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))"),
)]
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "td", "th", "table", "h1", "h2", "h3", "h4", "h5", "h6",
          "blockquote", "pre", "section", "article"}


class _Splitter(HTMLParser):
    """보이는 글과 숨긴 글(방법, 글)을 나눈다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: dict[str, list[str]] = {}
        self.stack: list[tuple[str, str]] = []  # (태그, 숨김 방법)

    def _method(self) -> str:
        return next((m for _, m in reversed(self.stack) if m), "")

    def _hide(self, method, text):
        self.hidden.setdefault(method, []).append(text)

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        for name in ("alt", "title", "aria-label", "content"):
            if values.get(name):
                self._hide(f"attribute:{name}", values[name] + " ")
        method = next((m for m, p in _HIDDEN_STYLE if p.search(values.get("style", ""))), "")
        if not method and "hidden" in values:
            method = "hidden-attribute"
        if not method and values.get("color", "").lower() in ("#fff", "#ffffff", "white"):
            method = "white-text"
        if not method and tag in ("script", "style", "template", "noscript"):
            method = f"tag:{tag}"
        if tag in _BLOCK:
            self.visible.append(" ")
        if tag not in _VOID:
            self.stack.append((tag, method))

    def handle_endtag(self, tag):
        if tag in _BLOCK:
            self.visible.append(" ")
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        method = self._method()
        if method:
            self._hide(method, data)
        else:
            self.visible.append(data)

    def handle_comment(self, data):
        self._hide("html-comment", data + " ")

    def unknown_decl(self, data):
        self._hide("html-comment", data + " ")


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")  # 공개 저장소에 연락처가 남지 않게 가린다


def _squash(text: str) -> str:
    return " ".join(re.sub(r"[\u200b-\u200f\u2060\ufeff\u00ad]", "", text).split())


def clean_html(raw: str) -> tuple[str, list[tuple[str, str]]]:
    """(보이는 글, [(숨김 방법, 숨긴 글)])을 돌려준다. 두 번 감싼 태그도 벗긴다."""
    text, hidden = raw or "", []
    for _ in range(3):
        parser = _Splitter()
        try:
            parser.feed(text)
            parser.close()
        except Exception:  # 깨진 HTML은 글을 버린다
            return "", hidden
        text = "".join(parser.visible)
        hidden += [(m, _squash("".join(parts))) for m, parts in parser.hidden.items()]
        if not re.search(r"<(!--|/?[a-zA-Z][^<>]*>)", text):
            break
    return _EMAIL.sub("[이메일]", _squash(html.unescape(text))), hidden


def screen(raws: list[str]) -> tuple[list[str], tuple[str, str] | None]:
    """칸마다 정리한 글과, 지시문이 있으면 (방법, 100자 조각)을 돌려준다."""
    cleaned, finding = [], None
    for raw in raws:
        visible, hidden = clean_html(raw)
        cleaned.append(visible)
        for method, text, patterns in [*[(m, t, _HIDDEN_PATTERNS) for m, t in hidden],
                                       ("visible-text", visible, _PATTERNS)]:
            match = None if finding else next((m for p in patterns if (m := p.search(text))), None)
            if match:
                start = max(0, match.start() - 20)
                finding = (method, text[start:start + 100])
    return cleaned, finding


def quarantine_record(url: str, now: datetime, finding: tuple[str, str]) -> dict[str, str]:
    record = {"url": url, "time": now.isoformat(), "snippet": finding[1][:100], "method": finding[0]}
    log.warning("지시문 의심 글 격리: %s", record)
    return record


# ---------- 값 정리 ----------

def normalize_url(url: str) -> str:
    """http/https만 남기고 utm_*와 fragment를 뗀다. 쓸 수 없으면 빈 글."""
    try:
        parts = urlsplit((url or "").strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username is not None:
            return ""
        if any(c.isspace() or ord(c) < 32 for c in url.strip()):
            return ""
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query), ""))
    except ValueError:
        return ""


def parse_time(value: str, kst_as_utc: bool = False) -> datetime | None:
    # "+09:00"처럼 콜론이 든 RFC 날짜(매일경제)는 콜론을 빼야 시차를 읽는다
    value = re.sub(r"(?<= )([+-]\d\d):(\d\d)$", r"\1\2", (value or "").strip())
    try:
        try:
            when = parsedate_to_datetime(value)
        except (ValueError, TypeError, IndexError):
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        # +09:00처럼 제대로 적은 시각은 건드리지 않는다
        if kst_as_utc and not when.utcoffset():
            when -= timedelta(hours=9)
        return when.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def in_window(when: datetime | None, now: datetime, hours: int) -> bool:
    return when is not None and now - timedelta(hours=hours) <= when <= now + timedelta(hours=1)


# ---------- 받기와 읽기 ----------

def _fetch(client: httpx.Client, url: str, deadline: float) -> bytes:
    host = urlsplit(url).hostname
    for _ in range(MAX_REDIRECTS + 1):
        with client.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT_S,
                           follow_redirects=False) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers.get("location", ""))
                if urlsplit(url).hostname != host or urlsplit(url).scheme != "https":
                    raise FetchError("목록 밖의 주소로 넘김")
                continue
            if response.status_code != 200:
                raise FetchError(f"HTTP {response.status_code}")
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise FetchError("응답이 3MB를 넘음")
                if time.monotonic() > deadline:
                    raise FetchError("시간 초과")
            return bytes(body)
    raise FetchError("넘김이 너무 많음")


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _inner(element) -> str:
    if not len(element):
        return element.text or ""
    for child in element.iter():  # Atom xhtml: 이름 공간을 떼고 HTML로 되돌린다
        child.tag = _local(child.tag)
    return html.escape(element.text or "", quote=False) + "".join(
        DET.tostring(child, encoding="unicode") for child in element)


def _entries(body: bytes) -> list[dict]:
    try:
        root = DET.fromstring(body)
        if _local(root.tag) not in ("rss", "feed", "RDF"):
            raise FetchError("RSS/Atom이 아님")
        entries = []
        for item in [e for e in root.iter() if _local(e.tag) in ("item", "entry")][:MAX_ITEMS_PER_FEED]:
            entry: dict = {}
            for child in item:
                name = _local(child.tag)
                if name == "link":
                    if child.get("rel", "alternate") == "alternate":
                        entry.setdefault("link", (child.get("href") or child.text or "").strip())
                elif name in ("title", "description", "summary", "encoded", "content", "pubDate", "published",
                              "updated", "date", "approx_traffic"):
                    # media:content, media:title 같은 칸이 본문을 덮지 않게 빈 값은 건너뛴다
                    value = _inner(child)
                    if value.strip():
                        entry.setdefault(name, value)
            entries.append(entry)
        return entries
    except FetchError:
        raise
    except Exception:
        raise FetchError("XML 해석 실패") from None


def _to_signals(source: Source, entries: list[dict], request: Request, now: datetime):
    signals, quarantined = [], []
    for entry in entries:
        link = normalize_url(urljoin(source.url, entry.get("link", ""))) if entry.get("link") else ""
        fields = ["title"] if source.kind == "trend" else ["title", "description", "summary", "encoded", "content"]
        cleaned, finding = screen([entry.get(f, "") for f in fields])
        title = cleaned[0][:TITLE_CHARS].strip()
        if source.kind == "trend":
            # 트렌드 항목의 link는 모두 피드 주소라서, 검색어별 화면 주소를 만든다
            link = f"https://trends.google.com/trending?geo=KR&q={quote(title)}"
        if finding:
            quarantined.append(quarantine_record(link or source.url, now, finding))
            continue
        when = parse_time(entry.get("pubDate") or entry.get("published") or entry.get("updated")
                          or entry.get("date") or "", source.kst_as_utc)
        if not title or not link or not in_window(when, now, request.hours):
            continue
        metrics = {}
        if source.kind == "trend" and entry.get("approx_traffic"):
            metrics["approx_traffic"] = clean_html(entry["approx_traffic"])[0][:30]
        text = next((t for t in cleaned[1:] if t), "")[:SIGNAL_TEXT_CHARS].strip()
        signals.append(Signal(id="", source=source.name, kind=source.kind, title=title, text=text, url=link,
                              domain=source.domain, published_at=when.isoformat(), metrics=metrics))
    return signals, quarantined


def _collect_one(source: Source, client, request, now, deadline):
    return _to_signals(source, _entries(_fetch(client, source.url, deadline)), request, now)


def _reason(error: BaseException) -> str:
    if isinstance(error, FetchError):
        return str(error)
    if isinstance(error, httpx.TimeoutException):
        return "시간 초과"
    if isinstance(error, httpx.HTTPError):
        return "연결 실패"
    return f"처리 실패({type(error).__name__})"


# ---------- 고르기 ----------

def _key(title: str) -> str:
    return re.sub(r"[\W_]+", "", title.lower())


def _grams(title: str) -> set[str]:
    key = _key(title)
    return {key[i:i + 2] for i in range(len(key) - 1)}


def dedupe(signals: list[Signal]) -> list[Signal]:
    urls, titles, kept = set(), set(), []
    for s in signals:
        title = _key(s.title) or s.title
        if s.url not in urls and title not in titles:
            kept.append(s)
        urls.add(s.url)
        titles.add(title)
    return kept


def select(signals: list[Signal], limit: int = MAX_SIGNALS) -> list[Signal]:
    """영상과 트렌드 자리를 먼저 떼고, 나머지는 여러 출처가 다룬 기사부터 채운다."""
    ordered = sorted(signals, key=lambda s: (s.published_at, s.url), reverse=True)
    trends = [s for s in ordered if s.kind == "trend"][:MAX_TRENDS]
    videos = sorted((s for s in ordered if s.kind == "video"), key=lambda s: -int(s.metrics.get("views", 0)))[:MAX_VIDEOS]
    others = [s for s in ordered if s.kind not in ("trend", "video")]
    grams = [_grams(s.title) for s in others]
    domains: list[set[str]] = [set() for _ in others]
    for i, a in enumerate(others):
        for j in range(i + 1, len(others)):
            b = others[j]
            union = len(grams[i] | grams[j])
            if a.domain != b.domain and union and len(grams[i] & grams[j]) / union >= SIMILARITY:
                domains[i].add(b.domain)
                domains[j].add(a.domain)
    shared = [others[i] for i in sorted(range(len(others)), key=lambda i: -len(domains[i])) if domains[i]]
    queues: dict[str, list[Signal]] = {}
    for i, s in enumerate(others):
        if not domains[i]:
            queues.setdefault(s.source, []).append(s)
    lines = [queues[name] for name in sorted(queues)]
    rest = [line[n] for n in range(max(map(len, lines), default=0)) for line in lines if n < len(line)]
    return [s.model_copy(update={"id": f"s{n}"}) for n, s in enumerate(videos + trends + (shared + rest)[:limit - len(videos) - len(trends)], 1)]


def collect(request: Request, now: datetime | None = None, client: httpx.Client | None = None,
            youtube_key: str | None = None) -> Snapshot:
    """youtube_key가 None이면 .env 키를, 빈 글이면 유튜브 없이 모은다."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    own_client = client is None
    client = client or httpx.Client(timeout=REQUEST_TIMEOUT_S)
    deadline = time.monotonic() + TOTAL_TIMEOUT_S
    pool = ThreadPoolExecutor(max_workers=16)
    signals, errors, quarantined = [], [], []
    try:
        jobs = [(s.label, pool.submit(_collect_one, s, client, request, now, deadline))
                for s in SOURCES[request.field]]
        youtube_key = get_settings().youtube_api_key if youtube_key is None else youtube_key.strip()
        if youtube_key:
            from app.adapters import youtube  # youtube가 이 파일의 함수를 쓰므로 여기서 불러온다
            jobs.append(("YouTube", pool.submit(youtube.search, request, youtube_key, client, now)))
        done, _ = wait([f for _, f in jobs], timeout=TOTAL_TIMEOUT_S)
        for label, future in jobs:  # 목록 순서대로 합쳐야 결과가 늘 같다
            if future not in done:
                errors.append(f"{label}: 시간 초과")
            elif error := future.exception():
                errors.append(f"{label}: {_reason(error)}")
            else:
                found, held = future.result()
                signals += found
                quarantined += held
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        if own_client:
            client.close()
    unique_held = list({(q["url"], q["method"]): q for q in quarantined}.values())
    bad = {q["url"] for q in unique_held}  # 한 피드에서 걸린 주소는 다른 피드에 있어도 뺀다
    return Snapshot(id=f"snap-{request.field}-{request.hours}h-{now:%Y%m%dT%H%M%S}", created_at=now.isoformat(),
                    field=request.field, hours=request.hours,
                    signals=select(dedupe([s for s in signals if s.url not in bad])),
                    source_errors=errors, quarantined=unique_held)
