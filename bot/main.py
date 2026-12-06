from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.config import Settings, load_sources_config
from bot.handlers import build_router
from bot.scheduler import NewsPollingService
from bot.storage import Storage
from bot.summarizer import Summarizer


async def _register_default_channel(
    bot: Bot,
    settings: Settings,
    storage: Storage,
    category_keys: list[str],
) -> None:
    raw = settings.default_channel_id.strip()
    if not raw:
        return
    target: int | str = int(raw) if raw.lstrip("-").isdigit() else raw
    try:
        chat_info = await bot.get_chat(target)
        await storage.upsert_subscription(
            chat_id=chat_info.id,
            chat_type=str(chat_info.type),
            title=chat_info.title or chat_info.username or str(chat_info.id),
            default_categories=category_keys,
        )
        logging.getLogger(__name__).info(
            "Registered DEFAULT_CHANNEL_ID=%s (%s)", chat_info.id, chat_info.title
        )
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Could not register DEFAULT_CHANNEL_ID=%s: %s", raw, exc
        )


async def _set_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Запуск и подписка на новости"),
            BotCommand(command="latest", description="Свежие новости по категориям"),
            BotCommand(command="digest", description="Дайджест за последние 24 часа"),
            BotCommand(command="settings", description="Настроить категории и авто-рассылку"),
            BotCommand(command="sources", description="Статус источников"),
            BotCommand(command="check", description="Проверить новости прямо сейчас"),
            BotCommand(command="bind", description="Привязать Telegram-канал или группу"),
            BotCommand(command="channels", description="Список подключённых чатов и каналов"),
            BotCommand(command="help", description="Справка по командам"),
        ]
    )


async def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    logger = logging.getLogger(__name__)

    categories, sources = load_sources_config(settings.sources_file)
    logger.info(
        "Loaded %d categories and %d enabled sources from %s",
        len(categories),
        len(sources),
        settings.sources_file,
    )

    storage = Storage(settings.db_path)
    await storage.init()

    bot = Bot(token=settings.telegram_bot_token)
    summarizer = Summarizer(settings)
    polling_service = NewsPollingService(
        bot=bot,
        settings=settings,
        storage=storage,
        summarizer=summarizer,
        categories=categories,
        sources=sources,
    )

    dp = Dispatcher()
    dp.include_router(build_router(settings, storage, polling_service, categories))

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        polling_service.run_poll,
        trigger="interval",
        minutes=max(2, settings.poll_interval_minutes),
        id="news_poll",
        max_instances=1,
        coalesce=True,
    )

    await _set_bot_commands(bot)
    await _register_default_channel(bot, settings, storage, list(categories.keys()))

    scheduler.start()

    # Kick off initial poll/seed in the background so Telegram responds immediately
    initial_task = asyncio.create_task(polling_service.run_poll())

    try:
        logger.info("Bot polling started.")
        await dp.start_polling(bot)
    finally:
        initial_task.cancel()
        scheduler.shutdown(wait=False)
        await storage.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
