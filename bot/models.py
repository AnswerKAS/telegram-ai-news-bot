from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode


TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "source",
    "fbclid",
    "gclid",
}


def normalize_url(url: str) -> str:
    """Normalize URL so equivalent links across RSS mirrors and HTML scrapers dedupe cleanly."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    query_items = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS
    ]
    query = urlencode(sorted(query_items))
    return urlunparse((scheme, netloc, path, "", query, ""))


def make_item_id(url: str, fallback_key: str = "") -> str:
    """Deterministic SHA-256 item key based on normalized URL."""
    key = normalize_url(url) or fallback_key.strip()
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


@dataclass(slots=True)
class CategoryMeta:
    key: str
    title: str
    emoji: str
    description: str


@dataclass(slots=True)
class SourceConfig:
    id: str
    name: str
    category: str
    type: str
    url: str = ""
    repo: str = ""
    org: str = ""
    parser: str = ""
    enabled: bool = True
    max_items: int = 10
    include_keywords: list[str] = field(default_factory=list)
    exclude_keywords: list[str] = field(default_factory=list)
    skip_prereleases: bool = True
    significant_only: bool = False


@dataclass(slots=True)
class NewsItem:
    source_id: str
    source_name: str
    category: str
    title: str
    url: str
    raw_content: str = ""
    published_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    title_ru: str = ""
    summary_ru: str = ""
    item_id: str = ""
    date_known: bool = True

    def __post_init__(self) -> None:
        self.title = " ".join(self.title.split())
        self.url = self.url.strip()
        if not self.item_id:
            self.item_id = make_item_id(self.url, f"{self.source_id}:{self.title}")
        if self.published_at.tzinfo is None:
            self.published_at = self.published_at.replace(tzinfo=timezone.utc)


@dataclass(slots=True)
class ChatSubscription:
    chat_id: int
    chat_type: str  # private | group | supergroup | channel
    title: str
    enabled: bool
    categories: set[str]
    created_at: str
