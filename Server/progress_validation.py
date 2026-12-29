"""Whitelist and validate account data synchronized between devices.

The versioned snapshot includes campaign/tower/spell progression, ordinary
resource balances, tower skins, and profile cosmetics. It is a client snapshot,
not an authoritative economy: reward ledgers, daily gifts, shop state, tasks,
VIP, and device settings remain outside this API. Mutable balances are never
summed or max-merged here; optimistic revisions protect the stored snapshot.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

MAX_PROGRESS_BYTES = 5_500_000
MAX_PROGRESS_DEPTH = 10
MAX_PROGRESS_NODES = 20_000
MAX_TEXT_LENGTH = 512

PROGRESS_KEYS = (
    "Turrets", "Spells", "LevelOption", "Promotion", "Mastery", "PathOfGlory",
    "Resources", "Skins", "Cosmetics", "wheel",
)
LOCAL_ONLY_TOP_LEVEL = frozenset({
    "Tasks", "DailyGifts", "DiamondRewards", "Shop", "Settings", "SettingsGame",
})

_TOWER_KEY = re.compile(r"^Turret_([1-9]|1[0-9]|20)T1$")
_SPELL_KEY = re.compile(r"^spell_([1-9]|1[0-9]|2[0-5])$")
_RESOURCE_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_INVENTORY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class ProgressValidationError(ValueError):
    """Raised when synced progression is malformed or implausible."""


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProgressValidationError(f"invalid_{name}")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ProgressValidationError(f"invalid_{name}")
    number = int(value)
    if number < low or number > high:
        raise ProgressValidationError(f"out_of_range_{name}")
    return number


def _bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ProgressValidationError(f"invalid_{name}")
    return value


def _bounded_copy(value: Any, *, depth: int = 0, nodes: list[int] | None = None) -> Any:
    """Copy JSON values under structural limits; rejects NaN, huge strings, etc."""
    if nodes is None:
        nodes = [0]
    nodes[0] += 1
    if nodes[0] > MAX_PROGRESS_NODES or depth > MAX_PROGRESS_DEPTH:
        raise ProgressValidationError("payload_too_complex")
    if value is None or isinstance(value, bool) or isinstance(value, str):
        if isinstance(value, str) and len(value) > MAX_TEXT_LENGTH:
            raise ProgressValidationError("text_too_long")
        return value
    if isinstance(value, int):
        if abs(value) > 10**15:
            raise ProgressValidationError("number_too_large")
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or abs(value) > 10**15:
            raise ProgressValidationError("invalid_number")
        return value
    if isinstance(value, list):
        if len(value) > 2_000:
            raise ProgressValidationError("array_too_large")
        return [_bounded_copy(item, depth=depth + 1, nodes=nodes) for item in value]
    if isinstance(value, dict):
        if len(value) > 1_000:
            raise ProgressValidationError("object_too_large")
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 128:
                raise ProgressValidationError("invalid_key")
            out[key] = _bounded_copy(item, depth=depth + 1, nodes=nodes)
        return out
    raise ProgressValidationError("invalid_value")


def _validate_turrets(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or len(raw) > 20:
        raise ProgressValidationError("invalid_turrets")
    out: dict[str, Any] = {}
    for key, record in raw.items():
        if not isinstance(key, str) or not _TOWER_KEY.fullmatch(key):
            raise ProgressValidationError("invalid_tower_id")
        if not isinstance(record, dict):
            raise ProgressValidationError("invalid_tower_record")
        clean: dict[str, Any] = {}
        for flag in ("have", "activity"):
            if flag in record:
                clean[flag] = _bool(record[flag], f"tower_{flag}")
        for field, low, high in (("cards", 0, 50_000_000), ("level", 0, 9),
                                 ("mastery_lvl", 0, 10), ("mastery_xp", 0, 1_000_000_000)):
            if field in record:
                clean[field] = _integer(record[field], field, low, high)
        if "ability" in record:
            flags = record["ability"]
            if not isinstance(flags, list) or len(flags) > 3 or any(not isinstance(x, bool) for x in flags):
                raise ProgressValidationError("invalid_tower_ability")
            clean["ability"] = list(flags)
        if "ability_choices" in record:
            choices = record["ability_choices"]
            if not isinstance(choices, dict) or len(choices) > 3:
                raise ProgressValidationError("invalid_ability_choices")
            clean["ability_choices"] = _bounded_copy(choices)
        out[key] = clean
    return out


def _validate_spells(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_spells")
    items = raw.get("items", {})
    if not isinstance(items, dict) or len(items) > 25:
        raise ProgressValidationError("invalid_spell_items")
    clean_items: dict[str, Any] = {}
    for key, record in items.items():
        if not isinstance(key, str) or not _SPELL_KEY.fullmatch(key):
            raise ProgressValidationError("invalid_spell_id")
        if not isinstance(record, dict):
            raise ProgressValidationError("invalid_spell_record")
        clean: dict[str, Any] = {}
        for flag in ("have", "activity"):
            if flag in record:
                clean[flag] = _bool(record[flag], f"spell_{flag}")
        for field, low, high in (("cards", 0, 50_000_000), ("level", 0, 9)):
            if field in record:
                clean[field] = _integer(record[field], field, low, high)
        clean_items[key] = clean
    active = raw.get("active", "")
    if not isinstance(active, str) or (active and not _SPELL_KEY.fullmatch(active)):
        raise ProgressValidationError("invalid_active_spell")
    return {"active": active, "items": clean_items}


def _validate_levels(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_level_option")
    levels = raw.get("level", [])
    stars = raw.get("stars", [])
    if not isinstance(levels, list) or not isinstance(stars, list) or len(levels) > 50 or len(stars) > 50:
        raise ProgressValidationError("invalid_campaign_arrays")
    if any(not isinstance(value, bool) for value in levels):
        raise ProgressValidationError("invalid_campaign_level")
    clean_stars = [_integer(value, "campaign_stars", 0, 3) for value in stars]
    return {"level": list(levels), "stars": clean_stars}


def _validate_promotion(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_promotion")
    out: dict[str, Any] = {}
    for field in ("progress", "progress_level"):
        if field not in raw:
            continue
        values = raw[field]
        if not isinstance(values, list) or len(values) > 44:
            raise ProgressValidationError("invalid_promotion_array")
        high = 20_000_000 if field == "progress" else 5
        out[field] = [_integer(value, f"promotion_{field}", 0, high) for value in values]
    for field, low, high in (("stars", 0, 100_000), ("level", 0, 30), ("open_level", 0, 50)):
        if field in raw:
            out[field] = _integer(raw[field], f"promotion_{field}", low, high)
    for field in ("campaign_medal_levels", "built_tower_types"):
        if field in raw:
            value = raw[field]
            if not isinstance(value, dict) or len(value) > 50:
                raise ProgressValidationError("invalid_promotion_ledger")
            out[field] = _bounded_copy(value)
    return out


def _validate_mastery(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_mastery")
    out: dict[str, Any] = {}
    for field, values in raw.items():
        if not isinstance(field, str) or not field.startswith("mastery_") or not field.endswith("_session"):
            continue
        if not isinstance(values, list) or len(values) > 20:
            raise ProgressValidationError("invalid_mastery_array")
        out[field] = [_integer(value, "mastery_stat", 0, 1_000_000_000_000) for value in values]
    return out


def _validate_glory_progress(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_glory_progress")
    return {
        "level": _integer(raw.get("level", 0), "glory_level", 0, 50),
        "progress": _integer(raw.get("progress", 0), "glory_progress", 0, 1_000_000),
    }


def _validate_resources(raw: Any) -> dict[str, int]:
    """Validate ordinary saved balances without making them server-authoritative."""
    if not isinstance(raw, dict) or len(raw) > 32:
        raise ProgressValidationError("invalid_resources")
    out: dict[str, int] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _RESOURCE_KEY.fullmatch(key):
            raise ProgressValidationError("invalid_resource_id")
        out[key] = _integer(value, f"resource_{key}", 0, 10**15)
    return out


def _inventory_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _INVENTORY_ID.fullmatch(value):
        raise ProgressValidationError(f"invalid_{name}")
    return value


def _string_id_list(raw: Any, name: str, limit: int = 256) -> list[str]:
    if not isinstance(raw, list) or len(raw) > limit:
        raise ProgressValidationError(f"invalid_{name}")
    out: list[str] = []
    for value in raw:
        item = _inventory_id(value, name)
        if item not in out:
            out.append(item)
    return out


def _validate_skins(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_skins")
    owned = raw.get("owned", {})
    selected = raw.get("selected", {})
    if not isinstance(owned, dict) or len(owned) > 20:
        raise ProgressValidationError("invalid_skin_ownership")
    if not isinstance(selected, dict) or len(selected) > 20:
        raise ProgressValidationError("invalid_selected_skins")
    clean_owned: dict[str, list[str]] = {}
    clean_selected: dict[str, str] = {}
    for tower_id, item_ids in owned.items():
        if not isinstance(tower_id, str) or not _TOWER_KEY.fullmatch(tower_id):
            raise ProgressValidationError("invalid_skin_tower_id")
        clean_owned[tower_id] = _string_id_list(item_ids, "skin_id", 128)
    for tower_id, item_id in selected.items():
        if not isinstance(tower_id, str) or not _TOWER_KEY.fullmatch(tower_id):
            raise ProgressValidationError("invalid_selected_skin_tower_id")
        if not isinstance(item_id, str):
            raise ProgressValidationError("invalid_selected_skin")
        clean_selected[tower_id] = "default" if not item_id else _inventory_id(item_id, "selected_skin")
    return {"owned": clean_owned, "selected": clean_selected}


def _validate_cosmetics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or len(raw) > 6:
        raise ProgressValidationError("invalid_cosmetics")
    fields = {
        "owned_frames": "cosmetic_frame_id",
        "owned_titles": "cosmetic_title_id",
        "owned_banners": "cosmetic_banner_id",
    }
    equipped = {
        "equipped_frame": "cosmetic_frame_id",
        "equipped_title": "cosmetic_title_id",
        "equipped_banner": "cosmetic_banner_id",
    }
    out: dict[str, Any] = {}
    for field, name in fields.items():
        if field in raw:
            out[field] = _string_id_list(raw[field], name, 256)
    for field, name in equipped.items():
        if field in raw:
            out[field] = _inventory_id(raw[field], name)
    return out



_WHEEL_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_wheel(raw: Any) -> dict[str, Any]:
    """Fortune Wheel daily state: free-spin date + paid spins today (0..10)."""
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_wheel")
    clean: dict[str, Any] = {}
    for field in ("free_date", "paid_date"):
        if field in raw:
            value = raw[field]
            if not isinstance(value, str) or (value and not _WHEEL_DATE.fullmatch(value)):
                raise ProgressValidationError(f"invalid_wheel_{field}")
            clean[field] = value
    if "paid_today" in raw:
        clean["paid_today"] = _integer(raw["paid_today"], "wheel_paid_today", 0, 10)
    return clean


def normalize_progress_payload(payload: str) -> tuple[dict[str, Any] | None, str]:
    """Parse, whitelist and validate account progress before persistence."""
    if not isinstance(payload, str) or not payload.strip():
        return None, "invalid_payload"
    try:
        size = len(payload.encode("utf-8"))
    except UnicodeEncodeError:
        return None, "invalid_payload"
    if size > MAX_PROGRESS_BYTES:
        return None, "payload_too_large"
    try:
        raw = json.loads(payload)
    except (ValueError, RecursionError):
        return None, "invalid_json"
    if not isinstance(raw, dict):
        return None, "invalid_payload"
    validators = {
        "Turrets": _validate_turrets,
        "Spells": _validate_spells,
        "LevelOption": _validate_levels,
        "Promotion": _validate_promotion,
        "Mastery": _validate_mastery,
        "PathOfGlory": _validate_glory_progress,
        "Resources": _validate_resources,
        "Skins": _validate_skins,
        "Cosmetics": _validate_cosmetics,
        "wheel": _validate_wheel,
    }
    try:
        clean: dict[str, Any] = {key: validators[key](raw[key]) for key in validators if key in raw}
        if not clean:
            return None, "no_syncable_progress"
        encoded = json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_PROGRESS_BYTES:
            return None, "payload_too_large"
        return clean, ""
    except ProgressValidationError as exc:
        return None, str(exc)
    except (TypeError, ValueError, RecursionError):
        return None, "invalid_progress"
