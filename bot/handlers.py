from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from bot.config import Settings
from bot.formatter import format_digest, format_latest_list, format_sources_status
from bot.models import CategoryMeta, ChatSubscription
from bot.scheduler import NewsPollingService
from bot.storage import Storage
from bot.summarizer import has_cyrillic

logger = logging.getLogger(__name__)

BTN_FRONTIER = "🏛 Frontier"
BTN_HARNESSES = "🛠 Харнесы"
BTN_OPENSOURCE = "🔓 Open-Source"
BTN_DIGEST = "🗞 Дайджест 24ч"
BTN_SETTINGS = "⚙️ Подписки"
BTN_SOURCES = "📡 Источники"


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_FRONTIER), KeyboardButton(text=BTN_HARNESSES)],
            [KeyboardButton(text=BTN_OPENSOURCE), KeyboardButton(text=BTN_DIGEST)],
            [KeyboardButton(text=BTN_SETTINGS), KeyboardButton(text=BTN_SOURCES)],
        ],
        resize_keyboard=True,
    )


def latest_inline_keyboard(categories: dict[str, CategoryMeta]) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🔥 Все категории", callback_data="latest:all")]]
    for key, meta in categories.items():
        rows.append(
            [InlineKeyboardButton(text=f"{meta.emoji} {meta.title}", callback_data=f"latest:{key}")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def settings_inline_keyboard(
    sub: ChatSubscription,
    categories: dict[str, CategoryMeta],
    target_chat_id: int | None = None,
) -> InlineKeyboardMarkup:
    chat_ref = target_chat_id if target_chat_id is not None else sub.chat_id
    rows: list[list[InlineKeyboardButton]] = []
    for key, meta in categories.items():
        mark = "✅" if key in sub.categories else "❌"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {meta.emoji} {meta.title}",
                    callback_data=f"toggle_cat:{chat_ref}:{key}",
                )
            ]
        )
    status_btn = (
        "⏸ Поставить авто-рассылку на паузу"
        if sub.enabled
        else "▶️ Возобновить авто-рассылку"
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=status_btn,
                callback_data=f"toggle_en:{chat_ref}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_router(
    settings: Settings,
    storage: Storage,
    polling: NewsPollingService,
    categories: dict[str, CategoryMeta],
) -> Router:
    router = Router()

    def is_allowed(user_id: int | None) -> bool:
        if not settings.allowed_user_ids:
            return True
        return user_id in settings.allowed_user_ids

    def is_admin(user_id: int | None) -> bool:
        if not settings.admin_user_ids:
            return is_allowed(user_id)
        return user_id in settings.admin_user_ids

    async def send_chunks(message: Message, chunks: list[str], reply_markup=None) -> None:
        for i, chunk in enumerate(chunks):
            await message.answer(
                chunk,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=reply_markup if i == len(chunks) - 1 else None,
            )

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Доступ к этому боту ограничен.")
            return

        chat = message.chat
        title = chat.title or chat.full_name or str(chat.id)
        await storage.upsert_subscription(
            chat_id=chat.id,
            chat_type=chat.type,
            title=title,
            default_categories=categories.keys(),
        )

        cat_lines = "\n".join(
            f"{m.emoji} <b>{html.escape(m.title)}</b> — {html.escape(m.description)}"
            for m in categories.values()
        )
        llm_status = (
            f"включён ({html.escape(settings.llm_provider)} / {html.escape(settings.llm_model)})"
            if polling.summarizer.enabled
            else "выключен (оригинальные анонсы)"
        )
        text = (
            "👋 <b>Привет! Я AI News Bot.</b>\n\n"
            "Автоматически отслеживаю новости, релизы моделей и обновления харнесов, "
            "делаю короткую выжимку на русском и присылаю сразу по выходу:\n\n"
            f"{cat_lines}\n\n"
            f"🧠 ИИ-пересказ: <i>{llm_status}</i>\n"
            f"⏱ Проверка источников: каждые <b>{settings.poll_interval_minutes} мин.</b>\n\n"
            "Ты уже подписан на все категории. Управлять рубриками можно через /settings, "
            "а привязать канал или группу — через /bind."
        )
        await message.answer(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=main_reply_keyboard() if chat.type == "private" else None,
        )

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        text = (
            "📚 <b>Команды бота</b>\n\n"
            "/latest — свежие новости (выбор категории)\n"
            "/digest [часы] — сводка по категориям (по умолчанию 24 ч.)\n"
            "/settings — настроить категории и паузу для этого чата\n"
            "/sources — статус всех источников и последнего опроса\n"
            "/check — принудительно проверить источники прямо сейчас\n"
            "/subscribe — подписать текущую группу на рассылку\n"
            "/bind &lt;@channel или -100...&gt; — привязать Telegram-канал/группу\n"
            "/unbind &lt;chat_id&gt; — отвязать канал/группу\n"
            "/channels — список всех активных подписок и каналов"
        )
        await message.answer(text, parse_mode=ParseMode.HTML)

    @router.message(Command("latest"))
    async def cmd_latest(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        await message.answer(
            "Выбери категорию свежих новостей:",
            reply_markup=latest_inline_keyboard(categories),
        )

    async def _send_category_latest(message: Message, cat_key: str) -> None:
        if cat_key == "all":
            header = "🔥 Последние AI-новости (все категории)"
            items = await storage.get_recent_items(category=None, limit=8)
        else:
            meta = categories.get(cat_key)
            header = f"{meta.emoji} {meta.title} — последние новости" if meta else cat_key
            items = await storage.get_recent_items(category=cat_key, limit=6)

        if items and polling.summarizer.enabled and any(
            not (it.summary_ru and has_cyrillic(it.summary_ru)) for it in items
        ):
            wait_msg = await message.answer("⏳ Перевожу и готовлю краткую выжимку на русском...")
            await polling.ensure_summaries(items, max_to_generate=len(items))
            try:
                await wait_msg.delete()
            except Exception:
                pass

        chunks = format_latest_list(items, categories, header, settings.timezone)
        await send_chunks(message, chunks)

    @router.message(F.text == BTN_FRONTIER)
    async def btn_frontier(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        await _send_category_latest(message, "frontier")

    @router.message(F.text == BTN_HARNESSES)
    async def btn_harnesses(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        await _send_category_latest(message, "harnesses")

    @router.message(F.text == BTN_OPENSOURCE)
    async def btn_opensource(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        await _send_category_latest(message, "opensource")

    @router.callback_query(F.data.startswith("latest:"))
    async def cb_latest(callback: CallbackQuery) -> None:
        if not is_allowed(callback.from_user.id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        cat_key = (callback.data or "latest:all").split(":", 1)[1]
        await callback.answer()
        if callback.message:
            await _send_category_latest(callback.message, cat_key)

    @router.message(Command("digest"))
    @router.message(F.text == BTN_DIGEST)
    async def cmd_digest(message: Message, command: CommandObject | None = None) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        hours = 24
        if command and command.args:
            try:
                hours = max(1, min(168, int(command.args.strip())))
            except ValueError:
                pass

        grouped: dict[str, list] = {}
        flat_items = []
        for cat_key in categories:
            cat_items = await storage.get_recent_items(
                category=cat_key, limit=5, since_hours=hours
            )
            grouped[cat_key] = cat_items
            flat_items.extend(cat_items)

        if flat_items and polling.summarizer.enabled and any(
            not (it.summary_ru and has_cyrillic(it.summary_ru)) for it in flat_items
        ):
            wait_msg = await message.answer("⏳ Перевожу дайджест на русский...")
            await polling.ensure_summaries(flat_items, max_to_generate=len(flat_items))
            try:
                await wait_msg.delete()
            except Exception:
                pass

        chunks = format_digest(grouped, categories, settings.timezone, hours=hours)
        await send_chunks(message, chunks)

    @router.message(Command("settings"))
    @router.message(F.text == BTN_SETTINGS)
    async def cmd_settings(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        chat = message.chat
        sub = await storage.upsert_subscription(
            chat_id=chat.id,
            chat_type=chat.type,
            title=chat.title or chat.full_name or str(chat.id),
            default_categories=categories.keys(),
        )
        status = "🟢 Активна" if sub.enabled else "⏸ На паузе"
        await message.answer(
            f"⚙️ <b>Настройки подписки</b>\nАвто-рассылка: {status}\n\nВыбери нужные рубрики:",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_inline_keyboard(sub, categories),
        )

    @router.callback_query(F.data.startswith("toggle_cat:"))
    async def cb_toggle_cat(callback: CallbackQuery) -> None:
        if not is_allowed(callback.from_user.id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        if len(parts) != 3:
            await callback.answer()
            return
        target_chat_id = int(parts[1])
        cat_key = parts[2]
        if callback.message and target_chat_id != callback.message.chat.id and not is_admin(callback.from_user.id):
            await callback.answer("Нужны права администратора", show_alert=True)
            return

        sub = await storage.toggle_category(target_chat_id, cat_key)
        if sub is None:
            await callback.answer("Подписка не найдена", show_alert=True)
            return
        await callback.answer("Обновлено")
        if callback.message:
            status = "🟢 Активна" if sub.enabled else "⏸ На паузе"
            await callback.message.edit_text(
                f"⚙️ <b>Настройки подписки ({html.escape(sub.title)})</b>\nАвто-рассылка: {status}\n\nВыбери нужные рубрики:",
                parse_mode=ParseMode.HTML,
                reply_markup=settings_inline_keyboard(sub, categories, target_chat_id),
            )

    @router.callback_query(F.data.startswith("toggle_en:"))
    async def cb_toggle_en(callback: CallbackQuery) -> None:
        if not is_allowed(callback.from_user.id):
            await callback.answer("Нет доступа", show_alert=True)
            return
        parts = (callback.data or "").split(":")
        if len(parts) != 2:
            await callback.answer()
            return
        target_chat_id = int(parts[1])
        if callback.message and target_chat_id != callback.message.chat.id and not is_admin(callback.from_user.id):
            await callback.answer("Нужны права администратора", show_alert=True)
            return

        current = await storage.get_subscription(target_chat_id)
        if current is None:
            await callback.answer("Подписка не найдена", show_alert=True)
            return
        sub = await storage.set_subscription_enabled(target_chat_id, not current.enabled)
        if sub is None:
            await callback.answer()
            return
        await callback.answer("Обновлено")
        if callback.message:
            status = "🟢 Активна" if sub.enabled else "⏸ На паузе"
            await callback.message.edit_text(
                f"⚙️ <b>Настройки подписки ({html.escape(sub.title)})</b>\nАвто-рассылка: {status}\n\nВыбери нужные рубрики:",
                parse_mode=ParseMode.HTML,
                reply_markup=settings_inline_keyboard(sub, categories, target_chat_id),
            )

    @router.message(Command("sources"))
    @router.message(F.text == BTN_SOURCES)
    async def cmd_sources(message: Message) -> None:
        if not is_allowed(message.from_user.id if message.from_user else None):
            return
        statuses = await storage.list_source_statuses()
        chunks = format_sources_status(statuses, categories)
        await send_chunks(message, chunks)

    @router.message(Command("check"))
    async def cmd_check(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Команда доступна только администратору.")
            return
        status_msg = await message.answer("🔄 Проверяю все источники...")
        report = await polling.run_poll()
        text = (
            "✅ <b>Проверка завершена</b>\n"
            f"• Источников OK: <b>{report.sources_ok}</b>\n"
            f"• С ошибками: <b>{report.sources_failed}</b>\n"
            f"• Новых записей: <b>{report.new_items}</b>\n"
            f"• Отправлено уведомлений: <b>{report.broadcasts_sent}</b>"
        )
        await status_msg.edit_text(text, parse_mode=ParseMode.HTML)

    @router.message(Command("subscribe"))
    async def cmd_subscribe(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Только администратор может подписывать группы.")
            return
        chat = message.chat
        sub = await storage.upsert_subscription(
            chat_id=chat.id,
            chat_type=chat.type,
            title=chat.title or chat.full_name or str(chat.id),
            default_categories=categories.keys(),
        )
        await message.answer(
            f"✅ Чат <b>{html.escape(sub.title)}</b> (<code>{sub.chat_id}</code>) подписан на рассылку.",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_inline_keyboard(sub, categories),
        )

    @router.message(Command("bind"))
    async def cmd_bind(message: Message, command: CommandObject) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Команда доступна только администратору.")
            return
        target_raw = (command.args or "").strip()
        if not target_raw:
            await message.answer(
                "Использование: <code>/bind @my_channel</code> или <code>/bind -1001234567890</code>\n"
                "Предварительно добавь бота администратором в канал или группу.",
                parse_mode=ParseMode.HTML,
            )
            return

        target: int | str = int(target_raw) if target_raw.lstrip("-").isdigit() else target_raw
        try:
            chat_info = await message.bot.get_chat(target)
        except Exception as exc:
            await message.answer(
                f"❌ Не удалось найти чат <code>{html.escape(target_raw)}</code>: "
                f"<code>{html.escape(str(exc))}</code>\n"
                "Убедись, что бот добавлен в канал/группу с правами на публикацию.",
                parse_mode=ParseMode.HTML,
            )
            return

        sub = await storage.upsert_subscription(
            chat_id=chat_info.id,
            chat_type=str(chat_info.type),
            title=chat_info.title or chat_info.username or str(chat_info.id),
            default_categories=categories.keys(),
        )
        await message.answer(
            f"✅ Канал/группа <b>{html.escape(sub.title)}</b> (<code>{sub.chat_id}</code>) привязана!\n"
            "Настрой категории, которые туда отправлять:",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_inline_keyboard(sub, categories, sub.chat_id),
        )

    @router.message(Command("unbind"))
    async def cmd_unbind(message: Message, command: CommandObject) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Команда доступна только администратору.")
            return
        raw = (command.args or "").strip()
        if not raw or not raw.lstrip("-").isdigit():
            await message.answer("Использование: <code>/unbind -1001234567890</code>", parse_mode=ParseMode.HTML)
            return
        removed = await storage.delete_subscription(int(raw))
        if removed:
            await message.answer(f"🗑 Подписка <code>{raw}</code> удалена.", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"Подписка <code>{raw}</code> не найдена.", parse_mode=ParseMode.HTML)

    @router.message(Command("channels"))
    async def cmd_channels(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            await message.answer("⛔ Команда доступна только администратору.")
            return
        subs = await storage.list_subscriptions(only_enabled=False)
        if not subs:
            await message.answer("Пока нет ни одной подписки.")
            return
        lines = ["📋 <b>Подписанные чаты и каналы</b>\n"]
        for s in subs:
            icon = "🟢" if s.enabled else "⏸"
            cats = ", ".join(sorted(s.categories)) or "нет"
            lines.append(
                f"{icon} <b>{html.escape(s.title)}</b> ({html.escape(s.chat_type)})\n"
                f"   ID: <code>{s.chat_id}</code> | Категории: <i>{html.escape(cats)}</i>"
            )
        await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)

    return router
