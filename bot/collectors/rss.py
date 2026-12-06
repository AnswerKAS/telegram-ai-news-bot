from __future__ import annotations

import feedparser
import httpx

from bot.collectors.base import clean_html_text, matches_keywords, parse_datetime
from bot.models import NewsItem, SourceConfig


async def collect_rss(client: httpx.AsyncClient, source: SourceConfig) -> list[NewsItem]:
    resp = await client.get(source.url, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()

    parsed = feedparser.parse(resp.text)
    items: list[NewsItem] = []

    for entry in parsed.entries:
        title = str(entry.get("title") or "").strip()
        link = str(entry.get("link") or "").strip()
        if not title or not link:
            continue

        raw_parts: list[str] = []
        if entry.get("summary"):
            raw_parts.append(str(entry["summary"]))
        for content_block in entry.get("content") or []:
            val = content_block.get("value")
            if val:
                raw_parts.append(str(val))

        raw_text = clean_html_text("\n".join(raw_parts), max_chars=4000)

        tag_terms = " ".join(
            str(t.get("term", "")) for t in (entry.get("tags") or []) if isinstance(t, dict)
        )
        filter_blob = f"{title}\n{tag_terms}\n{raw_text[:800]}"
        if not matches_keywords(filter_blob, source.include_keywords, source.exclude_keywords):
            continue

        published = (
            entry.get("published_parsed")
            or entry.get("updated_parsed")
            or entry.get("published")
            or entry.get("updated")
        )
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=title,
                url=link,
                raw_content=raw_text,
                published_at=parse_datetime(published),
                date_known=published is not None,
            )
        )
        if len(items) >= source.max_items:
            break

    return items
