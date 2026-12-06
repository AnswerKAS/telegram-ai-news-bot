from __future__ import annotations

import logging
import re

import feedparser
import httpx

from bot.collectors.base import clean_html_text, matches_keywords, parse_datetime
from bot.models import NewsItem, SourceConfig

logger = logging.getLogger(__name__)

PRERELEASE_RE = re.compile(
    r"(?:^|[-._+])(alpha|beta|rc\d*|canary|nightly|dev|pre|preview|snapshot|insiders)(?:[-._+\d]|$)",
    re.IGNORECASE,
)
SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")
MAJOR_NOTES_RE = re.compile(
    r"(?:#+\s*(?:features|what's new|highlights|breaking|added|major)|breaking change)",
    re.IGNORECASE,
)


def is_prerelease_tag(tag: str) -> bool:
    return bool(PRERELEASE_RE.search(tag))


def is_significant_release(tag: str, title: str, body: str) -> bool:
    """Filter out tiny patch bumps for ultra-frequent repos while keeping meaningful releases."""
    match = SEMVER_RE.search(tag) or SEMVER_RE.search(title)
    if match:
        patch = match.group(3)
        if patch is None or patch == "0":
            return True
    cleaned_body = body.strip()
    if len(cleaned_body) >= 600:
        return True
    if MAJOR_NOTES_RE.search(cleaned_body) and len(cleaned_body) >= 200:
        return True
    return False


async def collect_github_releases(
    client: httpx.AsyncClient,
    source: SourceConfig,
    github_token: str = "",
) -> list[NewsItem]:
    if not source.repo:
        return []

    api_url = f"https://api.github.com/repos/{source.repo}/releases"
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    try:
        resp = await client.get(
            api_url,
            params={"per_page": max(source.max_items * 3, 15)},
            headers=headers,
            timeout=20.0,
        )
        if resp.status_code == 200:
            return _parse_github_api_releases(resp.json(), source)
        if resp.status_code in {403, 429}:
            logger.warning(
                "GitHub API rate-limited for %s (HTTP %s); falling back to Atom feed.",
                source.repo,
                resp.status_code,
            )
            return await _collect_github_atom(client, source)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("GitHub API failed for %s (%s); trying Atom fallback.", source.repo, exc)
        return await _collect_github_atom(client, source)

    return []


def _parse_github_api_releases(releases: list[dict], source: SourceConfig) -> list[NewsItem]:
    items: list[NewsItem] = []
    for rel in releases:
        if rel.get("draft"):
            continue
        tag = str(rel.get("tag_name") or "").strip()
        if source.skip_prereleases and (rel.get("prerelease") or is_prerelease_tag(tag)):
            continue

        rel_name = str(rel.get("name") or tag).strip()
        title = rel_name if tag in rel_name else f"{rel_name} ({tag})"
        if source.name.lower() not in title.lower():
            title = f"{source.name} {title}"

        url = str(rel.get("html_url") or "").strip()
        body = str(rel.get("body") or "").strip()
        if not url:
            continue

        if source.significant_only and not is_significant_release(tag, rel_name, body):
            continue

        if not matches_keywords(f"{title}\n{body[:1000]}", source.include_keywords, source.exclude_keywords):
            continue

        published = rel.get("published_at") or rel.get("created_at")
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=title,
                url=url,
                raw_content=body[:4500],
                published_at=parse_datetime(published),
            )
        )
        if len(items) >= source.max_items:
            break
    return items


async def _collect_github_atom(client: httpx.AsyncClient, source: SourceConfig) -> list[NewsItem]:
    atom_url = f"https://github.com/{source.repo}/releases.atom"
    resp = await client.get(atom_url, timeout=20.0, follow_redirects=True)
    resp.raise_for_status()
    parsed = feedparser.parse(resp.text)

    items: list[NewsItem] = []
    for entry in parsed.entries:
        raw_title = str(entry.get("title") or "").strip()
        link = str(entry.get("link") or "").strip()
        if not raw_title or not link:
            continue

        tag = link.rstrip("/").split("/")[-1]
        if source.skip_prereleases and (is_prerelease_tag(tag) or is_prerelease_tag(raw_title)):
            continue

        content_list = entry.get("content") or []
        raw_html = str(content_list[0].get("value", "")) if content_list else str(entry.get("summary") or "")
        body = clean_html_text(raw_html, max_chars=4500)

        if source.significant_only and not is_significant_release(tag, raw_title, body):
            continue

        title = raw_title if source.name.lower() in raw_title.lower() else f"{source.name} {raw_title}"
        if not matches_keywords(f"{title}\n{body[:1000]}", source.include_keywords, source.exclude_keywords):
            continue

        published = entry.get("updated_parsed") or entry.get("published_parsed") or entry.get("updated")
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=title,
                url=link,
                raw_content=body,
                published_at=parse_datetime(published),
            )
        )
        if len(items) >= source.max_items:
            break
    return items
