from __future__ import annotations

import logging
import re

import httpx

from bot.collectors.base import DEFAULT_HEADERS, fetch_article_text
from bot.config import Settings
from bot.models import NewsItem

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """Ты — технический редактор AI-новостей для разработчика, который активно использует frontier-модели (Claude, GPT, Gemini), агентские харнесы (OpenCode, Hermes Agent, Claude Code, Codex, Cline) и сильные open-source модели (GLM, DeepSeek, Qwen, Kimi, MiniMax).

Напиши короткую, плотную выжимку новости на русском языке.
Строгие правила формата:
- Отвечай только на русском (англоязычные названия моделей, метрик, харнесов и терминов оставляй в оригинале).
- Без заголовков Markdown (#), без HTML-тегов, без вводных фраз вроде «В этой статье говорится».
- 2–4 коротких буллита (каждый с «• ») с конкретикой: что вышло, ключевые фичи/метрики/контекст/лицензия/цена.
- В конце 1 короткая строка «⚡ Зачем это знать: ...» (для open-source моделей и харнесов отдельно отметь, насколько это полезно для повседневных кодинг/агентских задач в харнесах).
- Весь ответ — строго до 750 символов."""

CATEGORY_HINTS = {
    "frontier": "Категория: Frontier Labs (Anthropic / OpenAI / Google Gemini).",
    "harnesses": "Категория: Харнесы и агентские инструменты для разработки (OpenCode, Hermes, Claude Code и др.).",
    "opensource": "Категория: Open-Source модели (DeepSeek, GLM, Qwen, Kimi, MiniMax и др.) для рабочих и агентских задач.",
}


class Summarizer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.provider = settings.llm_provider.strip().lower()
        self.api_key = settings.llm_api_key.strip()
        self.model = settings.llm_model.strip()
        self.base_url = settings.llm_base_url.strip().rstrip("/")

    @property
    def enabled(self) -> bool:
        return self.provider not in {"", "none", "off", "disabled"} and bool(self.api_key)

    async def summarize(self, item: NewsItem) -> str:
        """Generate a concise Russian summary. Falls back cleanly to raw snippet if LLM unavailable."""
        if item.summary_ru:
            return item.summary_ru

        context_text = item.raw_content.strip()
        if self.enabled and self.settings.fetch_article_content and len(context_text) < 700:
            async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=15.0) as client:
                fetched = await fetch_article_text(client, item.url)
                if fetched:
                    context_text = f"{context_text}\n\n{fetched}".strip() if context_text else fetched

        if not self.enabled:
            return self._fallback_summary(context_text)

        user_prompt = (
            f"{CATEGORY_HINTS.get(item.category, '')}\n"
            f"Источник: {item.source_name}\n"
            f"Заголовок: {item.title}\n"
            f"Ссылка: {item.url}\n\n"
            f"Материал:\n{(context_text or item.title)[:5500]}"
        )

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                if self.provider == "gemini":
                    result = await self._call_gemini(client, user_prompt)
                elif self.provider == "anthropic":
                    result = await self._call_anthropic(client, user_prompt)
                elif self.provider in {"openai", "openrouter"}:
                    result = await self._call_openai_compat(client, user_prompt)
                else:
                    logger.warning("Unknown LLM_PROVIDER=%s; using fallback.", self.provider)
                    return self._fallback_summary(context_text)
            cleaned = re.sub(r"<think>.*?</think>", "", result, flags=re.DOTALL).strip()
            return cleaned[:1000] if cleaned else self._fallback_summary(context_text)
        except Exception as exc:
            logger.warning("LLM summarization failed for %s (%s): %s", item.url, self.provider, exc)
            return self._fallback_summary(context_text)

    async def _call_gemini(self, client: httpx.AsyncClient, user_prompt: str) -> str:
        model = self.model or "gemini-2.5-flash"
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={self.api_key}"
        )
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 450,
            },
        }
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return ""
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "\n".join(str(p.get("text", "")) for p in parts if p.get("text"))

    async def _call_openai_compat(self, client: httpx.AsyncClient, user_prompt: str) -> str:
        if self.base_url:
            base = self.base_url
        elif self.provider == "openrouter":
            base = "https://openrouter.ai/api/v1"
        else:
            base = "https://api.openai.com/v1"

        model = self.model or (
            "z-ai/glm-5.3-flash" if self.provider == "openrouter" else "gpt-4o-mini"
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/ai-news-bot"
            headers["X-Title"] = "AI News Telegram Bot"

        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 1000,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        return str((choices[0].get("message") or {}).get("content") or "")

    async def _call_anthropic(self, client: httpx.AsyncClient, user_prompt: str) -> str:
        model = self.model or "claude-3-5-haiku-latest"
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": 450,
            "temperature": 0.2,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp = await client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        blocks = data.get("content") or []
        return "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")

    @staticmethod
    def _fallback_summary(context_text: str) -> str:
        cleaned = " ".join(context_text.split())
        if not cleaned:
            return ""
        if len(cleaned) > 420:
            cleaned = cleaned[:417].rstrip() + "..."
        return cleaned
