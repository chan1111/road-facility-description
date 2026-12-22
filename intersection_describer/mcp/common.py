"""MCP server 共用：SDK 相容匯入、lifespan 共用 httpx client、金鑰檢查與錯誤遮蔽。

stdio 傳輸以 stdout 傳送協定訊息，所有 log 一律寫到 stderr。
"""

from __future__ import annotations

import functools
import logging
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx

from .. import cache, config
from ..http_utils import make_client

try:  # mcp 2.x
    from mcp.server.mcpserver import Context, Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import Context, FastMCP as MCPServer, Image  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]

__all__ = ["AppContext", "Context", "Image", "MCPServer", "ToolError", "create_server", "http_of",
           "load", "safe_tool"]

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    http: httpx.AsyncClient


@asynccontextmanager
async def _lifespan(_server: Any) -> AsyncIterator[AppContext]:
    async with make_client() as http:
        yield AppContext(http=http)


def create_server(name: str, instructions: str) -> MCPServer:
    return MCPServer(name, instructions=instructions, lifespan=_lifespan)


def http_of(ctx: Context) -> httpx.AsyncClient:
    return ctx.request_context.lifespan_context.http


def load(require: Iterable[str]) -> config.Settings:
    """每次呼叫時讀取環境變數，缺金鑰時以工具錯誤回報（server 仍可啟動、列出工具）。"""
    try:
        return config.load_settings(require=tuple(require))
    except config.ConfigError as exc:
        raise ToolError(str(exc)) from None


def _secrets() -> tuple[str, ...]:
    try:
        return config.load_settings(require=()).secrets
    except config.ConfigError:
        return ()


def safe_tool(func: Callable) -> Callable:
    """將函式庫例外轉為 ToolError，訊息遮蔽金鑰；非預期例外不外洩細節以外的內容。"""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await func(*args, **kwargs)
        except ToolError as exc:
            raise ToolError(config.redact(str(exc), _secrets())) from None
        except config.DescriberError as exc:
            raise ToolError(config.redact(str(exc), _secrets())) from None
        except Exception as exc:
            log.exception("工具 %s 執行失敗", func.__name__)
            raise ToolError(config.redact(f"{type(exc).__name__}: {exc}", _secrets())) from None

    return wrapper


def setup(verbose: bool = False) -> None:
    config.setup_logging(verbose, _secrets())
    cache.configure(enabled=True)
