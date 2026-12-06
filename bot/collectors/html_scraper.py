from __future__ import annotations

from datetime import datetime, timezone
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import httpx

from bot.collectors.base import matches_keywords, parse_datetime
from bot.models import NewsItem, SourceConfig

DATE_TEXT_RE = re.compile(
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4}",
    re.IGNORECASE,
)
DEEPSEEK_SLUG_DATE_RE = re.compile(r"news(\d{2})(\d{2})(\d{2})")


async def collect_html(client: httpx.AsyncClient, source: SourceConfig) -> list[NewsItem]:
    resp = await client.get(source.url, timeout=20.0, follow_redirects=True)
    resp.raise_for_status()

    if source.parser == "anthropic_news":
        return _parse_anthropic_news(resp.text, source)
    if source.parser == "deepseek_news":
        return _parse_deepseek_news(resp.text, source)
    return []


def _parse_anthropic_news(html: str, source: SourceConfig) -> list[NewsItem]:
    soup = BeautifulSoup(html, "lxml")
    items: list[NewsItem] = []
    seen_urls: set[str] = set()

    ignored_slugs = {"announcements", "policy", "product", "research", "engineering", "company", "all"}

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not re.match(r"^/news/[a-zA-Z0-9_-]+$", href):
            continue
        slug = href.rsplit("/", 1)[-1].lower()
        if slug in ignored_slugs:
            continue
        full_url = urljoin("https://www.anthropic.com", href)
        if full_url in seen_urls:
            continue

        heading = anchor.find(["h1", "h2", "h3", "h4"])
        raw_text = " ".join(anchor.get_text(" ", strip=True).split())
        title = " ".join(heading.get_text(" ", strip=True).split()) if heading else raw_text
        if not title or len(title) < 12 or " " not in title:
            continue

        # Strip date/category prefix if heading wasn't isolated
        date_match = DATE_TEXT_RE.search(raw_text)
        published_at = datetime.now(timezone.utc)
        date_known = False
        if date_match:
            try:
                published_at = datetime.strptime(
                    re.sub(r"\s+", " ", date_match.group(0)), "%b %d, %Y"
                ).replace(tzinfo=timezone.utc)
                date_known = True
            except ValueError:
                try:
                    published_at = datetime.strptime(
                        re.sub(r"\s+", " ", date_match.group(0)), "%B %d, %Y"
                    ).replace(tzinfo=timezone.utc)
                    date_known = True
                except ValueError:
                    pass

        time_tag = anchor.find("time")
        if time_tag and time_tag.get("datetime"):
            published_at = parse_datetime(str(time_tag["datetime"]))
            date_known = True

        if not matches_keywords(f"{title}\n{raw_text}", source.include_keywords, source.exclude_keywords):
            continue

        seen_urls.add(full_url)
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=title[:200],
                url=full_url,
                raw_content=raw_text[:2000],
                published_at=published_at,
                date_known=date_known,
            )
        )
        if len(items) >= source.max_items:
            break

    return items


def _parse_deepseek_news(html: str, source: SourceConfig) -> list[NewsItem]:
    soup = BeautifulSoup(html, "lxml")
    items: list[NewsItem] = []
    seen_urls: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if "/news/news" not in href:
            continue
        full_url = urljoin("https://api-docs.deepseek.com", href)
        if full_url in seen_urls:
            continue

        title = " ".join(anchor.get_text(" ", strip=True).split())
        if not title or len(title) < 4 or title.lower() in {"news", "updates", "changelog"}:
            continue

        published_at = datetime.now(timezone.utc)
        slug_match = DEEPSEEK_SLUG_DATE_RE.search(href)
        if slug_match:
            yy, mm, dd = int(slug_match.group(1)), int(slug_match.group(2)), int(slug_match.group(3))
            try:
                published_at = datetime(2000 + yy, mm, dd, tzinfo=timezone.utc)
            except ValueError:
                pass

        if not matches_keywords(title, source.include_keywords, source.exclude_keywords):
            continue

        seen_urls.add(full_url)
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=f"DeepSeek: {title}" if "deepseek" not in title.lower() else title,
                url=full_url,
                raw_content=title,
                published_at=published_at,
            )
        )
        if len(items) >= source.max_items:
            break

    items.sort(key=lambda x: x.published_at, reverse=True)
    return items[: source.max_items]
