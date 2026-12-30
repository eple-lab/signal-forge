"""모델 연결. 키는 로컬 .env 또는 데모 화면에서 받은 값을 그 실행에만 쓴다.

하는 일
0. Responses API를 쓴다. 이 모델은 Chat Completions에서 추론과 도구를 함께 쓰지 못한다.
1. 받은 키가 있으면 그것을, 없으면 환경변수 키를 쓴다. 키를 전역 변수나 파일에 두지 않는다.
2. 구조화 출력을 부르고 토큰 수를 함께 돌려준다.
3. 오류를 사용자가 고칠 수 있는 짧은 말로 바꾼다. 원래 메시지에는 키 일부가 있을 수 있어 내보내지 않는다.

근거: docs/decisions/0005-user-key-in-demo.md

이력
2026-12-30  eple  처음 작성 — 모델 연결과 오류 안내
"""
import openai
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from app.config import get_settings


class MissingKey(RuntimeError):
    pass


class RunStopped(RuntimeError):
    """우리가 정한 이유로 멈춤. 메시지를 화면에 보여도 된다."""


def make_model(model_name: str, api_key: str | None = None) -> BaseChatModel:
    key = (api_key or "").strip() or get_settings().openai_api_key
    if not key:
        raise MissingKey()
    return ChatOpenAI(model=model_name, api_key=key, timeout=60, max_retries=1, use_responses_api=True)


def usage_of(message) -> tuple[int, int]:
    usage = getattr(message, "usage_metadata", None) or {}
    return usage.get("input_tokens", 0), usage.get("output_tokens", 0)


def structured(model: BaseChatModel, schema, messages):
    """(결과, 입력 토큰, 출력 토큰). 형식이 틀리면 결과는 None."""
    out = model.with_structured_output(schema, include_raw=True).invoke(messages)
    return (out["parsed"], *usage_of(out["raw"]))


def describe_error(exc: Exception) -> str:
    if isinstance(exc, RunStopped):
        return str(exc)
    if isinstance(exc, MissingKey):
        return "API 키가 없습니다."
    if isinstance(exc, openai.AuthenticationError):
        return "API 키가 올바르지 않습니다."
    if isinstance(exc, openai.PermissionDeniedError):
        return "이 키로 쓸 수 없는 모델이거나 권한이 없습니다."
    if isinstance(exc, openai.NotFoundError):
        return "이 키로 모델을 찾을 수 없습니다."
    if isinstance(exc, openai.RateLimitError):
        return "모델 사용 한도를 넘었거나 잔액이 부족합니다."
    if isinstance(exc, (TimeoutError, openai.APITimeoutError)):
        return "제한 시간을 넘겼습니다."
    if isinstance(exc, openai.APIConnectionError):
        return "모델 서버에 연결하지 못했습니다."
    return f"실행 중 오류가 났습니다({type(exc).__name__})."
