"""外部 HTTP 呼叫的共用重試邏輯（指數退避）。"""

from __future__ import annotations

import logging
import ssl
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from . import config

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class ExternalAPIError(config.DescriberError):
    pass


class _RetryableError(Exception):
    pass


def _ssl_context() -> ssl.SSLContext | bool:
    """使用作業系統憑證庫，讓企業網路的 TLS 檢查憑證也能通過驗證。"""
    try:
        import truststore
    except ImportError:
        return True
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=config.HTTP_TIMEOUT_S,
        headers={"User-Agent": config.USER_AGENT},
        follow_redirects=True,
        verify=_ssl_context(),
    )


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    what: str,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> httpx.Response:
    """送出請求；連線錯誤與 429／5xx 以指數退避重試，最多重試 MAX_RETRIES 次。"""
    extra: dict[str, Any] = {"timeout": timeout} if timeout is not None else {}
    if headers:
        extra["headers"] = headers

    async def _once() -> httpx.Response:
        try:
            response = await client.request(method, url, params=params, data=data, **extra)
        except httpx.TransportError as exc:
            raise _RetryableError(f"連線錯誤：{type(exc).__name__}") from exc
        if response.status_code in RETRYABLE_STATUS:
            raise _RetryableError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise ExternalAPIError(f"{what} 回傳 HTTP {response.status_code}：{response.text[:300]}")
        return response

    def _before_sleep(state) -> None:
        exc = state.outcome.exception() if state.outcome else None
        log.warning("%s 失敗（%s），第 %d 次重試前等待 %.1f 秒",
                    what, exc, state.attempt_number, state.next_action.sleep if state.next_action else 0)

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(config.MAX_RETRIES + 1),
            wait=wait_exponential(multiplier=config.BACKOFF_BASE_S, max=config.BACKOFF_MAX_S),
            retry=retry_if_exception_type(_RetryableError),
            before_sleep=_before_sleep,
            reraise=False,
        ):
            with attempt:
                return await _once()
    except RetryError as exc:
        last = exc.last_attempt.exception()
        raise ExternalAPIError(f"{what} 呼叫失敗（已重試 {config.MAX_RETRIES} 次）：{last}") from None
    raise AssertionError("unreachable")
