from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from bot.collectors.github_releases import is_prerelease_tag, is_significant_release
from bot.collectors.html_scraper import _parse_anthropic_news, _parse_deepseek_news
from bot.collectors.huggingface import is_noisy_hf_variant
from bot.config import Settings, load_sources_config
from bot.formatter import format_digest, format_latest_list, format_news_alert, split_html_blocks
from bot.models import CategoryMeta, NewsItem, SourceConfig, make_item_id, normalize_url
from bot.storage import Storage
from bot.summarizer import Summarizer


def test_normalize_url_and_dedup():
    u1 = "https://www.anthropic.com/news/claude-4/?utm_source=rss&ref=home"
    u2 = "https://anthropic.com/news/claude-4"
    assert normalize_url(u1) == normalize_url(u2)
    assert make_item_id(u1) == make_item_id(u2)


def test_sources_yaml_loads_all_categories():
    sources_path = Path(__file__).resolve().parent.parent / "sources.yaml"
    categories, sources = load_sources_config(sources_path)
    assert {"frontier", "harnesses", "opensource"} <= set(categories.keys())
    assert len(sources) >= 15
    source_ids = {s.id for s in sources}
    assert "openai_news" in source_ids
    assert "anthropic_news_rss" in source_ids
    assert "google_deepmind" in source_ids
    assert "opencode_releases" in source_ids
    assert "hermes_agent_releases" in source_ids
    assert "deepseek_hf" in source_ids
    assert "glm_zai_hf" in source_ids


def test_github_release_filters():
    assert is_prerelease_tag("v1.2.0-beta.1")
    assert is_prerelease_tag("v2.0.0-canary.4")
    assert not is_prerelease_tag("v1.2.0")

    assert is_significant_release("v1.3.0", "v1.3.0", "short note")
    assert not is_significant_release("v1.3.4", "v1.3.4", "Fix typo in README")
    assert is_significant_release("v1.3.4", "v1.3.4", "## Highlights\n" + "x" * 250)


def test_hf_noisy_variant_filter():
    assert is_noisy_hf_variant("Qwen3-Coder-32B-GGUF")
    assert is_noisy_hf_variant("DeepSeek-R1-FP8")
    assert is_noisy_hf_variant("GLM-5-AWQ")
    assert not is_noisy_hf_variant("DeepSeek-V3.2")
    assert not is_noisy_hf_variant("GLM-4.5")


def test_html_scrapers():
    anthropic_html = """
    <html><body>
      <a href="/news/claude-next">
        <h3>Introducing Claude Next</h3>
        <time datetime="2026-10-01T12:00:00Z">Oct 1, 2026</time>
      </a>
      <a href="/pricing">Pricing</a>
    </body></html>
    """
    src = SourceConfig(
        id="anthropic_news_html",
        name="Anthropic News",
        category="frontier",
        type="html",
        parser="anthropic_news",
        url="https://www.anthropic.com/news",
    )
    items = _parse_anthropic_news(anthropic_html, src)
    assert len(items) == 1
    assert items[0].title == "Introducing Claude Next"
    assert items[0].url == "https://www.anthropic.com/news/claude-next"

    deepseek_html = """
    <html><body>
      <a href="/news/news260415">DeepSeek-V4 Release</a>
      <a href="/guides/pricing">Pricing</a>
    </body></html>
    """
    ds_src = SourceConfig(
        id="deepseek_news_html",
        name="DeepSeek News",
        category="opensource",
        type="html",
        parser="deepseek_news",
        url="https://api-docs.deepseek.com/news/",
    )
    ds_items = _parse_deepseek_news(deepseek_html, ds_src)
    assert len(ds_items) == 1
    assert ds_items[0].published_at == datetime(2026, 4, 15, tzinfo=timezone.utc)


def test_formatter_escapes_html_and_chunks():
    cats = {
        "frontier": CategoryMeta("frontier", "Frontier Labs", "🏛", "Labs"),
        "harnesses": CategoryMeta("harnesses", "Харнесы", "🛠", "Tools"),
    }
    item = NewsItem(
        source_id="openai_news",
        source_name="OpenAI <Lab>",
        category="frontier",
        title="New <Model> & Agents",
        url="https://openai.com/news/test",
        summary_ru="• Поддержка <tool_use> & MCP\n⚡ Зачем это знать: ускоряет кодинг",
    )
    msg = format_news_alert(item, cats)
    assert "OpenAI &lt;Lab&gt;" in msg
    assert "New &lt;Model&gt; &amp; Agents" in msg
    assert "&lt;tool_use&gt;" in msg

    chunks = split_html_blocks(["a" * 2500, "b" * 2500], max_len=3900)
    assert len(chunks) == 2

    latest_chunks = format_latest_list([item], cats, "Latest")
    assert "OpenAI &lt;Lab&gt;" in latest_chunks[0]

    digest_chunks = format_digest({"frontier": [item]}, cats)
    assert "Дайджест" in digest_chunks[0]


