from __future__ import annotations

from dataclasses import dataclass
import logging
import re

import httpx

from bot.collectors.base import DEFAULT_HEADERS, fetch_article_text
from bot.config import Settings
from bot.models import NewsItem

logger = logging.getLogger(__name__)

CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
TITLE_LINE_RE = re.compile(r"^(?:TITLE_RU|ЗАГОЛОВОК)\s*:\s*(.+)$", re.IGNORECASE)

SYSTEM_PROMPT = """Ты — технический редактор AI-новостей для разработчика, который активно использует frontier-модели (Claude, GPT, Gemini), агентские харнесы (OpenCode, Hermes Agent, Claude Code, Codex, Cline) и сильные open-source модели (GLM, DeepSeek, Qwen, Kimi, MiniMax).

Переведи заголовок на русский и напиши короткую, плотную выжимку новости на русском языке.
Строгие правила формата:
- Отвечай ТОЛЬКО на русском языке (названия моделей, метрик, харнесов и IT-термины вроде MCP, SDK, MoE, CLI оставляй в оригинале).
- Первая строка строго: TITLE_RU: <естественный перевод заголовка на русский>
- Со следующей строки — 2–3 коротких буллита (каждый с «• ») с конкретикой: что вышло, ключевые фичи/метрики/контекст/лицензия/цена.
- Последняя строка: «⚡ Зачем это знать: ...» (1 короткое предложение; для open-source моделей и харнесов отметь пользу для повседневных кодинг/агентских задач).
- Без заголовков Markdown (#), без HTML-тегов, без **жирного** Markdown, без вводных фраз вроде «В этой статье говорится».
- Вся выжимка (без строки TITLE_RU) — строго до 650 символов."""

CATEGORY_HINTS = {
    "frontier": "Категория: Frontier Labs (Anthropic / OpenAI / Google Gemini).",
    "harnesses": "Категория: Харнесы и агентские инструменты для разработки (OpenCode, Hermes, Claude Code и др.).",
    "opensource": "Категория: Open-Source модели (DeepSeek, GLM, Qwen, Kimi, MiniMax и др.) для рабочих и агентских задач.",
}


@dataclass(slots=True)
class SummaryResult:
    title_ru: str
    summary_ru: str
    ok: bool  # True only when LLM succeeded and produced real Russian text


def has_cyrillic(text: str) -> bool:
    return len(CYRILLIC_RE.findall(text)) >= 12


def parse_llm_output(raw_text: str) -> tuple[str, str]:
    """Extract TITLE_RU line and clean summary body."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    lines = [line.rstrip() for line in cleaned.splitlines()]

    title_ru = ""
    body_lines: list[str] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx < 3 and not title_ru:
            m = TITLE_LINE_RE.match(stripped)
            if m:
                title_ru = m.group(1).strip().strip('"«»*')
                continue
        if stripped.lower() in {"пустая строка", "(пустая строка)"}:
            continue
        if stripped.startswith(("- ", "* ")):
            stripped = "• " + stripped[2:].strip()
        body_lines.append(stripped)

    summary_ru = "\n".join(body_lines).strip()
    summary_ru = re.sub(r"\n{3,}", "\n\n", summary_ru)
    return title_ru[:220], summary_ru[:900]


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

    async def summarize(self, item: NewsItem) -> SummaryResult:
        """Generate Russian title + summary. Never marks English fallback as ok=True."""
        if item.summary_ru and has_cyrillic(item.summary_ru):
            return SummaryResult(
                title_ru=item.title_ru,
                summary_ru=item.summary_ru,
                ok=True,
            )

        context_text = item.raw_content.strip()
        if self.enabled and self.settings.fetch_article_content and len(context_text) < 700:
            async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=15.0) as client:
                fetched = await fetch_article_text(client, item.url)
                if fetched:
                    context_text = f"{context_text}\n\n{fetched}".strip() if context_text else fetched

        if not self.enabled:
            return SummaryResult(
                title_ru="",
                summary_ru=self._fallback_summary(context_text),
                ok=False,
            )

        user_prompt = (
            f"{CATEGORY_HINTS.get(item.category, '')}\n"
            f"Источник: {item.source_name}\n"
            f"Заголовок: {item.title}\n"
            f"Ссылка: {item.url}\n\n"
            f"Материал:\n{(context_text or item.title)[:5000]}"
        )

        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                if self.provider == "gemini":
                    raw_out = await self._call_gemini(client, user_prompt)
                elif self.provider == "anthropic":
                    raw_out = await self._call_anthropic(client, user_prompt)
                elif self.provider in {"openai", "openrouter"}:
                    raw_out = await self._call_openai_compat(client, user_prompt)
                else:
                    logger.warning("Unknown LLM_PROVIDER=%s; using fallback.", self.provider)
                    return SummaryResult("", self._fallback_summary(context_text), ok=False)

            title_ru, summary_ru = parse_llm_output(raw_out)
            if summary_ru and has_cyrillic(summary_ru):
                return SummaryResult(title_ru=title_ru, summary_ru=summary_ru, ok=True)

            logger.warning(
                "LLM returned empty/non-Russian output for %s (len=%d); skipping DB cache.",
                item.url,
                len(raw_out),
            )
            return SummaryResult("", self._fallback_summary(context_text), ok=False)
        except Exception as exc:
            logger.warning("LLM summarization failed for %s (%s): %s", item.url, self.provider, exc)
            return SummaryResult("", self._fallback_summary(context_text), ok=False)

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
                "maxOutputTokens": 650,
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
            "qwen/qwen3.7-flash" if self.provider == "openrouter" else "gpt-4o-mini"
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/AnswerKAS/telegram-ai-news-bot"
            headers["X-Title"] = "AI News Telegram Bot"

        payload: dict[str, object] = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 700,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        # Disable hidden reasoning on OpenRouter so models don't burn max_tokens on thinking
        if self.provider == "openrouter":
            payload["reasoning"] = {"enabled": False}

        resp = await client.post(f"{base}/chat/completions", headers=headers, json=payload)

        # Fallback retry if a reasoning-only model rejects reasoning.enabled=False
        if resp.status_code == 400 and self.provider == "openrouter" and "reasoning" in resp.text.lower():
            payload.pop("reasoning", None)
            payload["max_tokens"] = 2200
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
            "max_tokens": 650,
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
