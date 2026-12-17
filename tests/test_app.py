import importlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """A fresh database loaded with the real bundled catalog."""
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "t.db"))
    import db
    importlib.reload(db)
    import app as app_module
    importlib.reload(app_module)
    return app_module.app.test_client()


def pid(client, q):
    return client.get(f"/api/products?q={q}").get_json()["items"][0]["id"]


def test_catalog_is_loaded_and_generic(client):
    cats = client.get("/api/categories").get_json()
    assert len(cats) >= 20 and all(c["count"] for c in cats)
    first = client.get("/api/products?q=γάλα").get_json()["items"][0]
    assert first["name"].startswith("Γάλα")
    assert first["image"].startswith("/static/catalog/items/")
    assert "price" not in first


def test_catalog_images_exist(client):
    root = os.path.dirname(os.path.dirname(__file__))
    for c in client.get("/api/categories").get_json():
        for p in client.get(f"/api/products?cat={c['slug']}&limit=200").get_json()["items"]:
            assert p["image"] or p["emoji"], p["name"]
            if p["image"]:
                assert os.path.exists(os.path.join(root, p["image"].lstrip("/"))), p["image"]


def test_reloading_catalog_keeps_ids(client):
    import db
    before = pid(client, "φέτα")
    with db.connect() as conn:
        db.set_meta(conn, "catalog_hash", "stale")
    assert db.load_catalog() is True
    assert pid(client, "φέτα") == before
    assert db.load_catalog() is False  # unchanged file: no work


def test_search_accents_and_greeklish(client):
    for q, expect in [("γάλα", "Γάλα"), ("ΓΑΛΑ", "Γάλα"), ("gala", "Γάλα"), ("feta", "Φέτα"),
                      ("ντοματες", "Ντομάτες"), ("xarti kouzinas", "Χαρτί κουζίνας")]:
        items = client.get(f"/api/products?q={q}").get_json()["items"]
        assert items and items[0]["name"].startswith(expect), (q, [i["name"] for i in items[:3]])


def test_add_merge_check_and_history(client):
    milk = pid(client, "γάλα φρέσκο")
    client.post("/api/items", json={"product_id": milk})
    s = client.post("/api/items", json={"product_id": milk}).get_json()
    assert len(s["items"]) == 1 and s["items"][0]["qty"] == 2
    item = s["items"][0]
    assert item["category_name"].startswith("Γάλατα")

    s = client.patch(f"/api/items/{item['id']}", json={"checked": True}).get_json()
    assert s["items"][0]["checked"]
    assert client.get("/api/suggestions").get_json()["frequent"][0]["id"] == milk

    client.patch(f"/api/items/{item['id']}", json={"checked": False})
    assert client.get("/api/suggestions").get_json()["frequent"] == []


def test_custom_items_and_versioning(client):
    v0 = client.get("/api/state").get_json()["version"]
    s = client.post("/api/items", json={"name": "  Φάρμακα  για τον σκύλο "}).get_json()
    assert s["version"] > v0
    assert s["items"][0]["name"] == "Φάρμακα για τον σκύλο"
    assert s["items"][0]["custom"]
    assert client.get(f"/api/state?v={s['version']}").get_json()["unchanged"]
    assert client.get("/api/products?q=farmaka").get_json()["items"][0]["custom"]


def test_custom_item_category_is_guessed(client):
    s = client.post("/api/items", json={"name": "Ντομάτες βιολογικές"}).get_json()
    assert s["items"][0]["category_name"] == "Φρέσκα Φρούτα & Λαχανικά"
    s = client.post("/api/items", json={"name": "Δώρο για τη γιαγιά"}).get_json()
    assert "Άλλα" in {i["category_name"] for i in s["items"]}


def test_clear_and_restore(client):
    s = client.post("/api/items", json={"product_id": pid(client, "φέτα")}).get_json()
    it = s["items"][0]
    client.patch(f"/api/items/{it['id']}", json={"checked": True})
    assert client.post("/api/items/clear-checked", json={}).get_json()["items"] == []
    s = client.post("/api/items/restore", json={"items": [it]}).get_json()
    assert s["items"][0]["product_id"] == it["product_id"]


def test_mutations_require_json(client):
    assert client.post("/api/items", data={"name": "x"}).status_code == 415


