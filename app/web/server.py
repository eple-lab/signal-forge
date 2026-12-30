"""데모 화면과 API를 함께 내주는 FastAPI 서버. `uvicorn app.web.server:app`

하는 일
1. 저장된 실행(output/examples/*.json)을 키 없이 다시 보여 준다.
2. 새 실행을 받아 jobs.JobManager에 맡기고 진행 상태를 돌려준다.
3. 접속자의 키는 X-OpenAI-Key, X-Tavily-Key, X-YouTube-Key 헤더로만 받고 되돌려 보여 주지 않는다.
4. 입력과 본문 크기를 검사하고, 보안 헤더를 붙이고, 응답에서 서버 키 값을 가린다.

근거: docs/03-data-and-api.md API, docs/05-security-and-cost.md, docs/06-deployment.md

이력
2026-12-30  eple  처음 작성 — API와 정적 화면, 접속자 키
"""
import json
import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, Request as HttpRequest
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from app.config import ROOT, get_settings
from app.domain.models import Request, Run
from app.web.jobs import JobManager, Rejected, utc_now, warm_up

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 10 * 1024
MAX_EXAMPLE_BYTES = 5 * 1024 * 1024
KEY_HEADER = "x-openai-key"
TAVILY_HEADER = "x-tavily-key"
YOUTUBE_HEADER = "x-youtube-key"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
INPUT_MESSAGES = {
    "query": "요청문은 1~300자로 적어 주세요.",
    "field": "분야는 목록에 있는 값만 고를 수 있습니다.",
    "hours": "기간은 24, 48, 72시간 중에서 골라 주세요.",
    "audience": "독자는 50자 이내로 적어 주세요.",
}


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def valid_key(key: str) -> bool:
    """길이 20~300, 공백 없는 출력 가능한 ASCII만."""
    return 20 <= len(key) <= 300 and all("!" <= ch <= "~" for ch in key)


