from __future__ import annotations

from calendar import timegm
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import re
import time
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import httpx

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AINewsTelegramBot/1.0; +https://github.com/ai-news-bot)"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_html_text(raw_html: str, max_chars: int = 4000) -> str:
    """Strip HTML markup and collapse whitespace."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned[:max_chars]


def matches_keywords(
    text: str,
    include_keywords: list[str],
    exclude_keywords: list[str],
) -> bool:
    haystack = text.lower()
    if exclude_keywords and any(kw in haystack for kw in exclude_keywords):
        return False
    if include_keywords and not any(kw in haystack for kw in include_keywords):
        return False
    return True


def parse_datetime(value: object) -> datetime:
    """Parse feedparser struct_time, ISO-8601, or RFC 2822 strings into UTC datetime."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, time.struct_time):
        return datetime.fromtimestamp(timegm(value), tz=timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return datetime.now(timezone.utc)
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(raw)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc)


async def fetch_article_text(
    client: httpx.AsyncClient,
    url: str,
    max_chars: int = 5500,
) -> str:
    """Fetch full text of an article or Hugging Face model README for richer LLM summaries."""
    if not url:
        return ""

    target_url = url
    parsed = urlparse(url)

    # For Hugging Face model pages, fetch the raw README.md directly
    if parsed.netloc.lower() in {"huggingface.co", "www.huggingface.co"}:
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) == 2 and parts[0] not in {"blog", "papers", "spaces", "datasets"}:
            target_url = f"https://huggingface.co/{parts[0]}/{parts[1]}/raw/main/README.md"

    try:
        resp = await client.get(target_url, timeout=15.0, follow_redirects=True)
        if resp.status_code != 200:
            return ""
        content_type = resp.headers.get("content-type", "").lower()
        if target_url.endswith("README.md") or "text/plain" in content_type or "markdown" in content_type:
            text = re.sub(r"^---\s*\n.*?\n---\s*\n", "", resp.text, count=1, flags=re.DOTALL)
            return text.strip()[:max_chars]
        if "text/html" not in content_type and "xhtml" not in content_type:
            return ""

        soup = BeautifulSoup(resp.text, "lxml")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside"]):
            tag.decompose()
        main = soup.find("article") or soup.find("main") or soup.body
        if main is None:
            return ""
        text = main.get_text(separator="\n")
        lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
        cleaned = "\n".join(line for line in lines if len(line) > 2)
        return cleaned[:max_chars]
    except Exception as exc:
        logger.debug("Could not fetch article content from %s: %s", target_url, exc)
        return ""