def test_recipe_jsonld_and_duration_parsing():
    import recipes

    html = """<!doctype html><html><head>
    <meta property="og:image" content="/img/fallback.jpg">
    <script type="application/ld+json">
    {"@context":"https://schema.org","@graph":[
      {"@type":"WebPage","name":"Test"},
      {"@type":"Recipe",
       "name":"Μουσακάς κλασικός",
       "image":["https://example.com/mousakas.jpg"],
       "recipeYield":"6 μερίδες",
       "prepTime":"PT30M",
       "cookTime":"PT1H15M",
       "recipeIngredient":["500 γρ. κιμάς μοσχαρίσιος","3 μελιτζάνες","αλάτι"],
       "recipeInstructions":[
         {"@type":"HowToSection","name":"Για τον κιμά","itemListElement":[
           {"@type":"HowToStep","text":"Σοτάρουμε το κρεμμύδι."}
         ]},
         {"@type":"HowToStep","text":"Ψήνουμε στους 180°C."}
       ]}
    ]}
    </script></head><body></body></html>"""
    data = recipes.extract_page_data(html, "https://example.com/recipe")
    assert data["kind"] == "jsonld"
    assert data["title"] == "Μουσακάς κλασικός"
    assert data["servings"] == 6
    assert data["prep_time"] == "30 λεπτά"
    assert data["cook_time"] == "1 ώρα 15 λεπτά"
    assert data["image_url"] == "https://example.com/mousakas.jpg"
    assert len(data["ingredients"]) == 3
    assert data["instructions"][0].startswith("Για τον κιμά:")


def test_recipe_url_ssrf_blocked():
    import recipes

    for bad in ["http://localhost:11434/api", "http://127.0.0.1:5050", "http://192.168.1.100/", "ftp://example.com/a"]:
        with pytest.raises(recipes.RecipeError):
            recipes._validate_url(bad)


def test_recipe_import_text_and_add_to_list(client, monkeypatch):
    import recipes

    def fake_ollama(_sys, _user):
        return {
            "title": "Μακαρόνια με κιμά",
            "servings": 4,
            "prep_time": "15 λεπτά",
            "cook_time": "35 λεπτά",
            "ingredients": [
                {"name": "Κιμάς μοσχαρίσιος", "catalog_name": "Κιμάς μοσχαρίσιος", "amount": "500 γρ.", "is_pantry": False},
                {"name": "Ντομάτα", "catalog_name": "", "amount": "2 μέτριες", "is_pantry": False},
                {"name": "Αλάτι", "catalog_name": "Αλάτι", "amount": "1 κ.γ.", "is_pantry": True},
                {"name": "Μυστικό μπαχαρικό Χ", "catalog_name": "", "amount": "1 πρέζα", "is_pantry": False},
            ],
            "steps": ["1. Τσιγαρίζουμε τον κιμά.", "Βράζουμε τα μακαρόνια."],
            "notes": "Σερβίρεται ζεστό.",
        }

    monkeypatch.setattr(recipes, "_call_ollama", fake_ollama)

    res = client.post("/api/recipes/import", json={"text": "Υλικά: 500 γρ κιμάς, 2 ντομάτες, αλάτι, μυστικό μπαχαρικό Χ."})
    assert res.status_code == 201, res.get_json()
    rec = res.get_json()
    assert rec["title"] == "Μακαρόνια με κιμά"
    assert rec["steps"] == ["Τσιγαρίζουμε τον κιμά.", "Βράζουμε τα μακαρόνια."]
    by_name = {i["name"]: i for i in rec["ingredients"]}
    assert by_name["Ντομάτες"]["product_id"] is not None
    assert by_name["Αλάτι"]["is_pantry"] is True
    assert by_name["Μυστικό μπαχαρικό Χ"]["product_id"] is None

    # List recipes includes it
    lst = client.get("/api/recipes").get_json()["recipes"]
    assert len(lst) == 1 and lst[0]["ingredient_count"] == 4

    # Add non-pantry items with doubled servings (4 -> 8)
    non_pantry_ids = [i["id"] for i in rec["ingredients"] if not i["is_pantry"]]
    added = client.post(
        f"/api/recipes/{rec['id']}/add-to-list",
        json={"ingredient_ids": non_pantry_ids, "servings": 8},
    ).get_json()
    assert added["added_count"] == 3
    names = {it["name"]: it for it in added["items"]}
    assert "Ντομάτες" in names and "4 μέτριες (Μακαρόνια με κιμά)" == names["Ντομάτες"]["note"]
    assert "Μυστικό μπαχαρικό Χ" in names
    assert "Αλάτι" not in names

    # Adding again merges note cleanly without duplicating
    added2 = client.post(
        f"/api/recipes/{rec['id']}/add-to-list",
        json={"ingredient_ids": [by_name["Ντομάτες"]["id"]], "servings": 4},
    ).get_json()
    tomato = next(it for it in added2["items"] if it["name"] == "Ντομάτες")
    assert "4 μέτριες (Μακαρόνια με κιμά)" in tomato["note"]
    assert "2 μέτριες (Μακαρόνια με κιμά)" in tomato["note"]

    # Edit and delete
    upd = client.patch(
        f"/api/recipes/{rec['id']}",
        json={"title": "Μακαρόνια με κιμά (σπιτικά)", "servings": 6},
    ).get_json()
    assert upd["title"] == "Μακαρόνια με κιμά (σπιτικά)" and upd["servings"] == 6

    d = client.delete(f"/api/recipes/{rec['id']}")
    assert d.status_code == 200
    assert client.get("/api/recipes").get_json()["recipes"] == []


