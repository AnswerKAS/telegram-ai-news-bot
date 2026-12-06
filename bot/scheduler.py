from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

from bot.collectors import collect_all_sources
from bot.config import Settings
from bot.formatter import format_news_alert
from bot.models import CategoryMeta, NewsItem, SourceConfig
from bot.storage import Storage
from bot.summarizer import Summarizer, has_cyrillic

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class PollReport:
    sources_ok: int
    sources_failed: int
    new_items: int
    broadcasts_sent: int
    seeded: bool


class NewsPollingService:
    def __init__(
        self,
        bot: Bot,
        settings: Settings,
        storage: Storage,
        summarizer: Summarizer,
        categories: dict[str, CategoryMeta],
        sources: list[SourceConfig],
    ) -> None:
        self.bot = bot
        self.settings = settings
        self.storage = storage
        self.summarizer = summarizer
        self.categories = categories
        self.sources = sources
        self._lock = asyncio.Lock()

    async def run_poll(self, force_seed: bool = False) -> PollReport:
        async with self._lock:
            is_seed = force_seed or not await self.storage.is_seeded()
            logger.info("Starting poll (seed_mode=%s, sources=%d)", is_seed, len(self.sources))

            results = await collect_all_sources(self.sources, self.settings)
            sources_ok = 0
            sources_failed = 0
            new_items: list[NewsItem] = []
            seen_in_batch: set[str] = set()

            for res in results:
                if res.ok:
                    sources_ok += 1
                else:
                    sources_failed += 1
                await self.storage.record_source_status(
                    source_id=res.source.id,
                    source_name=res.source.name,
                    category=res.source.category,
                    ok=res.ok,
                    items_fetched=len(res.items),
                    error=res.error,
                )
                for idx, item in enumerate(res.items):
                    if item.item_id in seen_in_batch:
                        continue
                    seen_in_batch.add(item.item_id)
                    if is_seed and not item.date_known:
                        # Avoid undated historical feed items crowding out recent dated news
                        item.published_at = datetime.now(timezone.utc) - timedelta(days=30, minutes=idx)
                    inserted = await self.storage.save_item(item)
                    if inserted:
                        new_items.append(item)

            if is_seed:
                await self.storage.mark_seeded()
                logger.info(
                    "Initial seed complete: saved %d baseline items without broadcasting.",
                    len(new_items),
                )
                return PollReport(
                    sources_ok=sources_ok,
                    sources_failed=sources_failed,
                    new_items=len(new_items),
                    broadcasts_sent=0,
                    seeded=True,
                )

            # Deliver oldest-first so chat chronology reads naturally
            new_items.sort(key=lambda x: x.published_at)

            broadcasts_sent = 0
            subscriptions = await self.storage.list_subscriptions(only_enabled=True)

            for item in new_items:
                targets = [sub for sub in subscriptions if item.category in sub.categories]
                if not targets:
                    continue

                res_sum = await self.summarizer.summarize(item)
                if res_sum.title_ru:
                    item.title_ru = res_sum.title_ru
                if res_sum.summary_ru:
                    item.summary_ru = res_sum.summary_ru
                if res_sum.ok:
                    await self.storage.update_summary(
                        item.item_id, res_sum.summary_ru, res_sum.title_ru
                    )

                message_html = format_news_alert(item, self.categories, self.settings.timezone)

                for sub in targets:
                    sent = await self._safe_send(sub.chat_id, message_html)
                    if sent:
                        broadcasts_sent += 1
                    await asyncio.sleep(0.08)

            logger.info(
                "Poll finished: ok=%d failed=%d new=%d broadcasts=%d",
                sources_ok,
                sources_failed,
                len(new_items),
                broadcasts_sent,
            )
            return PollReport(
                sources_ok=sources_ok,
                sources_failed=sources_failed,
                new_items=len(new_items),
                broadcasts_sent=broadcasts_sent,
                seeded=False,
            )

    async def ensure_summaries(self, items: list[NewsItem], max_to_generate: int = 8) -> list[NewsItem]:
        """Concurrently generate Russian titles + summaries for unsummarized items on demand."""
        pending = [
            it for it in items
            if not (it.summary_ru and has_cyrillic(it.summary_ru))
        ][:max_to_generate]
        if not pending:
            return items

        sem = asyncio.Semaphore(4)

        async def _translate_one(it: NewsItem) -> None:
            async with sem:
                res = await self.summarizer.summarize(it)
                if res.title_ru:
                    it.title_ru = res.title_ru
                if res.summary_ru:
                    it.summary_ru = res.summary_ru
                if res.ok:
                    await self.storage.update_summary(it.item_id, res.summary_ru, res.title_ru)

        await asyncio.gather(*(_translate_one(it) for it in pending))
        return items

    async def _safe_send(self, chat_id: int, text: str) -> bool:
        for attempt in range(2):
            try:
                await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return True
            except TelegramRetryAfter as exc:
                if attempt == 0:
                    await asyncio.sleep(float(exc.retry_after) + 0.5)
                    continue
                logger.warning("RetryAfter exhausted for chat %s", chat_id)
                return False
            except TelegramForbiddenError:
                logger.warning("Bot blocked/removed from chat %s; disabling subscription.", chat_id)
                await self.storage.set_subscription_enabled(chat_id, False)
                return False
            except Exception as exc:
                logger.warning("Failed sending to chat %s: %s", chat_id, exc)
                return False
        return False
