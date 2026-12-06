from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Iterable

import aiosqlite

from bot.models import ChatSubscription, NewsItem


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS items (
    item_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    title_ru TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    raw_content TEXT NOT NULL DEFAULT '',
    summary_ru TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_category_published
    ON items (category, published_at DESC);

CREATE INDEX IF NOT EXISTS idx_items_published
    ON items (published_at DESC);

CREATE TABLE IF NOT EXISTS subscriptions (
    chat_id INTEGER PRIMARY KEY,
    chat_type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    categories_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_status (
    source_id TEXT PRIMARY KEY,
    source_name TEXT NOT NULL,
    category TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    last_ok INTEGER NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    items_fetched INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        # Lightweight migration for existing databases created before title_ru existed
        async with self._conn.execute("PRAGMA table_info(items)") as cur:
            cols = {str(r["name"]) for r in await cur.fetchall()}
        if "title_ru" not in cols:
            await self._conn.execute("ALTER TABLE items ADD COLUMN title_ru TEXT NOT NULL DEFAULT ''")
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Storage is not initialized. Call init() first.")
        return self._conn

    async def get_meta(self, key: str) -> str | None:
        async with self.conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
            return str(row["value"]) if row else None

    async def set_meta(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    async def is_seeded(self) -> bool:
        return (await self.get_meta("initial_seed_done")) == "1"

    async def mark_seeded(self) -> None:
        await self.set_meta("initial_seed_done", "1")

    async def item_exists(self, item_id: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM items WHERE item_id = ?", (item_id,)
        ) as cur:
            return (await cur.fetchone()) is not None

    async def save_item(self, item: NewsItem) -> bool:
        """Insert a news item if it does not already exist. Returns True if inserted."""
        now_iso = datetime.now(timezone.utc).isoformat()
        pub_iso = item.published_at.astimezone(timezone.utc).isoformat()
        cur = await self.conn.execute(
            """
            INSERT OR IGNORE INTO items
                (item_id, source_id, source_name, category, title, title_ru, url, raw_content, summary_ru, published_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.item_id,
                item.source_id,
                item.source_name,
                item.category,
                item.title,
                item.title_ru,
                item.url,
                item.raw_content,
                item.summary_ru,
                pub_iso,
                now_iso,
            ),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def update_summary(self, item_id: str, summary_ru: str, title_ru: str = "") -> None:
        if title_ru:
            await self.conn.execute(
                "UPDATE items SET title_ru = ?, summary_ru = ? WHERE item_id = ?",
                (title_ru, summary_ru, item_id),
            )
        else:
            await self.conn.execute(
                "UPDATE items SET summary_ru = ? WHERE item_id = ?",
                (summary_ru, item_id),
            )
        await self.conn.commit()

    async def get_recent_items(
        self,
        category: str | None = None,
        limit: int = 8,
        since_hours: int | None = None,
    ) -> list[NewsItem]:
        clauses: list[str] = []
        params: list[object] = []

        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)

        if since_hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).isoformat()
            clauses.append("published_at >= ?")
            params.append(cutoff)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM items {where_sql} "
            "ORDER BY published_at DESC, created_at DESC LIMIT ?"
        )
        params.append(limit)

        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()

        return [self._row_to_item(r) for r in rows]

    @staticmethod
    def _row_to_item(row: aiosqlite.Row) -> NewsItem:
        pub = datetime.fromisoformat(str(row["published_at"]))
        if pub.tzinfo is None:
            pub = pub.replace(tzinfo=timezone.utc)
        return NewsItem(
            item_id=str(row["item_id"]),
            source_id=str(row["source_id"]),
            source_name=str(row["source_name"]),
            category=str(row["category"]),
            title=str(row["title"]),
            title_ru=str(row["title_ru"]) if "title_ru" in row.keys() else "",
            url=str(row["url"]),
            raw_content=str(row["raw_content"]),
            summary_ru=str(row["summary_ru"]),
            published_at=pub,
        )

    async def upsert_subscription(
        self,
        chat_id: int,
        chat_type: str,
        title: str,
        default_categories: Iterable[str],
    ) -> ChatSubscription:
        existing = await self.get_subscription(chat_id)
        if existing is not None:
            await self.conn.execute(
                "UPDATE subscriptions SET chat_type = ?, title = ? WHERE chat_id = ?",
                (chat_type, title, chat_id),
            )
            await self.conn.commit()
            existing.chat_type = chat_type
            existing.title = title
            return existing

        cats = sorted(set(default_categories))
        now_iso = datetime.now(timezone.utc).isoformat()
        await self.conn.execute(
            """
            INSERT INTO subscriptions (chat_id, chat_type, title, enabled, categories_json, created_at)
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (chat_id, chat_type, title, json.dumps(cats), now_iso),
        )
        await self.conn.commit()
        return ChatSubscription(
            chat_id=chat_id,
            chat_type=chat_type,
            title=title,
            enabled=True,
            categories=set(cats),
            created_at=now_iso,
        )

    async def get_subscription(self, chat_id: int) -> ChatSubscription | None:
        async with self.conn.execute(
            "SELECT * FROM subscriptions WHERE chat_id = ?", (chat_id,)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_sub(row) if row else None

    async def list_subscriptions(self, only_enabled: bool = False) -> list[ChatSubscription]:
        sql = "SELECT * FROM subscriptions"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at ASC"
        async with self.conn.execute(sql) as cur:
            rows = await cur.fetchall()
        return [self._row_to_sub(r) for r in rows]

    async def toggle_category(self, chat_id: int, category: str) -> ChatSubscription | None:
        sub = await self.get_subscription(chat_id)
        if sub is None:
            return None
        if category in sub.categories:
            sub.categories.remove(category)
        else:
            sub.categories.add(category)
        await self.conn.execute(
            "UPDATE subscriptions SET categories_json = ? WHERE chat_id = ?",
            (json.dumps(sorted(sub.categories)), chat_id),
        )
        await self.conn.commit()
        return sub

    async def set_subscription_enabled(self, chat_id: int, enabled: bool) -> ChatSubscription | None:
        sub = await self.get_subscription(chat_id)
        if sub is None:
            return None
        sub.enabled = enabled
        await self.conn.execute(
            "UPDATE subscriptions SET enabled = ? WHERE chat_id = ?",
            (1 if enabled else 0, chat_id),
        )
        await self.conn.commit()
        return sub

    async def delete_subscription(self, chat_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def _row_to_sub(row: aiosqlite.Row) -> ChatSubscription:
        cats = set(json.loads(str(row["categories_json"])))
        return ChatSubscription(
            chat_id=int(row["chat_id"]),
            chat_type=str(row["chat_type"]),
            title=str(row["title"]),
            enabled=bool(row["enabled"]),
            categories=cats,
            created_at=str(row["created_at"]),
        )

    async def record_source_status(
        self,
        source_id: str,
        source_name: str,
        category: str,
        ok: bool,
        items_fetched: int,
        error: str = "",
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        await self.conn.execute(
            """
            INSERT INTO source_status (source_id, source_name, category, last_checked_at, last_ok, last_error, items_fetched)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                source_name = excluded.source_name,
                category = excluded.category,
                last_checked_at = excluded.last_checked_at,
                last_ok = excluded.last_ok,
                last_error = excluded.last_error,
                items_fetched = excluded.items_fetched
            """,
            (source_id, source_name, category, now_iso, 1 if ok else 0, error[:300], items_fetched),
        )
        await self.conn.commit()

    async def list_source_statuses(self) -> list[dict[str, object]]:
        async with self.conn.execute(
            "SELECT * FROM source_status ORDER BY category ASC, source_name ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]
