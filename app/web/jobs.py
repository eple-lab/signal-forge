"""화면에서 누른 실행을 뒤에서 한 번에 하나씩 돌리고, 비용을 코드로 막는다.

하는 일
1. 실행 중 여부, 서버 키의 하루 한도(UTC 날짜), 같은 접속자의 60초 제한을 잠금 안에서 확인하고 자리를 잡는다.
2. 백그라운드 스레드 1개에서 팀을 돌리고 진행 상태를 메모리에 최근 20개만 보관한다.
3. 접속자가 준 키(OpenAI, Tavily, 유튜브)는 작업 스레드 인자로만 넘기고 기록, 전역 상태, 로그에 남기지 않는다.
4. 접속자 주소 원문은 저장하지도 로그에 남기지도 않는다.

근거: docs/05-security-and-cost.md 비용 한도와 로그, docs/03-data-and-api.md API

이력
2026-12-30  eple  처음 작성 — 실행 대기열과 한도, 접속자 키
"""
import hashlib
import logging
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

from app.config import get_settings
from app.domain.models import Request, Run

log = logging.getLogger(__name__)

KEEP_RUNS = 20
CLIENT_COOLDOWN_S = 60
FAILED_MESSAGE = "실행 중 문제가 생겨 끝내지 못했습니다. 잠시 뒤 다시 시도해 주세요."
NO_KEY_MESSAGE = "API 키를 입력해 주세요."
MASK = "[가림]"


class Rejected(Exception):
    """실행을 받지 않는 이유. message는 사용자에게 그대로 보여 준다."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def default_runner(request: Request, snapshot=None, on_update=None, api_key: str | None = None,
                   tavily_key: str | None = None, youtube_key: str | None = None) -> Run:
    # 에이전트 코드는 무거우므로 실행할 때 불러온다.
    from app.agents.graph import run_team

    return run_team(request, snapshot=snapshot, on_update=on_update, api_key=api_key, tavily_key=tavily_key,
                    youtube_key=youtube_key)


def warm_up() -> None:
    """무거운 에이전트 코드를 미리 불러온다. 느린 무료 서버에서 첫 실행이 오래 멈춘 듯 보이는 것을 줄인다."""
    def load():
        import app.agents.graph  # noqa: F401
    threading.Thread(target=load, daemon=True).start()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def mask(value, keys: list[str]):
    """중첩된 기록의 글자 어디에 있든 키를 지운다."""
    if isinstance(value, str):
        for key in keys:
            value = value.replace(key, MASK)
        return value
    if isinstance(value, list):
        return [mask(v, keys) for v in value]
    if isinstance(value, dict):
        return {mask(k, keys): mask(v, keys) for k, v in value.items()}
    return value


class JobManager:
    """한도 값은 프로세스 메모리에 있어 서버가 다시 뜨면 0이 된다(모델 제공사 지출 한도가 마지막 방어선)."""

    def __init__(self, runner=None, settings_fn=get_settings, now_fn=utc_now, clock=time.monotonic):
        self.runner = runner or default_runner
        self.settings_fn = settings_fn
        self.now_fn = now_fn
        self.clock = clock
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._busy = False
        self._day = None
        self._used = 0
        self._salt = secrets.token_bytes(16)
        self._last_by_client: dict[str, float] = {}
        self._thread: threading.Thread | None = None

    def _used_today(self) -> int:
        today = self.now_fn().astimezone(timezone.utc).date()
        if today != self._day:
            self._day, self._used = today, 0
        return self._used

    def status(self) -> dict:
        settings = self.settings_fn()
        with self._lock:
            remaining = max(0, settings.demo_daily_runs - self._used_today())
            return {"server_key": bool(settings.openai_api_key), "remaining_today": remaining, "busy": self._busy}

    def submit(self, request: Request, client: str, api_key: str = "", tavily_key: str = "",
               youtube_key: str = "") -> str:
        """api_key가 있으면 그것으로 돌리고, 없으면 서버 키를 쓴다. 하루 한도는 서버 키 실행만 센다."""
        settings = self.settings_fn()
        if not api_key and not settings.openai_api_key:
            raise Rejected(400, NO_KEY_MESSAGE)
        who = hashlib.sha256(self._salt + client.encode("utf-8", "replace")).hexdigest()
        with self._lock:
            if self._busy:
                raise Rejected(429, "다른 실행이 진행 중입니다. 끝난 뒤 다시 눌러 주세요.")
            if not api_key and self._used_today() >= settings.demo_daily_runs:
                raise Rejected(429, "오늘 서버 키의 실행 횟수를 모두 썼습니다. 본인 API 키를 넣거나 저장된 실행을 보세요.")
            now = self.clock()
            self._last_by_client = {k: t for k, t in self._last_by_client.items() if now - t < CLIENT_COOLDOWN_S}
            if who in self._last_by_client:
                raise Rejected(429, f"연속 실행은 {CLIENT_COOLDOWN_S}초 뒤에 할 수 있습니다.")

            run_id = uuid.uuid4().hex
            self._runs[run_id] = Run(id=run_id, request=request, status="running",
                                     created_at=self.now_fn().isoformat())
            while len(self._runs) > KEEP_RUNS:
                self._runs.popitem(last=False)
            self._thread = threading.Thread(target=self._work, daemon=True,
                                            args=(run_id, request, api_key, tavily_key, youtube_key))
            self._thread.start()  # _work가 기록을 바꾸려면 이 잠금이 풀려야 한다
            self._busy = True
            if not api_key:
                self._used_today()
                self._used += 1
            self._last_by_client[who] = now
        return run_id

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            return self._runs.get(run_id)

    def wait(self, timeout: float = 5) -> None:
        """테스트에서 뒤 작업이 끝나기를 기다린다."""
        if self._thread:
            self._thread.join(timeout)

    def _store(self, run_id: str, run: Run, keys: list[str]) -> None:
        """화면에 알려 준 번호로 복사해 둔다. 복사하면서 접속자 키를 지운다."""
        data = run.model_dump(mode="json")
        data = mask(data, keys)
        data["id"] = run_id
        copy = Run.model_validate(data)
        with self._lock:
            old = self._runs.get(run_id)
            if old is None:
                return
            copy.created_at = copy.created_at or old.created_at
            self._runs[run_id] = copy

    def _work(self, run_id: str, request: Request, api_key: str, tavily_key: str, youtube_key: str) -> None:
        keys = [k for k in (api_key, tavily_key, youtube_key) if k]

        def on_update(run: Run) -> None:
            self._store(run_id, run, keys)

        try:
            final = self.runner(request, on_update=on_update, api_key=api_key or None,
                                tavily_key=tavily_key or None, youtube_key=youtube_key or None).model_copy(deep=True)
            if final.status not in ("done", "failed"):
                final.status = "done" if final.board else "failed"
            if final.status == "done":
                final.stage = "done"
            elif not final.error:
                final.error = FAILED_MESSAGE
            self._store(run_id, final, keys)
        except Exception as exc:  # 내부 메시지와 traceback은 남기지 않고 종류만 적는다
            log.error("run %s failed: %s", run_id, type(exc).__name__)
            partial = self.get(run_id)
            if partial is not None:
                failed = partial.model_copy(deep=True, update={"status": "failed", "error": FAILED_MESSAGE})
                for result in failed.results:
                    if result.trace.error:
                        result.trace.error = "워커 오류"
                self._store(run_id, failed, keys)
        finally:
            with self._lock:
                self._busy = False
