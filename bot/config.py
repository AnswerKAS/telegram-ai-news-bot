from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from bot.models import CategoryMeta, SourceConfig


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = Field(..., alias="TELEGRAM_BOT_TOKEN")
    admin_user_ids_raw: str = Field("", alias="ADMIN_USER_IDS")
    allowed_user_ids_raw: str = Field("", alias="ALLOWED_USER_IDS")
    default_channel_id: str = Field("", alias="DEFAULT_CHANNEL_ID")

    llm_provider: str = Field("openrouter", alias="LLM_PROVIDER")
    llm_api_key: str = Field("", alias="LLM_API_KEY")
    llm_model: str = Field("qwen/qwen3.7-flash", alias="LLM_MODEL")
    llm_base_url: str = Field("https://openrouter.ai/api/v1", alias="LLM_BASE_URL")

    poll_interval_minutes: int = Field(15, alias="POLL_INTERVAL_MINUTES")
    fetch_article_content: bool = Field(True, alias="FETCH_ARTICLE_CONTENT")
    github_token: str = Field("", alias="GITHUB_TOKEN")
    hf_token: str = Field("", alias="HF_TOKEN")

    db_path: str = Field("data/bot.db", alias="DB_PATH")
    sources_file: str = Field("sources.yaml", alias="SOURCES_FILE")
    log_level: str = Field("INFO", alias="LOG_LEVEL")
    timezone: str = Field("Europe/Moscow", alias="TIMEZONE")

    @staticmethod
    def _parse_int_set(raw: str) -> set[int]:
        result: set[int] = set()
        for part in raw.split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            try:
                result.add(int(cleaned))
            except ValueError:
                continue
        return result

    @property
    def admin_user_ids(self) -> set[int]:
        return self._parse_int_set(self.admin_user_ids_raw)

    @property
    def allowed_user_ids(self) -> set[int]:
        return self._parse_int_set(self.allowed_user_ids_raw)


def load_sources_config(path: str | Path) -> tuple[dict[str, CategoryMeta], list[SourceConfig]]:
    raw_data: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}

    categories: dict[str, CategoryMeta] = {}
    for key, meta in (raw_data.get("categories") or {}).items():
        categories[key] = CategoryMeta(
            key=key,
            title=str(meta.get("title", key)),
            emoji=str(meta.get("emoji", "📰")),
            description=str(meta.get("description", "")),
        )

    sources: list[SourceConfig] = []
    for entry in raw_data.get("sources") or []:
        if not entry.get("enabled", True):
            continue
        sources.append(
            SourceConfig(
                id=str(entry["id"]),
                name=str(entry["name"]),
                category=str(entry["category"]),
                type=str(entry["type"]),
                url=str(entry.get("url", "")),
                repo=str(entry.get("repo", "")),
                org=str(entry.get("org", "")),
                parser=str(entry.get("parser", "")),
                enabled=bool(entry.get("enabled", True)),
                max_items=int(entry.get("max_items", 10)),
                include_keywords=[str(k).lower() for k in (entry.get("include_keywords") or [])],
                exclude_keywords=[str(k).lower() for k in (entry.get("exclude_keywords") or [])],
                skip_prereleases=bool(entry.get("skip_prereleases", True)),
                significant_only=bool(entry.get("significant_only", False)),
            )
        )

    return categories, sources
