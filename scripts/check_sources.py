"""Dry-run utility to test all configured sources in sources.yaml without starting Telegram."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.collectors import collect_all_sources  # noqa: E402
from bot.config import Settings, load_sources_config  # noqa: E402


async def main() -> None:
    categories, sources = load_sources_config(ROOT / "sources.yaml")
    settings = Settings(
        TELEGRAM_BOT_TOKEN="0:dry-run",
        LLM_PROVIDER="none",
        SOURCES_FILE=str(ROOT / "sources.yaml"),
    )
    results = await collect_all_sources(sources, settings)

    ok_count = 0
    for res in results:
        cat = categories.get(res.source.category)
        badge = cat.emoji if cat else "*"
        if res.ok:
            ok_count += 1
            sample = res.items[0].title[:70] if res.items else "(0 items after filter)"
            print(f"[OK]   {badge} {res.source.id:28s} | {len(res.items):2d} items | {sample}")
        else:
            print(f"[FAIL] {badge} {res.source.id:28s} | {res.error}")

    print(f"\nSummary: {ok_count}/{len(results)} sources OK")


if __name__ == "__main__":
    asyncio.run(main())
