from __future__ import annotations

import re

import httpx

from bot.collectors.base import matches_keywords, parse_datetime
from bot.models import NewsItem, SourceConfig

NOISY_MODEL_RE = re.compile(
    r"(?:^|[-_.])("
    r"gguf|awq|gptq|exl2|mlx|fp8|fp4|nvfp4|int4|int8|w4a16|w8a8|bnb|4bit|8bit|"
    r"onnx|openvino|tensorrt|coreml|litert|demo|test|eval|checkpoint|ckpt"
    r")(?:[-_.]|$)",
    re.IGNORECASE,
)


def is_noisy_hf_variant(model_name: str) -> bool:
    """Skip quantization/runtime mirror repos so a model launch triggers one clean alert."""
    return bool(NOISY_MODEL_RE.search(model_name))


async def collect_huggingface_org(
    client: httpx.AsyncClient,
    source: SourceConfig,
    hf_token: str = "",
) -> list[NewsItem]:
    if not source.org:
        return []

    url = "https://huggingface.co/api/models"
    params = {
        "author": source.org,
        "sort": "createdAt",
        "direction": "-1",
        "limit": max(source.max_items * 4, 30),
    }
    headers = {}
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"

    resp = await client.get(url, params=params, headers=headers, timeout=20.0)
    resp.raise_for_status()
    models = resp.json()
    if not isinstance(models, list):
        return []

    items: list[NewsItem] = []
    for m in models:
        model_id = str(m.get("id") or m.get("modelId") or "").strip()
        if not model_id or "/" not in model_id:
            continue
        short_name = model_id.split("/", 1)[1]
        if is_noisy_hf_variant(short_name):
            continue

        tags = [str(t) for t in (m.get("tags") or []) if isinstance(t, str)]
        pipeline = str(m.get("pipeline_tag") or "")
        library = str(m.get("library_name") or "")

        filter_blob = f"{model_id} {pipeline} {' '.join(tags[:12])}"
        if not matches_keywords(filter_blob, source.include_keywords, source.exclude_keywords):
            continue

        license_tags = [t.removeprefix("license:") for t in tags if t.startswith("license:")]
        meta_lines = [
            f"Model ID: {model_id}",
            f"Organization: {source.org}",
        ]
        if pipeline:
            meta_lines.append(f"Task: {pipeline}")
        if library:
            meta_lines.append(f"Library: {library}")
        if license_tags:
            meta_lines.append(f"License: {', '.join(license_tags)}")
        interesting_tags = [
            t for t in tags
            if not t.startswith(("arxiv:", "region:", "endpoints_", "autotrain"))
        ][:12]
        if interesting_tags:
            meta_lines.append(f"Tags: {', '.join(interesting_tags)}")

        published = m.get("createdAt") or m.get("lastModified")
        items.append(
            NewsItem(
                source_id=source.id,
                source_name=source.name,
                category=source.category,
                title=f"Релиз модели {model_id}",
                url=f"https://huggingface.co/{model_id}",
                raw_content="\n".join(meta_lines),
                published_at=parse_datetime(published),
            )
        )
        if len(items) >= source.max_items:
            break

    return items