def load_examples(folder: Path) -> dict[str, Run]:
    """폴더에 실제로 있는 파일만 id가 된다. 그래서 id로 다른 경로를 열 수 없다."""
    runs: dict[str, Run] = {}
    if not folder.is_dir():
        return runs
    for path in sorted(folder.glob("*.json")):
        try:
            if path.stat().st_size > MAX_EXAMPLE_BYTES:
                raise ValueError("too large")
            run = Run.model_validate_json(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            log.warning("saved run skipped: %s", path.name)
            continue
        runs[path.stem] = run.model_copy(update={"id": path.stem})
    return runs


def summary(run: Run) -> dict:
    return {
        "id": run.id, "query": run.request.query, "field": run.request.field, "hours": run.request.hours,
        "audience": run.request.audience, "mode": run.mode, "status": run.status, "created_at": run.created_at,
        "issues": len(run.board.cards) if run.board else len(run.tasks),
    }


def create_app(runner=None, examples_dir=None, settings_fn=get_settings, now_fn=utc_now,
               clock=time.monotonic, trust_proxy: bool | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    folder = Path(examples_dir) if examples_dir else ROOT / "output" / "examples"
    jobs = JobManager(runner=runner, settings_fn=settings_fn, now_fn=now_fn, clock=clock)
    app.state.jobs = jobs
    behind_proxy = bool(os.getenv("RENDER")) if trust_proxy is None else trust_proxy

    def safe_json(data, status: int = 200) -> Response:
        """어떤 경로로든 서버 키가 결과에 섞였으면 가린다."""
        text = json.dumps(data, ensure_ascii=False)
        settings = settings_fn()
        for key in (settings.openai_api_key, settings.tavily_api_key, settings.youtube_api_key):
            if len(key) >= 8:
                text = text.replace(key, "[가림]")
        return Response(text.encode("utf-8", "replace"), status_code=status, media_type="application/json")

    def client_address(http: HttpRequest) -> str:
        # X-Forwarded-For의 앞쪽 값은 접속자가 마음대로 적을 수 있다. 프록시 뒤일 때만,
        # 프록시가 마지막에 덧붙인 값을 쓴다. 그래도 주소를 바꿔 가며 부를 수 있으므로
        # 비용의 본 방어는 하루 전체 한도(DEMO_DAILY_RUNS)와 모델 제공사의 지출 한도다.
        if behind_proxy:
            # Render 앞에는 Cloudflare가 있다. 이 값은 Cloudflare가 직접 덮어써서 접속자가 꾸밀 수 없다.
            # X-Forwarded-For의 마지막 값으로는 배포 시험에서 60초 제한이 듣지 않았다.
            real = http.headers.get("cf-connecting-ip", "").strip()
            if real:
                return real[:100]
            forwarded = http.headers.get("x-forwarded-for", "").split(",")[-1].strip()
            if forwarded:
                return forwarded[:100]
        return http.client.host if http.client else "unknown"

    @app.middleware("http")
    async def add_headers(http: HttpRequest, call_next):
        try:
            response = await call_next(http)
        except Exception as exc:
            log.error("request failed: %s", type(exc).__name__)
            response = error(500, "서버에서 문제가 생겼습니다.")
        response.headers.update(SECURITY_HEADERS)
        # 배포 직후 옛 화면 파일이 섞이지 않게 정적 파일도 매번 확인하게 한다.
        response.headers["Cache-Control"] = "no-store" if http.url.path.startswith("/api/") else "no-cache"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(http: HttpRequest, exc: HTTPException):
        message = {404: "없는 주소입니다.", 405: "지원하지 않는 요청입니다."}.get(exc.status_code, "요청을 처리할 수 없습니다.")
        return error(exc.status_code, message)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/api/status")
    def status():
        return jobs.status()

    @app.get("/api/examples")
    def examples():
        runs = sorted(load_examples(folder).values(), key=lambda r: r.created_at, reverse=True)
        return safe_json([summary(r) for r in runs])

    @app.get("/api/examples/{example_id}")
    def example(example_id: str):
        run = load_examples(folder).get(example_id)
        if run is None:
            return error(404, "저장된 실행을 찾을 수 없습니다.")
        return safe_json(run.model_dump(mode="json"))

    @app.post("/api/runs")
    async def start_run(http: HttpRequest):
        # application/json만 받으면 다른 사이트의 폼이 몰래 실행을 걸 수 없다.
        if http.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return error(400, "JSON 형식으로 보내 주세요.")
        too_big = "요청이 너무 큽니다(10KB까지)."
        length = http.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return error(400, too_big)
        body = bytearray()
        async for chunk in http.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                return error(400, too_big)
        try:
            request = Request.model_validate_json(bytes(body))
        except ValidationError as exc:
            loc = exc.errors()[0].get("loc") or ()
            name = str(loc[0]) if loc else ""
            return error(400, INPUT_MESSAGES.get(name, "입력 형식이 올바르지 않습니다."))
        api_key = http.headers.get(KEY_HEADER, "")
        tavily_key = http.headers.get(TAVILY_HEADER, "")
        youtube_key = http.headers.get(YOUTUBE_HEADER, "")
        if any(key and not valid_key(key) for key in (api_key, tavily_key, youtube_key)):
            return error(400, "API 키 형식이 올바르지 않습니다. 공백 없이 20~300자인지 확인해 주세요.")
        try:
            run_id = jobs.submit(request, client_address(http), api_key, tavily_key, youtube_key)
        except Rejected as exc:
            return error(exc.status, exc.message)
        return JSONResponse({"id": run_id}, status_code=202)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        run = jobs.get(run_id)
        if run is None:
            return error(404, "실행을 찾을 수 없습니다. 서버가 다시 시작됐을 수 있습니다.")
        return safe_json(run.model_dump(mode="json"))

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
if os.getenv("RENDER"):
    warm_up()
