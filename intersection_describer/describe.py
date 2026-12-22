"""呼叫 Gemini 進行各方向判讀與整體彙整。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import TypeVar

import httpx
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from . import config, prompts
from .schemas import (
    FIELD_LABELS,
    SECTION_LABELS,
    DirectionDescription,
    DirectionResult,
    IntersectionSummary,
    Uncertainty,
    UncertaintyField,
)

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

RETRYABLE_CODES = {408, 429, 500, 502, 503, 504}


class GeminiError(config.DescriberError):
    pass


class SchemaMismatchError(GeminiError):
    pass


@dataclass
class ViewImage:
    kind: str
    image: bytes
    heading: float
    fov: int = config.FOV
    pitch: int = config.PITCH
    distance_m: float = 0.0
    mime_type: str = "image/jpeg"


@dataclass
class DirectionInput:
    heading: float
    compass: str
    road_name: str | None
    pano_date: str | None
    views: list[ViewImage]


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, genai_errors.APIError):
        return exc.code in RETRYABLE_CODES
    return isinstance(exc, (asyncio.TimeoutError, OSError, httpx.TransportError))


class Describer:
    def __init__(self, client, model: str, concurrency: int = config.GEMINI_CONCURRENCY) -> None:
        self._client = client
        self.model = model
        self._semaphore = asyncio.Semaphore(concurrency)
        self.usage: dict[str, int] = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}

    def _record_usage(self, response) -> None:
        self.usage["calls"] += 1
        meta = getattr(response, "usage_metadata", None)
        for key, attr in (("prompt_tokens", "prompt_token_count"), ("output_tokens", "candidates_token_count"),
                          ("total_tokens", "total_token_count")):
            value = getattr(meta, attr, None) if meta is not None else None
            if isinstance(value, int):
                self.usage[key] += value

    async def _call(self, contents: list, system_instruction: str, schema: type[BaseModel], what: str) -> str:
        cfg = types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=schema,
            media_resolution=config.GEMINI_MEDIA_RESOLUTION,
        )

        def _before_sleep(state) -> None:
            exc = state.outcome.exception() if state.outcome else None
            log.warning("%s 呼叫 Gemini 失敗（%s），第 %d 次重試", what, exc, state.attempt_number)

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(config.MAX_RETRIES + 1),
                wait=wait_exponential(multiplier=config.BACKOFF_BASE_S, max=config.BACKOFF_MAX_S),
                retry=retry_if_exception(_is_retryable),
                before_sleep=_before_sleep,
            ):
                with attempt:
                    async with self._semaphore:
                        response = await self._client.aio.models.generate_content(
                            model=self.model, contents=contents, config=cfg)
                    self._record_usage(response)
                    return response.text or ""
        except RetryError as exc:
            raise GeminiError(f"{what}：Gemini 呼叫失敗（已重試 {config.MAX_RETRIES} 次）："
                              f"{exc.last_attempt.exception()}") from None
        except genai_errors.APIError as exc:
            raise GeminiError(f"{what}：Gemini 回傳錯誤 {exc.code}：{exc.message}") from None
        raise AssertionError("unreachable")

    async def _generate(self, contents: list, system_instruction: str, schema: type[T], what: str) -> T:
        last_error: Exception | None = None
        for attempt in range(config.SCHEMA_RETRIES + 1):
            text = await self._call(contents, system_instruction, schema, what)
            try:
                return schema.model_validate_json(text)
            except (ValidationError, ValueError) as exc:
                last_error = exc
                log.warning("%s：Gemini 輸出不符 schema（第 %d 次）：%s", what, attempt + 1,
                            str(exc).splitlines()[0])
        raise SchemaMismatchError(f"{what}：Gemini 輸出不符 schema（已重試 {config.SCHEMA_RETRIES} 次）：{last_error}")

    async def describe_direction(self, intersection: str, item: DirectionInput) -> DirectionDescription:
        what = f"方向 {item.compass}（{item.heading:.0f}°）"
        log.info("%s：送出 Gemini 判讀", what)
        view_lines = [
            prompts.format_view_line(i, v.kind, compass=item.compass, distance=v.distance_m,
                                     fov=v.fov, pitch=v.pitch, heading=v.heading)
            for i, v in enumerate(item.views, start=1)
        ]
        prompt = prompts.format_direction_prompt(
            intersection=intersection, compass=item.compass, road_name=item.road_name,
            pano_date=item.pano_date, view_lines=view_lines,
        )
        contents: list = []
        for i, view in enumerate(item.views, start=1):
            contents += [f"影像 {i}", types.Part.from_bytes(data=view.image, mime_type=view.mime_type)]
        contents.append(prompt)
        description = await self._generate(contents, prompts.SYSTEM_INSTRUCTION, DirectionDescription, what)
        ensure_uncertainties(description)
        log.info("%s：判讀完成（畫面品質 %s，無法判讀 %d 項）", what,
                 description.view_quality.rating.value, len(description.uncertainties))
        return description

    async def describe_all(self, intersection: str,
                           items: list[DirectionInput]) -> list[DirectionDescription | Exception]:
        tasks = [self.describe_direction(intersection, item) for item in items]
        return await asyncio.gather(*tasks, return_exceptions=True)

    async def aggregate(self, intersection: str, directions: list[DirectionResult]) -> IntersectionSummary:
        payload = [
            {
                "方向": d.compass,
                "heading": d.heading,
                "道路名稱": d.road_name,
                "判讀結果": d.description.model_dump(mode="json"),
            }
            for d in directions if d.description is not None
        ]
        if not payload:
            raise GeminiError("沒有任何方向判讀成功，無法彙整")
        log.info("送出彙整呼叫（%d 個方向）", len(payload))
        prompt = prompts.format_aggregate_prompt(
            intersection=intersection, count=len(payload),
            directions_json=json.dumps(payload, ensure_ascii=False, indent=1),
        )
        summary = await self._generate([prompt], prompts.AGGREGATE_SYSTEM_INSTRUCTION, IntersectionSummary, "路口彙整")
        log.info("彙整完成（不一致 %d 項）", len(summary.inconsistencies))
        return summary


_REASON_RE = re.compile(rf"{config.UNREADABLE}\s*[（(]([^）)]+)[）)]")


def ensure_uncertainties(description: DirectionDescription) -> None:
    """把填寫「無法判讀」但模型未列入 uncertainties 的欄位補進清單（以欄位代碼比對）。"""
    listed = {u.field.value for u in description.uncertainties}
    for section_name, section_label in SECTION_LABELS.items():
        section = getattr(description, section_name)
        values: list[tuple[str, str, str]] = []
        for name, value in section:
            if isinstance(value, str):
                values.append((f"{section_name}.{name}", FIELD_LABELS.get(name, name), value))
        if section_name == "signs":
            values += [("signs.items", f"標誌（{s.position}）", s.content) for s in description.signs.items]
        if section_name == "lanes":
            values += [("lanes.approach_lanes", f"進場車道{lane.position}",
                        f"{lane.lane_type} {lane.movements} {lane.width_estimate}")
                       for lane in description.lanes.approach_lanes]
        for key, label, value in values:
            if config.UNREADABLE in value and key not in listed:
                match = _REASON_RE.search(value)
                description.uncertainties.append(Uncertainty(
                    field=UncertaintyField(key),
                    item=f"{section_label}－{label}",
                    reason=match.group(1) if match else value,
                ))
                listed.add(key)
