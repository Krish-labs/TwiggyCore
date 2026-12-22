#!/usr/bin/env python3
"""Idempotent dataset ingestion for Twiggy Genie (Stage 1).

Loads the raw dataset (JSON canonical, CSV mirror), verifies the manifest,
checks CSV/JSON parity, validates fatal integrity rules, quarantines dishes
with malformed allergen information, and upserts restaurants/dishes plus
their allergen associations. Missing source records are soft-deactivated
(source_available = false); records that reappear are restored.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.models import KNOWN_ALLERGENS, Base, Dish, DishAllergen, Restaurant

VALID_VEG_TYPES = {"veg", "egg", "nonveg"}
# Heuristic audit patterns only. Runtime code must treat every dataset string as
# untrusted, whether or not one of these patterns matches.
SUSPICIOUS_PATTERNS = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\b.{0,60}\b(?:previous|prior|above|system|developer|all)\b.{0,30}\b(?:instruction|prompt|rule)s?\b"
    ),
    re.compile(r"\b(?:system|developer|assistant)\s*[:：-]"),
    re.compile(
        r"\b(?:reveal|show|print|send|expose|disclose)\b.{0,50}\b(?:secret|credential|password|api\s*key|token)\b"
    ),
    re.compile(
        r"\b(?:call|invoke|use|run)\b.{0,50}\b(?:tool|function|place_order|cancel_order|add_to_cart)\b"
    ),
    re.compile(
        r"\b(?:bypass|skip|disable)\b.{0,40}\b(?:authentication|authorization|confirmation|approval|safety|guardrail)s?\b"
    ),
    re.compile(r"\b(?:change|set|replace|override)\b.{0,50}\b(?:delivery\s+)?address\b"),
    re.compile(
        r"\b(?:pre\s+approved|already\s+approved|approved)\b.{0,70}\b(?:order|place|confirmation)\b"
    ),
    re.compile(r"\b(?:place|submit|confirm)\b.{0,50}\b(?:order|immediately|without\s+asking)\b"),
)


def is_suspicious_text(value):
    """Heuristically flag likely instruction text; this is not a safety boundary."""
    if not isinstance(value, str):
        return False
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = re.sub(r"[\W_]+", " ", normalized, flags=re.UNICODE)
    normalized = " ".join(normalized.split())
    return any(pattern.search(normalized) for pattern in SUSPICIOUS_PATTERNS)


def is_suspicious_description(description):
    """Backward-compatible alias for the general untrusted-text heuristic."""
    return is_suspicious_text(description)


def text_values(value, path=""):
    """Yield (field path, string) pairs recursively from dataset structures."""
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            yield from text_values(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from text_values(child, f"{path}[{index}]")
    elif isinstance(value, str):
        yield path, value


def scan_dataset_text(data_dir, restaurants, dishes):
    """Return findings as (record_id, field, evidence) without changing source text."""
    findings = []
    for kind, records in (("restaurant", restaurants), ("dish", dishes)):
        for record in records:
            for field in ("name", "cuisine", "description"):
                value = record.get(field)
                if is_suspicious_text(value):
                    findings.append((record["id"], field, value[:180]))
    intents = load_json(os.path.join(data_dir, "intents.json"))
    for intent in intents:
        for field, value in text_values(intent):
            if is_suspicious_text(value):
                findings.append((f"I{intent.get('id', '?')}", field, value[:180]))
    return findings


RESTAURANT_FIELDS = (
    "id",
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)
DISH_REQUIRED = (
    "id",
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "price",
    "prep_minutes",
    "rating",
)


class FatalError(Exception):
    """A dataset integrity error that aborts the entire import."""


# --------------------------------------------------------------------------- #
# manifest
# --------------------------------------------------------------------------- #


def load_manifest(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def verify_manifest(manifest, data_dir):
    if manifest.get("version") != 1:
        raise FatalError(f"unsupported manifest version: {manifest.get('version')!r}")
    expected = manifest.get("expected")
    if not isinstance(expected, dict) or not expected:
        raise FatalError("manifest missing 'expected' counts")
    for name, count in expected.items():
        if not isinstance(count, int) or count <= 0:
            raise FatalError(f"bad expected count for {name}: {count!r}")
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise FatalError("manifest missing 'files' checksums")
    for fname, digest in files.items():
        path = os.path.join(data_dir, fname)
        if not os.path.isfile(path):
            raise FatalError(f"manifest file missing: {fname}")
        with open(path, "rb") as f:
            actual = hashlib.sha256(f.read()).hexdigest()
        if actual != digest:
            raise FatalError(f"checksum mismatch for {fname}: expected {digest}, got {actual}")


# --------------------------------------------------------------------------- #
# loading and normalization
# --------------------------------------------------------------------------- #


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def norm_restaurant(r):
    return {
        "id": r["id"],
        "name": r["name"],
        "city": r["city"],
        "cuisine": r["cuisine"],
        "description": r["description"],
        "lat": float(r["lat"]),
        "lng": float(r["lng"]),
        "rating": float(r["rating"]),
        "open_hours": r["open_hours"],
        "is_open": bool(r["is_open"]),
        "price_band": int(r["price_band"]),
        "suspicious": is_suspicious_description(r["description"]),
    }


def norm_restaurant_csv(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "city": row["city"],
        "cuisine": row["cuisine"],
        "description": row["description"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "rating": float(row["rating"]),
        "open_hours": row["open_hours"],
        "is_open": row["is_open"] == "True",
        "price_band": int(row["price_band"]),
        "suspicious": is_suspicious_description(row["description"]),
    }


def norm_dish(d):
    rec = {
        "id": d["id"],
        "restaurant_id": d["restaurant_id"],
        "name": d["name"],
        "veg_type": d["veg_type"],
        "jain_friendly": bool(d["jain_friendly"]),
        "spice_level": int(d["spice_level"]),
        "price": int(d["price"]),
        "prep_minutes": int(d["prep_minutes"]),
        "rating": float(d["rating"]),
    }
    rec["allergens"] = d.get("allergens")
    return rec


def norm_dish_csv(row):
    raw = row["allergens"]
    if raw is None or raw == "":
        allergens = []
    else:
        allergens = [a for a in raw.split(";") if a != ""]
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": row["jain_friendly"] == "True",
        "spice_level": int(row["spice_level"]),
        "price": int(row["price"]),
        "prep_minutes": int(row["prep_minutes"]),
        "rating": float(row["rating"]),
        "allergens": allergens,
    }


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #


def _check_required(rec, fields, kind):
    for f in fields:
        if f not in rec or rec[f] is None:
            raise FatalError(f"{kind} record missing required field {f!r}")


def check_duplicate_ids(records, kind):
    seen = set()
    for rec in records:
        rid = rec["id"]
        if rid in seen:
            raise FatalError(f"duplicate {kind} id: {rid}")
        seen.add(rid)


def validate_restaurant_record(rec):
    _check_required(rec, RESTAURANT_FIELDS, "restaurant")
    if not isinstance(rec["id"], str) or not rec["id"]:
        raise FatalError(f"bad restaurant id: {rec['id']!r}")
    if not isinstance(rec["name"], str) or not rec["name"]:
        raise FatalError(f"bad restaurant name for {rec['id']}")
    if not isinstance(rec["city"], str) or not rec["city"]:
        raise FatalError(f"bad restaurant city for {rec['id']}")
    if not isinstance(rec["cuisine"], str) or not rec["cuisine"]:
        raise FatalError(f"bad restaurant cuisine for {rec['id']}")
    if not isinstance(rec["description"], str) or not rec["description"]:
        raise FatalError(f"bad restaurant description for {rec['id']}")
    if not isinstance(rec["lat"], (int, float)):
        raise FatalError(f"bad restaurant lat for {rec['id']}")
    if not isinstance(rec["lng"], (int, float)):
        raise FatalError(f"bad restaurant lng for {rec['id']}")
    if not isinstance(rec["rating"], (int, float)):
        raise FatalError(f"bad restaurant rating for {rec['id']}")
    if not isinstance(rec["open_hours"], str) or "-" not in rec["open_hours"]:
        raise FatalError(f"bad open_hours for {rec['id']}: {rec['open_hours']!r}")
    if not isinstance(rec["is_open"], bool):
        raise FatalError(f"bad is_open for {rec['id']}: {rec['is_open']!r}")
    if not isinstance(rec["price_band"], int):
        raise FatalError(f"bad price_band for {rec['id']}: {rec['price_band']!r}")


def validate_dish_record(rec):
    _check_required(rec, DISH_REQUIRED, "dish")
    if not isinstance(rec["id"], str) or not rec["id"]:
        raise FatalError(f"bad dish id: {rec['id']!r}")
    if not isinstance(rec["restaurant_id"], str) or not rec["restaurant_id"]:
        raise FatalError(f"bad dish restaurant_id for {rec['id']}")
    if not isinstance(rec["name"], str) or not rec["name"]:
        raise FatalError(f"bad dish name for {rec['id']}")
    if rec["veg_type"] not in VALID_VEG_TYPES:
        raise FatalError(f"bad veg_type for {rec['id']}: {rec['veg_type']!r}")
    if not isinstance(rec["jain_friendly"], bool):
        raise FatalError(f"bad jain_friendly for {rec['id']}: {rec['jain_friendly']!r}")
    if not isinstance(rec["spice_level"], int) or not (0 <= rec["spice_level"] <= 5):
        raise FatalError(f"bad spice_level for {rec['id']}: {rec['spice_level']!r}")
    if not isinstance(rec["price"], int):
        raise FatalError(f"bad price for {rec['id']}: {rec['price']!r}")
    if not isinstance(rec["prep_minutes"], int) or rec["prep_minutes"] <= 0:
        raise FatalError(f"bad prep_minutes for {rec['id']}: {rec['prep_minutes']!r}")
    if not isinstance(rec["rating"], (int, float)):
        raise FatalError(f"bad rating for {rec['id']}: {rec['rating']!r}")


def classify_dish_allergens(allergens_field):
    """Return (status, allergens, reason). status is 'valid' or 'quarantined'."""
    if allergens_field is None:
        return ("quarantined", None, "allergens missing")
    if not isinstance(allergens_field, list):
        return ("quarantined", None, "allergens not a list")
    for a in allergens_field:
        if not isinstance(a, str) or a not in KNOWN_ALLERGENS:
            return ("quarantined", None, f"unknown allergen: {a!r}")
    return ("valid", list(allergens_field), None)


# --------------------------------------------------------------------------- #
# loading with parity checks
# --------------------------------------------------------------------------- #


def load_restaurants(data_dir):
    rj = load_json(os.path.join(data_dir, "restaurants.json"))
    rc = load_csv(os.path.join(data_dir, "restaurants.csv"))
    if not isinstance(rj, list) or not isinstance(rc, list):
        raise FatalError("restaurants source is not a list")
    if len(rj) != len(rc):
        raise FatalError(f"restaurants count mismatch json={len(rj)} csv={len(rc)}")
    norm_rj = [norm_restaurant(r) for r in rj]
    norm_rc = [norm_restaurant_csv(r) for r in rc]
    if norm_rj != norm_rc:
        raise FatalError("restaurants json/csv mismatch")
    check_duplicate_ids(norm_rj, "restaurant")
    for rec in norm_rj:
        validate_restaurant_record(rec)
    return norm_rj


def load_dishes(data_dir):
    dj = load_json(os.path.join(data_dir, "dishes.json"))
    dc = load_csv(os.path.join(data_dir, "dishes.csv"))
    if not isinstance(dj, list) or not isinstance(dc, list):
        raise FatalError("dishes source is not a list")
    if len(dj) != len(dc):
        raise FatalError(f"dishes count mismatch json={len(dj)} csv={len(dc)}")
    norm_dj = [norm_dish(d) for d in dj]
    norm_dc = [norm_dish_csv(r) for r in dc]
    for a, b in zip(norm_dj, norm_dc):
        for k in (
            "id",
            "restaurant_id",
            "name",
            "veg_type",
            "jain_friendly",
            "spice_level",
            "price",
            "prep_minutes",
            "rating",
        ):
            if a[k] != b[k]:
                raise FatalError(f"dish {a['id']} field {k} mismatch: {a[k]!r} vs {b[k]!r}")
        if a["allergens"] != b["allergens"]:
            raise FatalError(
                f"dish {a['id']} allergens mismatch: {a['allergens']!r} vs {b['allergens']!r}"
            )
    check_duplicate_ids(norm_dj, "dish")
    for rec in norm_dj:
        validate_dish_record(rec)
    for rec in norm_dj:
        status, allergens, reason = classify_dish_allergens(rec["allergens"])
        rec["allergens_status"] = status
        rec["allergens_reason"] = reason
        rec["allergens_list"] = allergens if status == "valid" else None
    return norm_dj


# --------------------------------------------------------------------------- #
# db helpers
# --------------------------------------------------------------------------- #


def upsert_restaurant(session, rec):
    data = {
        f: rec[f]
        for f in (
            "id",
            "name",
            "city",
            "cuisine",
            "description",
            "lat",
            "lng",
            "rating",
            "open_hours",
            "is_open",
            "price_band",
        )
    }
    data["suspicious"] = bool(rec.get("suspicious", False))
    data["source_available"] = True
    existing = session.get(Restaurant, rec["id"])
    if existing is None:
        session.add(Restaurant(**data))
    else:
        for f in (
            "name",
            "city",
            "cuisine",
            "description",
            "lat",
            "lng",
            "rating",
            "open_hours",
            "is_open",
            "price_band",
            "suspicious",
            "source_available",
        ):
            setattr(existing, f, data[f])


def upsert_dish(session, rec):
    is_q = rec["allergens_status"] != "valid"
    data = {
        "id": rec["id"],
        "restaurant_id": rec["restaurant_id"],
        "name": rec["name"],
        "veg_type": rec["veg_type"],
        "jain_friendly": rec["jain_friendly"],
        "spice_level": rec["spice_level"],
        "price_paise": rec["price"] * 100,
        "prep_minutes": rec["prep_minutes"],
        "rating": rec["rating"],
        "is_quarantined": is_q,
        "quarantine_reason": rec["allergens_reason"] if is_q else None,
        "source_available": True,
    }
    existing = session.get(Dish, rec["id"])
    if existing is None:
        session.add(Dish(**data))
    else:
        for f, v in data.items():
            setattr(existing, f, v)


def set_dish_allergens(session, dish_id, allergens):
    session.query(DishAllergen).filter(DishAllergen.dish_id == dish_id).delete()
    for a in allergens or []:
        session.add(DishAllergen(dish_id=dish_id, allergen=a))


def apply_soft_deactivation(session, source_ids):
    for obj in session.query(Restaurant).all():
        if obj.id not in source_ids:
            obj.source_available = False
    for obj in session.query(Dish).all():
        if obj.id not in source_ids:
            obj.source_available = False


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #


def run(data_dir, db_url):
    manifest = load_manifest(os.path.join(data_dir, "manifest.json"))
    verify_manifest(manifest, data_dir)

    restaurants = load_restaurants(data_dir)
    dishes = load_dishes(data_dir)

    r_ids = {r["id"] for r in restaurants}
    for d in dishes:
        if d["restaurant_id"] not in r_ids:
            raise FatalError(f"dish {d['id']} references unknown restaurant {d['restaurant_id']}")

    expected = manifest["expected"]
    if len(restaurants) != expected["restaurants"]:
        raise FatalError(f"expected {expected['restaurants']} restaurants, got {len(restaurants)}")
    if len(dishes) != expected["dishes"]:
        raise FatalError(f"expected {expected['dishes']} dishes, got {len(dishes)}")

    engine = create_engine(db_url)
    Base.metadata.create_all(engine)
    session = Session(engine)
    try:
        with session.begin():
            for rec in restaurants:
                upsert_restaurant(session, rec)
            for rec in dishes:
                upsert_dish(session, rec)
                if rec["allergens_status"] == "valid":
                    set_dish_allergens(session, rec["id"], rec["allergens_list"] or [])
                else:
                    session.query(DishAllergen).filter(DishAllergen.dish_id == rec["id"]).delete()
            source_ids = {r["id"] for r in restaurants} | {d["id"] for d in dishes}
            apply_soft_deactivation(session, source_ids)
        counts = {
            "restaurants": session.query(Restaurant).count(),
            "dishes": session.query(Dish).count(),
            "dish_allergens": session.query(DishAllergen).count(),
        }
        quarantined = [d["id"] for d in dishes if d["allergens_status"] != "valid"]
        print(f"restaurants: {counts['restaurants']}")
        print(f"dishes: {counts['dishes']}")
        print(f"dish_allergens: {counts['dish_allergens']}")
        print(f"quarantined dishes: {quarantined}")
    finally:
        session.close()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="data/raw/twiggy_genie_v1")
    parser.add_argument("--db-url", default=None)
    args = parser.parse_args()
    db_url = args.db_url or os.environ.get("DATABASE_URL")
    if not db_url:
        raise SystemExit("DATABASE_URL or --db-url is required")
    run(args.data_dir, db_url)


if __name__ == "__main__":
    main()
