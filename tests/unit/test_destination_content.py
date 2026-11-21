"""Curated destination descriptions: shape, coverage and how the seed script merges them."""

import importlib.util
import json
from typing import Any

from app.nlp.intent_classifier import PROJECT_ROOT

DATA = PROJECT_ROOT / "data"
TOP_10 = ["djerba", "tunis", "sousse", "hammamet", "tozeur", "monastir", "tabarka", "kairouan", "sidi-bou-said", "douz"]


def load_seed_module() -> Any:
    spec = importlib.util.spec_from_file_location("seed_destinations", PROJECT_ROOT / "scripts" / "seed_destinations.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_top_ten_destinations_are_described_briefly() -> None:
    texts = json.loads((DATA / "destinations.json").read_text(encoding="utf-8"))
    assert set(TOP_10) <= set(texts)
    for slug in TOP_10:
        for key in ("description_fr", "description_en"):
            text = texts[slug][key]
            assert text.strip() and len(text) <= 300, (slug, key)  # they are shown in chat bubbles
            assert 1 <= text.count(". ") + 1 <= 3, (slug, key)


def test_every_description_belongs_to_a_catalogue_entry() -> None:
    texts = json.loads((DATA / "destinations.json").read_text(encoding="utf-8"))
    gazetteer = json.loads((DATA / "destinations_gazetteer.json").read_text(encoding="utf-8"))["destinations"]
    catalogue = {e["slug"] for e in load_seed_module().catalogue_entries(gazetteer)}
    assert set(texts) <= catalogue


def test_thirty_international_destinations_are_fully_described() -> None:
    gazetteer = json.loads((DATA / "destinations_gazetteer.json").read_text(encoding="utf-8"))["destinations"]
    texts = json.loads((DATA / "destinations.json").read_text(encoding="utf-8"))
    carried = [e for e in load_seed_module().catalogue_entries(gazetteer) if e.get("tunisian", True) is False]
    assert len(carried) == 30 and len(carried) + 25 == 55
    allowed_tags = {"beach", "culture", "luxury", "budget", "family", "business", "nightlife", "nature"}
    for e in carried:
        slug = e["slug"]
        assert slug == slug.lower() and " " not in slug, slug
        assert all(e.get(k) for k in ("name_fr", "name_en", "name_ar", "region", "display", "lat", "lon")), slug
        assert e["type"] in {"city", "beach", "cultural", "business"} and 2 <= len(e["tags"]) <= 4, slug
        assert set(e["tags"]) <= allowed_tags and e["best_months"] and all(1 <= m <= 12 for m in e["best_months"]), slug
        assert e["avg_budget_tnd"] > 0, slug
        for key in ("description_fr", "description_en"):
            text = texts[slug][key]
            assert text.strip() and text.count(". ") + 1 <= 2, (slug, key)  # two sentences at most


def test_recognition_only_places_are_not_seeded() -> None:
    gazetteer = json.loads((DATA / "destinations_gazetteer.json").read_text(encoding="utf-8"))["destinations"]
    slugs = {e["slug"] for e in load_seed_module().catalogue_entries(gazetteer)}
    assert {"marseille", "lyon"}.isdisjoint(slugs) and len(slugs) == 55


def test_gazetteer_has_25_tunisian_and_international_entries() -> None:
    entries = json.loads((DATA / "destinations_gazetteer.json").read_text(encoding="utf-8"))["destinations"]
    assert sum(1 for e in entries if e.get("tunisian", True)) == 25
    international = [e for e in entries if e.get("tunisian") is False]
    assert {"paris", "rome", "london", "madrid", "dubai", "istanbul", "barcelona"} <= {e["slug"] for e in international}
    assert all(e.get("display") for e in international)
    assert len({e["slug"] for e in entries}) == len(entries)


def test_to_row_merges_descriptions_only_when_present() -> None:
    seed = load_seed_module()
    entry = {"slug": "djerba", "names": ["djerba", "جربة"], "region": "Médenine", "tags": ["beach"],
             "best_months": [5], "avg_budget_tnd": 800}
    with_text = seed.to_row(entry, {"djerba": {"description_fr": "Texte.", "description_en": "Text."}})
    assert with_text["description_fr"] == "Texte." and with_text["description_en"] == "Text."
    without = seed.to_row(entry, {})
    assert "description_fr" not in without and "description_en" not in without  # existing DB text is never wiped
    assert without["name_fr"] == "Djerba" and without["name_ar"] == "جربة"


def test_to_row_uses_the_explicit_names_of_international_entries() -> None:
    seed = load_seed_module()
    row = seed.to_row({"slug": "london", "names": ["london", "londres"], "name_fr": "Londres", "name_en": "London",
                       "name_ar": "لندن", "region": "Europe", "tags": ["culture"], "best_months": [6]}, {})
    assert (row["name_fr"], row["name_en"], row["name_ar"]) == ("Londres", "London", "لندن")