def test_scale_amount_ranges_fractions_and_large_servings(client):
    import app as app_module

    assert app_module._scale_amount("2-3 κ.γ.", 2.0) == "4-6 κ.γ."
    assert app_module._scale_amount("½ κ.γ.", 2.0) == "1 κ.γ."
    assert app_module._scale_amount("¼ κ.γ.", 2.0) == "0,5 κ.γ."
    assert app_module._scale_amount("1 ½ κ.γ.", 2.0) == "3 κ.γ."
    assert app_module._scale_amount("500 γρ.", 80 / 75) == "533 γρ."
    assert app_module._scale_amount("800 γρ.", 2.0) == "1600 γρ."

    rec = client.post("/api/recipes", json={
        "title": "Μελομακάρονα",
        "servings": 75,
        "ingredients": [{"name": "Ζάχαρη", "amount": "800 γρ."}, {"name": "Κανέλα", "amount": "2-3 κ.γ."}],
    }).get_json()
    assert rec["servings"] == 75
    upd = client.patch(f"/api/recipes/{rec['id']}", json={"servings": 150}).get_json()
    assert upd["servings"] == 150


def test_strict_catalog_matching_and_html_ing_notes(client):
    import db
    import recipes

    # HTML .ing-note enrichment + γ.ό.χ. abbreviation expansion
    html = """<!doctype html><html><head>
    <script type="application/ld+json">
    {"@type":"Recipe","name":"Κουραμπιέδες",
     "recipeIngredient":["1 κ.γ. λικέρ πικραμύγδαλο","900 γρ. αλεύρι γ.ό.χ."],
     "recipeInstructions":["Ψήνουμε."]}
    </script></head><body>
    <ul>
      <li><label><span><strong>1</strong> <strong>κ.γ.</strong> λικέρ πικραμύγδαλο<span class="ing-note">, ή κονιάκ ή ρούμι</span></span></label></li>
    </ul></body></html>"""
    page = recipes.extract_page_data(html, "https://akispetretzikis.com/recipe/test")
    assert "ή κονιάκ ή ρούμι" in page["ingredients"][0]
    assert "για όλες τις χρήσεις" in page["ingredients"][1]

    # Strict catalog matching: no false collapses, keeps specific variant names
    with db.connect() as conn:
        matched = recipes.match_ingredients_to_catalog(conn, [
            {"name": "Άχνη ζάχαρη", "amount": "220 γρ."},
            {"name": "Αλεύρι για όλες τις χρήσεις", "amount": "900 γρ."},
            {"name": "Αλεύρι φαρίνα", "amount": "500 γρ."},
            {"name": "Μοσχοκάρυδο", "amount": "¼ κ.γ."},
            {"name": "Μαγειρική σόδα", "amount": "1 κ.γ."},
            {"name": "Νερό", "amount": "500 γρ."},
            {"name": "Λικέρ πικραμύγδαλο", "amount": "1 κ.γ., ή κονιάκ ή ρούμι"},
            {"name": "Βούτυρο", "amount": "500 γρ."},
            {"name": "Ξύσμα πορτοκαλιού", "amount": "1"},
        ])
    by_name = {m["name"]: m for m in matched}
    assert by_name["Άχνη ζάχαρη"]["product_id"] is not None
    assert by_name["Αλεύρι για όλες τις χρήσεις"]["product_id"] != by_name["Αλεύρι φαρίνα"]["product_id"]
    assert by_name["Μοσχοκάρυδο"]["product_id"] is not None
    assert by_name["Μαγειρική σόδα"]["product_id"] is not None
    assert by_name["Νερό"]["product_id"] is None and by_name["Νερό"]["is_pantry"] is True
    assert by_name["Βούτυρο"]["is_pantry"] is False
    assert by_name["Ξύσμα πορτοκαλιού"]["product_id"] is None
    # Specific liqueur keeps full name while linking to generic Λικέρ product
    assert "Λικέρ πικραμύγδαλο" in by_name
    assert by_name["Λικέρ πικραμύγδαλο"]["product_id"] is not None

    # Adding Λικέρ πικραμύγδαλο to shopping list preserves "πικραμύγδαλο" in the note
    rec = client.post("/api/recipes", json={
        "title": "Κουραμπιέδες",
        "servings": 40,
        "ingredients": [{"name": "Λικέρ πικραμύγδαλο", "amount": "1 κ.γ., ή κονιάκ ή ρούμι"}],
    }).get_json()
    res = client.post(f"/api/recipes/{rec['id']}/add-to-list", json={}).get_json()
    item = res["items"][0]
    assert item["name"] == "Λικέρ"
    assert "πικραμύγδαλο" in item["note"] and "ή κονιάκ ή ρούμι" in item["note"]
