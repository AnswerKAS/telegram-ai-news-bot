from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging

import httpx

from bot.collectors.base import DEFAULT_HEADERS
from bot.collectors.github_releases import collect_github_releases
from bot.collectors.html_scraper import collect_html
from bot.collectors.huggingface import collect_huggingface_org
from bot.collectors.rss import collect_rss
from bot.config import Settings
from bot.models import NewsItem, SourceConfig

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SourceFetchResult:
    source: SourceConfig
    items: list[NewsItem]
    ok: bool
    error: str = ""


async def collect_source(
    client: httpx.AsyncClient,
    source: SourceConfig,
    settings: Settings,
) -> SourceFetchResult:
    try:
        if source.type == "rss":
            items = await collect_rss(client, source)
        elif source.type == "github_releases":
            items = await collect_github_releases(client, source, settings.github_token)
        elif source.type == "huggingface_org":
            items = await collect_huggingface_org(client, source, settings.hf_token)
        elif source.type == "html":
            items = await collect_html(client, source)
        else:
            raise ValueError(f"Unsupported source type: {source.type}")
        return SourceFetchResult(source=source, items=items, ok=True)
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        logger.warning("Failed to collect %s (%s): %s", source.id, source.type, err_msg)
        return SourceFetchResult(source=source, items=[], ok=False, error=err_msg)


async def collect_all_sources(
    sources: list[SourceConfig],
    settings: Settings,
    concurrency: int = 6,
) -> list[SourceFetchResult]:
    semaphore = asyncio.Semaphore(concurrency)

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=25.0) as client:
        async def _run(src: SourceConfig) -> SourceFetchResult:
            async with semaphore:
                return await collect_source(client, src, settings)

        results = await asyncio.gather(*(_run(s) for s in sources))
    return list(results)