@pytest.mark.asyncio
async def test_storage_lifecycle(tmp_path: Path):
    storage = Storage(tmp_path / "test.db")
    await storage.init()
    try:
        assert not await storage.is_seeded()
        await storage.mark_seeded()
        assert await storage.is_seeded()

        item = NewsItem(
            source_id="opencode_releases",
            source_name="OpenCode",
            category="harnesses",
            title="OpenCode v1.5.0",
            url="https://github.com/anomalyco/opencode/releases/tag/v1.5.0",
            raw_content="Big release",
        )
        assert await storage.save_item(item) is True
        assert await storage.save_item(item) is False  # deduplicated

        await storage.update_summary(item.item_id, "• Новые агенты", "Релиз OpenCode v1.5.0")
        recent = await storage.get_recent_items(category="harnesses", limit=5)
        assert len(recent) == 1
        assert recent[0].summary_ru == "• Новые агенты"
        assert recent[0].title_ru == "Релиз OpenCode v1.5.0"

        sub = await storage.upsert_subscription(12345, "private", "Alex", ["frontier", "harnesses"])
        assert sub.enabled is True
        assert sub.categories == {"frontier", "harnesses"}

        sub = await storage.toggle_category(12345, "frontier")
        assert sub is not None and sub.categories == {"harnesses"}

        sub = await storage.set_subscription_enabled(12345, False)
        assert sub is not None and sub.enabled is False
        assert await storage.list_subscriptions(only_enabled=True) == []
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_summarizer_fallback_without_key():
    settings = Settings(
        TELEGRAM_BOT_TOKEN="123:test",
        LLM_PROVIDER="none",
        LLM_API_KEY="",
        FETCH_ARTICLE_CONTENT=False,
    )
    summarizer = Summarizer(settings)
    assert summarizer.enabled is False

    item = NewsItem(
        source_id="test",
        source_name="Test",
        category="opensource",
        title="GLM-5",
        url="https://huggingface.co/zai-org/GLM-5",
        raw_content="New open weights reasoning and coding model.",
    )
    out = await summarizer.summarize(item)
    assert out.ok is False
    assert "New open weights" in out.summary_ru


@pytest.mark.asyncio
async def test_summarizer_openrouter_request(monkeypatch):
    captured = {}

    class DummyResponse:
        status_code = 200
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "<think>internal reasoning</think>\n"
                                "TITLE_RU: Релиз открытой модели GLM-5 от Z.ai\n\n"
                                "- Вышел GLM-5 с поддержкой агентского кодинга.\n"
                                "⚡ Зачем это знать: отлично работает в OpenCode и Hermes."
                            )
                        }
                    }
                ]
            }

    async def fake_post(self, url, headers=None, json=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return DummyResponse()

    import httpx

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    settings = Settings(
        TELEGRAM_BOT_TOKEN="123:test",
        LLM_PROVIDER="openrouter",
        LLM_API_KEY="sk-or-test-key",
        LLM_MODEL="qwen/qwen3.7-flash",
        FETCH_ARTICLE_CONTENT=False,
    )
    summarizer = Summarizer(settings)
    item = NewsItem(
        source_id="glm_zai_hf",
        source_name="GLM / Z.ai (Hugging Face)",
        category="opensource",
        title="Release of zai-org/GLM-5",
        url="https://huggingface.co/zai-org/GLM-5",
        raw_content="Model ID: zai-org/GLM-5",
    )
    out = await summarizer.summarize(item)
    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-or-test-key"
    assert captured["json"]["model"] == "qwen/qwen3.7-flash"
    assert captured["json"]["reasoning"] == {"enabled": False}
    assert out.ok is True
    assert out.title_ru == "Релиз открытой модели GLM-5 от Z.ai"
    assert "<think>" not in out.summary_ru
    assert "• Вышел GLM-5" in out.summary_ru


@pytest.mark.asyncio
async def test_summarizer_openrouter_mandatory_reasoning_retry(monkeypatch):
    calls = []

    class Error400:
        status_code = 400
        text = '{"error":{"message":"Reasoning is mandatory for this endpoint and cannot be disabled."}}'

        def raise_for_status(self):
            raise RuntimeError("should have retried")

    class Ok200:
        status_code = 200
        text = ""

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": "TITLE_RU: Тестовый заголовок на русском\n\n• Ключевой факт на русском языке."
                        }
                    }
                ]
            }

    async def fake_post(self, url, headers=None, json=None):
        calls.append(dict(json))
        return Error400() if len(calls) == 1 else Ok200()

    import httpx

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    settings = Settings(
        TELEGRAM_BOT_TOKEN="123:test",
        LLM_PROVIDER="openrouter",
        LLM_API_KEY="sk-or-test-key",
        LLM_MODEL="z-ai/glm-5.3-flash",
        FETCH_ARTICLE_CONTENT=False,
    )
    summarizer = Summarizer(settings)
    item = NewsItem(
        source_id="test",
        source_name="Test",
        category="frontier",
        title="Test",
        url="https://example.com/test",
        raw_content="Some news",
    )
    out = await summarizer.summarize(item)
    assert len(calls) == 2
    assert "reasoning" in calls[0]
    assert "reasoning" not in calls[1]
    assert out.ok is True
    assert out.title_ru == "Тестовый заголовок на русском"

