# AI News Telegram Bot

Telegram-бот, который автоматически отслеживает новости и релизы AI-индустрии, делает короткую техническую выжимку на русском языке через LLM и отправляет обновления в личку и/или привязанные каналы и группы.

## Рубрики

- **🏛 Frontier Labs**: Anthropic (News + Engineering + HTML-парсер), OpenAI News, Google AI Blog, Google DeepMind, Google Developers (фильтр по Gemini/AI).
- **🛠 Харнесы и Агенты**: GitHub Releases для OpenCode (`anomalyco/opencode`), Hermes Agent (`NousResearch/hermes-agent`), Claude Code, OpenAI Codex CLI, Gemini CLI, Cline, Roo Code, Aider (с отсечением pre-release и мелкого патч-шума).
- **🔓 Open-Source модели**: Hugging Face (DeepSeek, GLM / Z.ai, Qwen, Kimi / Moonshot, MiniMax — без дублей GGUF/AWQ/FP8 квантизаций), DeepSeek News (`api-docs.deepseek.com/news/`) и Hugging Face Blog.

## Команды Telegram

- `/start` — подписка на все рубрики и главное меню
- `/latest` — свежие новости с выбором категории
- `/digest [часы]` — сгруппированный дайджест (по умолчанию 24 ч.)
- `/settings` — включить/выключить нужные рубрики или поставить авто-рассылку на паузу
- `/sources` — статус опроса всех источников
- `/check` — принудительная проверка всех источников (для админа)
- `/bind @channel` или `/bind -100...` — привязать Telegram-канал/группу (бот должен быть админом)
- `/unbind <chat_id>` — отвязать канал/группу
- `/channels` — список подключённых чатов и каналов

## Быстрый запуск через Docker Compose

```bash
cp .env.example .env
# Заполните TELEGRAM_BOT_TOKEN, LLM_PROVIDER, LLM_API_KEY, LLM_MODEL
docker compose up -d --build
docker compose logs -f
```

## Настройка источников

Все источники описаны в `sources.yaml` (подмонтирован в контейнер). После правок достаточно выполнить `docker compose restart`.
