from __future__ import annotations

from datetime import datetime
import html
from zoneinfo import ZoneInfo

from bot.models import CategoryMeta, NewsItem


def _format_dt(dt: datetime, tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    return dt.astimezone(tz).strftime("%d.%m.%Y %H:%M")


def format_news_alert(
    item: NewsItem,
    categories: dict[str, CategoryMeta],
    tz_name: str = "Europe/Moscow",
) -> str:
    cat = categories.get(item.category)
    cat_badge = f"{cat.emoji} <b>{html.escape(cat.title)}</b>" if cat else f"📰 <b>{html.escape(item.category)}</b>"
    source = html.escape(item.source_name)
    title = html.escape(item.title_ru or item.title)
    url = html.escape(item.url, quote=True)
    pub_str = _format_dt(item.published_at, tz_name)

    body_text = item.summary_ru.strip()
    if not body_text and item.raw_content:
        snippet = " ".join(item.raw_content.split())
        body_text = snippet[:350] + ("..." if len(snippet) > 350 else "")

    parts = [
        f"{cat_badge} • <i>{source}</i>",
        "",
        f"<b>{title}</b>",
    ]
    if body_text:
        parts.extend(["", html.escape(body_text)])
    parts.extend(
        [
            "",
            f'🔗 <a href="{url}">Открыть источник</a>  |  🕒 {pub_str}',
        ]
    )
    return "\n".join(parts)


def format_latest_list(
    items: list[NewsItem],
    categories: dict[str, CategoryMeta],
    header_title: str,
    tz_name: str = "Europe/Moscow",
) -> list[str]:
    if not items:
        return [f"<b>{html.escape(header_title)}</b>\n\nПока нет собранных записей в этой категории."]

    blocks: list[str] = [f"<b>{html.escape(header_title)}</b>"]
    for idx, item in enumerate(items, start=1):
        cat = categories.get(item.category)
        emoji = cat.emoji if cat else "📰"
        title = html.escape(item.title_ru or item.title)
        source = html.escape(item.source_name)
        url = html.escape(item.url, quote=True)
        pub_str = _format_dt(item.published_at, tz_name)

        summary = item.summary_ru.strip()
        if summary:
            summary_preview = summary[:700] + ("..." if len(summary) > 700 else "")
            block = (
                f"{idx}. {emoji} <b><a href=\"{url}\">{title}</a></b>\n"
                f"<i>{source} • {pub_str}</i>\n"
                f"{html.escape(summary_preview)}"
            )
        else:
            block = (
                f"{idx}. {emoji} <b><a href=\"{url}\">{title}</a></b>\n"
                f"<i>{source} • {pub_str}</i>"
            )
        blocks.append(block)

    return split_html_blocks(blocks)


def format_digest(
    grouped_items: dict[str, list[NewsItem]],
    categories: dict[str, CategoryMeta],
    tz_name: str = "Europe/Moscow",
    hours: int = 24,
) -> list[str]:
    total = sum(len(v) for v in grouped_items.values())
    if total == 0:
        return [f"🗞 <b>Дайджест за последние {hours} ч.</b>\n\nНовых публикаций за этот период не найдено."]

    blocks: list[str] = [f"🗞 <b>Дайджест AI-новостей за последние {hours} ч.</b> ({total})"]

    for cat_key, cat_meta in categories.items():
        cat_items = grouped_items.get(cat_key) or []
        if not cat_items:
            continue
        lines = [f"\n{cat_meta.emoji} <b>{html.escape(cat_meta.title)}</b>"]
        for item in cat_items:
            url = html.escape(item.url, quote=True)
            title = html.escape(item.title_ru or item.title)
            source = html.escape(item.source_name)
            pub_str = _format_dt(item.published_at, tz_name)
            first_line = ""
            if item.summary_ru:
                first_line = item.summary_ru.splitlines()[0][:200]
            if first_line:
                lines.append(
                    f"• <a href=\"{url}\"><b>{title}</b></a> (<i>{source}</i>, {pub_str})\n"
                    f"  {html.escape(first_line)}"
                )
            else:
                lines.append(f"• <a href=\"{url}\"><b>{title}</b></a> (<i>{source}</i>, {pub_str})")
        blocks.append("\n".join(lines))

    return split_html_blocks(blocks)


def format_sources_status(
    statuses: list[dict[str, object]],
    categories: dict[str, CategoryMeta],
) -> list[str]:
    if not statuses:
        return ["📡 Источники ещё не опрашивались. Нажми /check для первого запуска."]

    by_cat: dict[str, list[dict[str, object]]] = {}
    for row in statuses:
        by_cat.setdefault(str(row["category"]), []).append(row)

    blocks: list[str] = ["📡 <b>Статус источников</b>"]
    for cat_key, cat_meta in categories.items():
        rows = by_cat.get(cat_key) or []
        if not rows:
            continue
        lines = [f"{cat_meta.emoji} <b>{html.escape(cat_meta.title)}</b>"]
        for row in rows:
            icon = "✅" if row["last_ok"] else "❌"
            name = html.escape(str(row["source_name"]))
            cnt = int(row["items_fetched"])
            err = str(row["last_error"] or "")
            if err:
                lines.append(f"{icon} {name} — ошибка: <code>{html.escape(err[:90])}</code>")
            else:
                lines.append(f"{icon} {name} ({cnt} шт.)")
        blocks.append("\n".join(lines))

    return split_html_blocks(blocks)


def split_html_blocks(blocks: list[str], max_len: int = 3900) -> list[str]:
    """Split logical HTML blocks into Telegram-safe message chunks without breaking tags."""
    messages: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                messages.append(current)
            if len(block) <= max_len:
                current = block
            else:
                # Truncate overly long single block cleanly
                current = block[: max_len - 3] + "..."
    if current:
        messages.append(current)
    return messages
