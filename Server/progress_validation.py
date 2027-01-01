"""Whitelist and validate account data synchronized between devices.

The versioned snapshot includes campaign/tower/spell progression, ordinary
resource balances, tower skins, profile cosmetics, the Fortune Wheel state,
Path of Glory (including VIP + claimed rewards), the day shop purchases and
free gift, campaign diamond rewards, daily-gift streak, task progress +
claimed flags, and redeemed promo codes. It is a client snapshot, not an
authoritative economy; device settings remain outside this API. Mutable
balances are never summed or max-merged here; optimistic revisions protect
the stored snapshot.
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
    "Resources", "Skins", "Cosmetics", "wheel", "Shop", "DiamondRewards",
    "DailyGifts", "Tasks", "redeemed_promos",
)
LOCAL_ONLY_TOP_LEVEL = frozenset({
    "Settings", "SettingsGame",
})

_TOWER_KEY = re.compile(r"^Turret_([1-9]|1[0-9]|2[0-9])T1$")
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


def _validate_glory_progress(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_glory_progress")
    out: dict[str, Any] = {
        "level": _integer(raw.get("level", 0), "glory_level", 0, 50),
        "progress": _integer(raw.get("progress", 0), "glory_progress", 0, 1_000_000),
    }
    if "vip" in raw:
        out["vip"] = _bool(raw["vip"], "glory_vip")
    if "rewards_level_get" in raw:
        rewards = raw["rewards_level_get"]
        if not isinstance(rewards, list) or len(rewards) > 100:
            raise ProgressValidationError("invalid_glory_rewards")
        clean_rewards: list[list[int]] = []
        for pair in rewards:
            if not isinstance(pair, list) or len(pair) > 4:
                raise ProgressValidationError("invalid_glory_reward_pair")
            clean_rewards.append([_integer(v, "glory_reward", 0, 1_000_000) for v in pair])
        out["rewards_level_get"] = clean_rewards
    return out


def _validate_shop(raw: Any) -> dict[str, Any]:
    """Day-shop ledger: daily lots with purchased flags, free-gift claim day,
    reroll counter, pity counters and per-period purchase counts."""
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_shop")
    out: dict[str, Any] = {}
    for field in ("daily_utc_day", "weekly_utc_week", "free_gift_claimed_day",
                  "refresh_count_today", "pity_legendary_chest", "pity_spell_chest",
                  "pricing_version"):
        if field in raw:
            out[field] = _integer(raw[field], f"shop_{field}", -2, 10**9)
    lots = raw.get("daily_lots")
    if lots is not None:
        if not isinstance(lots, list) or len(lots) > 12:
            raise ProgressValidationError("invalid_shop_lots")
        clean_lots: list[dict[str, Any]] = []
        for lot in lots:
            if not isinstance(lot, dict):
                raise ProgressValidationError("invalid_shop_lot")
            clean_lot: dict[str, Any] = {}
            for field in ("slot", "card_id", "quantity", "price", "rarity"):
                if field in lot:
                    clean_lot[field] = _integer(lot[field], f"shop_lot_{field}", 0, 10**9)
            for field in ("is_spell", "purchased"):
                if field in lot:
                    clean_lot[field] = _bool(lot[field], f"shop_lot_{field}")
            for field in ("kind", "currency"):
                if field in lot:
                    value = lot[field]
                    if not isinstance(value, str) or len(value) > 32:
                        raise ProgressValidationError(f"invalid_shop_lot_{field}")
                    clean_lot[field] = value
            clean_lots.append(clean_lot)
        out["daily_lots"] = clean_lots
    gift = raw.get("free_gift")
    if gift is not None:
        if not isinstance(gift, dict):
            raise ProgressValidationError("invalid_shop_free_gift")
        clean_gift: dict[str, Any] = {}
        for field in ("card_id", "quantity"):
            if field in gift:
                clean_gift[field] = _integer(gift[field], f"shop_gift_{field}", 0, 10**9)
        if "kind" in gift:
            value = gift["kind"]
            if not isinstance(value, str) or len(value) > 32:
                raise ProgressValidationError("invalid_shop_gift_kind")
            clean_gift["kind"] = value
        out["free_gift"] = clean_gift
    skin_lot = raw.get("daily_skin_lot")
    if skin_lot is not None:
        if not isinstance(skin_lot, dict):
            raise ProgressValidationError("invalid_shop_skin_lot")
        out["daily_skin_lot"] = _bounded_copy(skin_lot)
    for field in ("chest_daily_buys", "pack_daily_buys", "chest_buys_day",
                  "pack_buys_period", "pack_weekly_buys", "exchange_weekly_buys",
                  "exchange_buys_week"):
        if field in raw:
            counts = raw[field]
            if not isinstance(counts, dict) or len(counts) > 64:
                raise ProgressValidationError(f"invalid_shop_{field}")
            clean_counts: dict[str, int] = {}
            for key, value in counts.items():
                if not isinstance(key, str) or len(key) > 128:
                    raise ProgressValidationError(f"invalid_shop_{field}_key")
                clean_counts[key] = _integer(value, f"shop_{field}_count", 0, 1_000_000)
            out[field] = clean_counts
    return out


def _validate_diamond_rewards(raw: Any) -> dict[str, Any]:
    """Campaign-level diamond reward ledger: level key -> amount already granted."""
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_diamond_rewards")
    out: dict[str, Any] = {}
    levels = raw.get("campaign_levels")
    if levels is not None:
        if not isinstance(levels, dict) or len(levels) > 200:
            raise ProgressValidationError("invalid_diamond_rewards_levels")
        clean_levels: dict[str, int] = {}
        for key, value in levels.items():
            if not isinstance(key, str) or len(key) > 16:
                raise ProgressValidationError("invalid_diamond_rewards_key")
            try:
                int(key)
            except ValueError:
                raise ProgressValidationError("invalid_diamond_rewards_key") from None
            clean_levels[key] = _integer(value, "diamond_reward", 0, 1_000_000)
        out["campaign_levels"] = clean_levels
    return out


def _validate_daily_gifts(raw: Any) -> dict[str, Any]:
    """Daily-gift streak ledger (claimed days and last claim day)."""
    if not isinstance(raw, dict):
        raise ProgressValidationError("invalid_daily_gifts")
    out: dict[str, Any] = {}
    for field, low, high in (("claimed_count", 0, 100),
                             ("last_claim_utc_day", -2, 10**9),
                             ("total_claims", 0, 10**9),
                             ("cycles_completed", 0, 10**9),
                             ("streak_lost_from", 0, 100)):
        if field in raw:
            out[field] = _integer(raw[field], f"daily_gifts_{field}", low, high)
    return out


def _validate_tasks(raw: Any) -> dict[str, Any]:
    """Task counters plus the daily/career task rows with claimed flags."""
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ProgressValidationError("invalid_tasks")
    out: dict[str, Any] = {}
    for field, values in raw.items():
        if not isinstance(field, str) or len(field) > 128:
            raise ProgressValidationError("invalid_task_field")
        if field in ("list_tasks_you", "daily_task_career_you"):
            if not isinstance(values, list) or len(values) > 64:
                raise ProgressValidationError(f"invalid_{field}")
            clean_rows: list[Any] = []
            for row in values:
                if not isinstance(row, list) or len(row) > 8:
                    raise ProgressValidationError(f"invalid_{field}_row")
                clean_rows.append(_bounded_copy(row))
            out[field] = clean_rows
        else:
            out[field] = _bounded_copy(values)
    return out


def _validate_redeemed_promos(raw: Any) -> list[str]:
    """Promo codes already redeemed by this account (cannot redeem twice)."""
    if not isinstance(raw, list) or len(raw) > 512:
        raise ProgressValidationError("invalid_redeemed_promos")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or len(item) > 256:
            raise ProgressValidationError("invalid_redeemed_promo")
        out.append(item)
    return out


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
        "Shop": _validate_shop,
        "DiamondRewards": _validate_diamond_rewards,
        "DailyGifts": _validate_daily_gifts,
        "Tasks": _validate_tasks,
        "redeemed_promos": _validate_redeemed_promos,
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
