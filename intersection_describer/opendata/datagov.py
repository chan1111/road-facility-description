"""政府資料開放平臺（data.gov.tw）資料集資源查詢與下載。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import httpx

from .. import config
from ..http_utils import ExternalAPIError, request_with_retry

log = logging.getLogger(__name__)


@dataclass
class Resource:
    format: str
    description: str
    url: str


@dataclass
class Dataset:
    dataset_id: str
    title: str
    provider: str
    resources: list[Resource]

    @property
    def page_url(self) -> str:
        return f"https://data.gov.tw/dataset/{self.dataset_id}"


async def get_dataset(client: httpx.AsyncClient, dataset_id: str) -> Dataset:
    response = await request_with_retry(client, "GET", config.DATA_GOV_DATASET_API.format(dataset_id=dataset_id),
                                        what=f"data.gov.tw 資料集 {dataset_id}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ExternalAPIError(f"data.gov.tw 資料集 {dataset_id} 回應不是 JSON") from exc
    result = payload.get("result", payload)
    resources = [
        Resource(str(d.get("resourceFormat", "")).upper(), d.get("resourceDescription", ""),
                 d.get("resourceDownloadUrl", ""))
        for d in result.get("distribution", []) if d.get("resourceDownloadUrl")
    ]
    return Dataset(dataset_id, result.get("title", dataset_id), result.get("publisher", ""), resources)


async def download(client: httpx.AsyncClient, url: str, path: Path, *, what: str) -> Path:
    """串流下載大型檔案；連線錯誤時以指數退避重試。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    last_error: Exception | None = None
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            async with client.stream("GET", url, timeout=config.OPENDATA_TIMEOUT_S) as response:
                if response.status_code >= 400:
                    raise ExternalAPIError(f"{what} 下載失敗：HTTP {response.status_code}")
                with tmp.open("wb") as fh:
                    async for chunk in response.aiter_bytes(1 << 16):
                        fh.write(chunk)
            tmp.replace(path)
            return path
        except (httpx.TransportError, ExternalAPIError) as exc:
            last_error = exc
            if attempt < config.MAX_RETRIES:
                wait = min(config.BACKOFF_BASE_S * 2 ** attempt, config.BACKOFF_MAX_S)
                log.warning("%s 下載失敗（%s），%.0f 秒後重試", what, exc, wait)
                await asyncio.sleep(wait)
    raise ExternalAPIError(f"{what} 下載失敗（已重試 {config.MAX_RETRIES} 次）：{last_error}")
