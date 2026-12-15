"""Discover current general-purpose chat models on models.dev.

models.dev lists the same model through many hosting providers. This module groups those
entries back to the canonical model owner and keeps one row for each distinct model.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

MODELSDEV_URL = "https://models.dev/api.json"

# Specialized editions and host variants are not separate general-purpose chat models.
SKIP_WORDS = (
    "embedding", "rerank", "transcribe", "tts", "speech", "moderation", "ocr", "translation",
    "-mt", "image", "video", "audio", "healthcare", "highspeed", "high-speed", "abliterated",
    "uncensored", "roleplay", "heretic", "obliteratus", "dealign", "cyber", "batch", "free",
    "router", "latest", "auto",
)

# Community variant publishers and routing layers do not identify the underlying model lab.
EXCLUDED_MODEL_OWNERS = {
    "nano-gpt", "sao10k", "thedrummer", "gryphe", "undi95", "anthracite-org", "mancer",
    "unbiased", "openrouter", "llmgateway", "llmgateway-providers",
}


def _self_canonical_owners(api: dict) -> set[str]:
    """Providers that publish at least one model under their own canonical owner prefix."""
    owners = set()
    for owner, provider in api.items():
        for model in (provider.get("models") or {}).values():
            if str(model.get("canonical_model_id") or "").split("/", 1)[0] == owner:
                owners.add(owner)
                break
    return owners


def _release_date(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _entry_score(entry: tuple[str, str, dict], canonical_id: str) -> int:
    owner, model_id, model = entry
    canonical_owner, canonical_model = canonical_id.split("/", 1)
    return (
        200 * (owner == canonical_owner and model_id == canonical_model)
        + 80 * (owner == canonical_owner)
        + 20 * bool(model.get("release_date"))
        + 10 * bool(model.get("cost"))
        + 10 * bool(model.get("limit"))
        + 5 * bool(model.get("description"))
        - 1000 * (model.get("status") == "deprecated")
    )


def _is_current_chat(model: dict) -> bool:
    if model.get("status") == "deprecated":
        return False
    modalities = model.get("modalities") or {}
    inputs = modalities.get("input") or []
    outputs = modalities.get("output") or []
    return "text" in inputs and "text" in outputs and not any(
        modality in outputs for modality in ("image", "video", "audio")
    )


def _is_general_purpose(canonical_id: str, model: dict) -> bool:
    if ":" in canonical_id or "@" in canonical_id:
        return False
    if canonical_id.split("/", 1)[0] in EXCLUDED_MODEL_OWNERS:
        return False
    text = f"{canonical_id} {model.get('id') or ''} {model.get('name') or ''}".lower()
    return not any(word in text for word in SKIP_WORDS)


def group_models(api: dict) -> list[dict]:
    """Return one canonical row per current general-purpose models.dev chat model."""
    self_canonical = _self_canonical_owners(api)
    grouped: dict[str, list[tuple[str, str, dict]]] = defaultdict(list)
    for owner, provider in api.items():
        for model_id, model in (provider.get("models") or {}).items():
            canonical_id = model.get("canonical_model_id")
            if not canonical_id and owner in self_canonical:
                canonical_id = f"{owner}/{model_id}"
            if canonical_id:
                grouped[str(canonical_id)].append((owner, model_id, model))

    rows = []
    for canonical_id, entries in grouped.items():
        owner, model_id, model = max(entries, key=lambda entry: _entry_score(entry, canonical_id))
        if not _is_current_chat(model) or not _is_general_purpose(canonical_id, model):
            continue
        rows.append({
            "id": canonical_id,
            "label": str(model.get("name") or canonical_id.split("/", 1)[1]),
            "creator": canonical_id.split("/", 1)[0],
            "release_date": _release_date(model.get("release_date")),
            "last_updated": _release_date(model.get("last_updated")),
            "entry": model,
            "entry_owner": owner,
            "entry_id": model_id,
            "provider_entries": len(entries),
        })
    return sorted(rows, key=lambda row: row["label"].lower())


def to_catalog_item(group: dict) -> dict:
    """Convert a canonical models.dev row to the feature shape used by the ranking builder."""
    model = group["entry"]
    modalities = model.get("modalities") or {}
    inputs = []
    for modality in modalities.get("input") or []:
        inputs.append("file" if modality == "pdf" else modality)
    outputs = list(modalities.get("output") or ["text"])
    supported = []
    if model.get("tool_call"):
        supported.append("tools")
    if model.get("structured_output"):
        supported.append("structured_outputs")
    if model.get("reasoning"):
        supported.append("reasoning")
    limit = model.get("limit") or {}
    cost = model.get("cost") or {}
    return {
        "id": group["id"],
        "canonical_slug": group["id"],
        "name": group["label"],
        "architecture": {"input_modalities": list(dict.fromkeys(inputs)), "output_modalities": outputs},
        "context_length": limit.get("context") or 4096,
        "top_provider": {"max_completion_tokens": limit.get("output") or 1024},
        "supported_parameters": supported,
        "pricing": {
            "prompt": str(float(cost.get("input") or 0) / 1_000_000),
            "completion": str(float(cost.get("output") or 0) / 1_000_000),
        },
        "modelsdev_only": True,
    }
