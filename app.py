"""Vibe Supermarket: one shared shopping list for the house. No accounts — it lives
behind Tailscale like the other self-hosted apps, so everyone who can reach it can edit it.

The catalog is generic ("Γάλα", not a specific brand) and ships with the app in
static/catalog/ — the server never contacts any shop."""
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from flask import Flask, abort, jsonify, render_template, request, send_from_directory

import db
import recipes

# python:3.12-slim has no /etc/mime.types, so .webp would go out as octet-stream.
mimetypes.add_type("image/webp", ".webp")

app = Flask(__name__)
app.json.ensure_ascii = False

ASSET_VERSION = str(int(time.time()))


# --------------------------------------------------------------------------- helpers

def body():
    if not request.is_json:
        # JSON-only mutations: a cross-site <form> can't send application/json without
        # a CORS preflight, which this app never answers. That's the CSRF guard.
        abort(415)
    return request.get_json(silent=True) or {}


def product_dict(r, extra=None):
    d = {
        "id": r["id"],
        "name": r["name"],
        "image": r["image"],
        "emoji": r["emoji"],
        "category": r["category_slug"],
        "custom": bool(r["custom"]),
    }
    if extra:
        d.update(extra)
    return d


def list_state(conn):
    version = int(db.get_meta(conn, "version", "1"))
    recipes_version = int(db.get_meta(conn, "recipes_version", "1"))
    rows = conn.execute(
        """SELECT li.*, p.image, p.emoji, p.custom,
                  COALESCE(p.category_slug, '') AS category_slug,
                  COALESCE(c.name, 'Άλλα') AS category_name,
                  COALESCE(c.position, 999) AS category_pos,
                  (f.product_id IS NOT NULL) AS favorite
           FROM list_items li
           LEFT JOIN products p ON p.id = li.product_id
           LEFT JOIN categories c ON c.slug = p.category_slug
           LEFT JOIN favorites f ON f.product_id = li.product_id
           ORDER BY li.checked, category_pos, li.added_at"""
    ).fetchall()
    items = [{
        "id": r["id"],
        "product_id": r["product_id"],
        "name": r["name"],
        "qty": r["qty"],
        "note": r["note"],
        "checked": bool(r["checked"]),
        "image": r["image"],
        "emoji": r["emoji"],
        "custom": bool(r["custom"]) if r["custom"] is not None else True,
        "favorite": bool(r["favorite"]),
        "category": r["category_slug"],
        "category_name": r["category_name"],
        "category_pos": r["category_pos"],
        "added_at": r["added_at"],
    } for r in rows]
    return {"version": version, "recipes_version": recipes_version, "items": items}


def changed(conn):
    db.bump_version(conn)
    conn.commit()
    return jsonify(list_state(conn))


# --------------------------------------------------------------------------- pages & files

@app.get("/")
def index():
    return render_template("index.html", v=ASSET_VERSION)


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")


# --------------------------------------------------------------------------- shared list

@app.get("/api/state")
def state():
    with db.connect() as conn:
        version = int(db.get_meta(conn, "version", "1"))
        if request.args.get("v") == str(version):
            return jsonify({"version": version, "unchanged": True})
        return jsonify(list_state(conn))


def _add(conn, product_id, name, qty=1.0, note=""):
    """Add to the list, or bump the quantity if the same thing is already on it unchecked."""
    if product_id:
        existing = conn.execute(
            "SELECT id, qty FROM list_items WHERE product_id = ? AND checked = 0", (product_id,)
        ).fetchone()
    else:
        existing = conn.execute(
            "SELECT id, qty FROM list_items WHERE product_id IS NULL AND name = ? AND checked = 0", (name,)
        ).fetchone()
    if existing:
        conn.execute("UPDATE list_items SET qty = ? WHERE id = ?", (existing["qty"] + qty, existing["id"]))
        return existing["id"]
    cur = conn.execute(
        "INSERT INTO list_items(product_id, name, qty, note, added_at) VALUES (?, ?, ?, ?, ?)",
        (product_id, name, qty, note, datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    return cur.lastrowid


def _custom_product(conn, name, category=None):
    """Find or create one of our own products (things Sklavenitis doesn't have)."""
    name = " ".join(name.split())[:120]
    row = conn.execute(
        "SELECT id, category_slug FROM products WHERE custom = 1 AND lower(name) = lower(?)", (name,)
    ).fetchone()
    if row:
        category = category or row["category_slug"] or _guess_category(conn, name)
        conn.execute("UPDATE products SET category_slug = ?, active = 1 WHERE id = ?", (category, row["id"]))
        return row["id"]
    cur = conn.execute(
        "INSERT INTO products(name, category_slug, search, custom, active) VALUES (?, ?, ?, 1, 1)",
        (name, category or _guess_category(conn, name), db.search_text(name)),
    )
    return cur.lastrowid


def _guess_category(conn, name):
    """Put our own 'Ντομάτες βιολογικές' in the produce aisle: the category of a catalog
    item whose name starts with one of our words, else the most common category among
    items with a word starting like one of ours (longest words first). Short words
    ("για", "και") are ignored so they can't drag things into the yoghurt aisle."""
    words = [w for w in name.split() if len(w) >= 4]
    for word in sorted(words, key=len, reverse=True):
        norm = db.normalize(word)
        stem = db.stem(db.fold(norm))
        prefix = norm[:max(3, len(stem))]
        row = conn.execute(
            """SELECT category_slug FROM products
               WHERE custom = 0 AND active = 1 AND (search LIKE ? OR search LIKE ?)
               ORDER BY rank LIMIT 1""",
            (f"{prefix}%", f"%| {stem}%"),
        ).fetchone()
        if row:
            return row["category_slug"]
    for word in sorted(words, key=len, reverse=True):
        norm = db.normalize(word)
        stem = db.stem(db.fold(norm))
        row = conn.execute(
            """SELECT category_slug, COUNT(*) n FROM products
               WHERE custom = 0 AND active = 1 AND (search LIKE ? OR search LIKE ?)
               GROUP BY 1 ORDER BY n DESC LIMIT 1""",
            (f"% {norm[:max(3, len(stem))]}%", f"% {stem}%"),
        ).fetchone()
        if row:
            return row["category_slug"]
    return None


@app.post("/api/items")
def add_item():
    data = body()
    qty = max(0.1, float(data.get("qty") or 1))
    with db.connect() as conn:
        pid = data.get("product_id")
        if pid:
            row = conn.execute("SELECT id, name FROM products WHERE id = ?", (pid,)).fetchone()
            if not row:
                abort(404)
            _add(conn, row["id"], row["name"], qty)
        else:
            name = (data.get("name") or "").strip()
            if not name:
                abort(400)
            pid = _custom_product(conn, name, data.get("category"))
            row = conn.execute("SELECT name FROM products WHERE id = ?", (pid,)).fetchone()
            _add(conn, pid, row["name"], qty)
        return changed(conn)


@app.patch("/api/items/<int:item_id>")
def update_item(item_id):
    data = body()
    with db.connect() as conn:
        item = conn.execute("SELECT * FROM list_items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            return jsonify(list_state(conn))  # someone else already removed it
        if "qty" in data:
            qty = float(data["qty"])
            if qty <= 0:
                conn.execute("DELETE FROM list_items WHERE id = ?", (item_id,))
                return changed(conn)
            conn.execute("UPDATE list_items SET qty = ? WHERE id = ?", (qty, item_id))
        if "note" in data:
            conn.execute("UPDATE list_items SET note = ? WHERE id = ?", (str(data["note"])[:300], item_id))
        if "checked" in data and bool(data["checked"]) != bool(item["checked"]):
            if data["checked"]:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                conn.execute("UPDATE list_items SET checked = 1, checked_at = ? WHERE id = ?", (now, item_id))
                conn.execute(
                    "INSERT INTO purchases(product_id, list_item_id, name, qty) VALUES (?, ?, ?, ?)",
                    (item["product_id"], item_id, item["name"], item["qty"]),
                )
            else:
                conn.execute("UPDATE list_items SET checked = 0, checked_at = NULL WHERE id = ?", (item_id,))
                conn.execute("DELETE FROM purchases WHERE list_item_id = ?", (item_id,))
        return changed(conn)


@app.delete("/api/items/<int:item_id>")
def delete_item(item_id):
    with db.connect() as conn:
        conn.execute("DELETE FROM list_items WHERE id = ?", (item_id,))
        return changed(conn)


@app.post("/api/items/clear-checked")
def clear_checked():
    body()
    with db.connect() as conn:
        conn.execute("DELETE FROM list_items WHERE checked = 1")
        return changed(conn)


@app.post("/api/items/restore")
def restore_items():
    """Undo for delete / clear: put the given items back."""
    data = body()
    with db.connect() as conn:
        for it in data.get("items", [])[:500]:
            pid = it.get("product_id")
            if pid and not conn.execute("SELECT 1 FROM products WHERE id = ?", (pid,)).fetchone():
                pid = None
            conn.execute(
                "INSERT INTO list_items(product_id, name, qty, note, checked, added_at) VALUES (?, ?, ?, ?, ?, ?)",
                (pid, it.get("name") or "?", float(it.get("qty") or 1), it.get("note") or "",
                 1 if it.get("checked") else 0,
                 it.get("added_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
        return changed(conn)


# --------------------------------------------------------------------------- catalog

@app.get("/api/categories")
def categories():
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT c.slug, c.name, c.image, COUNT(p.id) AS n
               FROM categories c LEFT JOIN products p ON p.category_slug = c.slug AND p.active = 1
               GROUP BY c.slug ORDER BY c.position"""
        ).fetchall()
        return jsonify([{"slug": r["slug"], "name": r["name"], "image": r["image"], "count": r["n"]}
                        for r in rows])


def _annotate(conn, rows):
    ids = [r["id"] for r in rows]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    favs = {r[0] for r in conn.execute(f"SELECT product_id FROM favorites WHERE product_id IN ({marks})", ids)}
    bought = dict(conn.execute(
        f"SELECT product_id, COUNT(*) FROM purchases WHERE product_id IN ({marks}) GROUP BY 1", ids).fetchall())
    return [product_dict(r, {"favorite": r["id"] in favs, "bought": bought.get(r["id"], 0)}) for r in rows]


@app.get("/api/products")
def products():
    q = (request.args.get("q") or "").strip()
    cat = request.args.get("cat")
    limit = min(int(request.args.get("limit", 60)), 200)
    offset = max(int(request.args.get("offset", 0)), 0)
    where, args = ["p.active = 1"], []
    if cat:
        where.append("p.category_slug = ?")
        args.append(cat)
    for token in q.split()[:6]:
        variants = db.query_variants(token)
        where.append("(" + " OR ".join("p.search LIKE ?" for _ in variants) + ")")
        args.extend(f"%{v}%" for v in variants)
    order, order_args = "p.rank IS NULL, p.rank, p.name", []
    if q.split():
        # Names that start with the query ("γάλα" → Γάλα φρέσκο before Σοκολατούχο γάλα),
        # then a word starting with it, then what we buy most, then catalog order.
        # Every form of the first word (accentless, folded, from Greeklish) counts.
        forms = db.query_variants(q.split()[0])
        starts = " OR ".join("p.search LIKE ? OR p.search LIKE ?" for _ in forms)
        words = " OR ".join("p.search LIKE ?" for _ in forms)
        order = (f"({starts}) DESC, ({words}) DESC, "
                 "(SELECT COUNT(*) FROM purchases pu WHERE pu.product_id = p.id) DESC, "
                 "p.rank IS NULL, p.rank, p.name")
        order_args = [a for f in forms for a in (f"{f}%", f"%| {f}%")] + [f"% {f}%" for f in forms]
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT p.* FROM products p WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
            (*args, *order_args, limit + 1, offset),
        ).fetchall()
        return jsonify({"items": _annotate(conn, rows[:limit]), "more": len(rows) > limit})


@app.get("/api/suggestions")
def suggestions():
    with db.connect() as conn:
        favs = conn.execute(
            """SELECT p.* FROM favorites f JOIN products p ON p.id = f.product_id
               WHERE p.active = 1 ORDER BY p.category_slug, p.name"""
        ).fetchall()
        frequent = conn.execute(
            """SELECT p.*, COUNT(*) n, MAX(pu.ts) last FROM purchases pu JOIN products p ON p.id = pu.product_id
               WHERE p.active = 1 GROUP BY p.id ORDER BY n DESC, last DESC LIMIT 24"""
        ).fetchall()
        recent = conn.execute(
            """SELECT p.*, MAX(pu.ts) last FROM purchases pu JOIN products p ON p.id = pu.product_id
               WHERE p.active = 1 GROUP BY p.id ORDER BY last DESC LIMIT 24"""
        ).fetchall()
        custom = conn.execute(
            "SELECT p.* FROM products p WHERE p.custom = 1 AND p.active = 1 ORDER BY p.name"
        ).fetchall()
        return jsonify({
            "favorites": _annotate(conn, favs),
            "frequent": _annotate(conn, frequent),
            "recent": _annotate(conn, recent),
            "custom": _annotate(conn, custom),
        })


@app.post("/api/favorites/<int:product_id>")
def toggle_favorite(product_id):
    data = body()
    with db.connect() as conn:
        if data.get("favorite"):
            conn.execute("INSERT OR IGNORE INTO favorites(product_id) VALUES (?)", (product_id,))
        else:
            conn.execute("DELETE FROM favorites WHERE product_id = ?", (product_id,))
        return changed(conn)


@app.patch("/api/products/<int:product_id>")
def update_custom_product(product_id):
    data = body()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM products WHERE id = ? AND custom = 1", (product_id,)).fetchone()
        if not row:
            abort(404)
        name = " ".join((data.get("name") or row["name"]).split())[:120]
        category = data.get("category", row["category_slug"]) or None
        conn.execute("UPDATE products SET name = ?, category_slug = ?, search = ? WHERE id = ?",
                     (name, category, db.search_text(name), product_id))
        conn.execute("UPDATE list_items SET name = ? WHERE product_id = ?", (name, product_id))
        return changed(conn)


@app.delete("/api/products/<int:product_id>")
def delete_custom_product(product_id):
    with db.connect() as conn:
        # Soft delete: purchase history keeps pointing at it.
        conn.execute("UPDATE products SET active = 0 WHERE id = ? AND custom = 1", (product_id,))
        conn.execute("DELETE FROM favorites WHERE product_id = ?", (product_id,))
        return changed(conn)


# --------------------------------------------------------------------------- recipes

def _recipe_summary(r):
    return {
        "id": r["id"],
        "title": r["title"],
        "source_url": r["source_url"],
        "image_url": r["image_url"],
        "servings": r["servings"],
        "prep_time": r["prep_time"],
        "cook_time": r["cook_time"],
        "ingredient_count": r["ingredient_count"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _recipe_detail(conn, recipe_id):
    r = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    if not r:
        return None
    open_pids = {
        row["product_id"]
        for row in conn.execute("SELECT product_id FROM list_items WHERE checked = 0 AND product_id IS NOT NULL")
    }
    open_names = {
        db.normalize(row["name"])
        for row in conn.execute("SELECT name FROM list_items WHERE checked = 0")
    }
    ing_rows = conn.execute(
        """SELECT ri.*, p.image, p.emoji, p.custom,
                  COALESCE(p.category_slug, '') AS category_slug,
                  COALESCE(c.name, 'Άλλα') AS category_name
           FROM recipe_ingredients ri
           LEFT JOIN products p ON p.id = ri.product_id
           LEFT JOIN categories c ON c.slug = p.category_slug
           WHERE ri.recipe_id = ?
           ORDER BY ri.position, ri.id""",
        (recipe_id,),
    ).fetchall()
    try:
        steps = json.loads(r["steps_json"] or "[]")
        if not isinstance(steps, list):
            steps = []
    except json.JSONDecodeError:
        steps = []
    ingredients = []
    for ir in ing_rows:
        in_list = (ir["product_id"] in open_pids) if ir["product_id"] else (db.normalize(ir["name"]) in open_names)
        ingredients.append({
            "id": ir["id"],
            "product_id": ir["product_id"],
            "name": ir["name"],
            "amount": ir["amount"],
            "qty": ir["qty"],
            "is_pantry": bool(ir["is_pantry"]),
            "image": ir["image"],
            "emoji": ir["emoji"],
            "category": ir["category_slug"],
            "category_name": ir["category_name"],
            "in_list": in_list,
        })
    return {
        "id": r["id"],
        "title": r["title"],
        "source_url": r["source_url"],
        "image_url": r["image_url"],
        "servings": r["servings"],
        "prep_time": r["prep_time"],
        "cook_time": r["cook_time"],
        "steps": steps,
        "notes": r["notes"],
        "ingredients": ingredients,
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _save_recipe_ingredients(conn, recipe_id, ingredients):
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    for pos, ing in enumerate(ingredients[:100]):
        name = " ".join(str(ing.get("name") or "").split())[:120]
        if not name:
            continue
        pid = ing.get("product_id")
        if pid is not None:
            row = conn.execute("SELECT id, name FROM products WHERE id = ? AND active = 1", (pid,)).fetchone()
            if row:
                pid = row["id"]
            else:
                pid = None
        amount = " ".join(str(ing.get("amount") or "").split())[:160]
        qty = max(0.1, float(ing.get("qty") or 1.0))
        is_pantry = 1 if ing.get("is_pantry") else 0
        conn.execute(
            """INSERT INTO recipe_ingredients(recipe_id, position, product_id, name, amount, qty, is_pantry)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (recipe_id, pos, pid, name, amount, qty, is_pantry),
        )


def _format_num(val):
    if val >= 20 or abs(val - round(val)) < 0.04:
        return str(int(round(val)))
    if val < 1:
        return f"{val:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{val:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def _parse_num_token(tok):
    vulgar = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3}
    tok = tok.strip()
    # Mixed number: "1 ½" or "1 1/2"
    m = re.match(r"^(\d+)\s+([½¼¾⅓⅔]|\d+\s*/\s*\d+)$", tok)
    if m:
        return float(m.group(1)) + _parse_num_token(m.group(2))
    if tok in vulgar:
        return vulgar[tok]
    if "/" in tok:
        a, b = tok.split("/", 1)
        return float(a) / float(b) if float(b) else 0.0
    return float(tok.replace(",", "."))


_NUM_PAT = r"(?:\d+\s+[½¼¾⅓⅔]|\d+\s+\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+(?:[.,]\d+)?|[½¼¾⅓⅔])"


def _scale_amount(amount, factor):
    """Scale leading numeric quantities (including ranges like '2-3 κ.γ.' and fractions)."""
    if not amount or abs(factor - 1.0) < 0.005:
        return amount
    text = amount.strip()
    # Range at start: "2-3 κ.γ." or "2 – 3 κ.γ."
    m_range = re.match(rf"^({_NUM_PAT})(\s*[-–—]\s*)({_NUM_PAT})(.*)$", text)
    if m_range:
        lo = _format_num(_parse_num_token(m_range.group(1)) * factor)
        hi = _format_num(_parse_num_token(m_range.group(3)) * factor)
        return f"{lo}{m_range.group(2)}{hi}{m_range.group(4)}"
    m_single = re.match(rf"^({_NUM_PAT})(.*)$", text)
    if m_single:
        val = _format_num(_parse_num_token(m_single.group(1)) * factor)
        return f"{val}{m_single.group(2)}"
    return amount


def _merge_note(existing_note, new_note):
    existing_note = (existing_note or "").strip()
    new_note = (new_note or "").strip()
    if not new_note:
        return existing_note
    if not existing_note:
        return new_note[:300]
    if new_note.lower() in existing_note.lower():
        return existing_note
    return f"{existing_note} · {new_note}"[:300]


def _add_recipe_item(conn, product_id, name, note=""):
    """Add an ingredient from a recipe to the shared shopping list, merging notes cleanly."""
    if product_id:
        existing = conn.execute(
            "SELECT id, note FROM list_items WHERE product_id = ? AND checked = 0", (product_id,)
        ).fetchone()
    else:
        existing = conn.execute(
            "SELECT id, note FROM list_items WHERE product_id IS NULL AND name = ? AND checked = 0", (name,)
        ).fetchone()
    if existing:
        merged = _merge_note(existing["note"], note)
        conn.execute("UPDATE list_items SET note = ? WHERE id = ?", (merged, existing["id"]))
        return existing["id"]
    cur = conn.execute(
        "INSERT INTO list_items(product_id, name, qty, note, added_at) VALUES (?, ?, 1, ?, ?)",
        (product_id, name, (note or "")[:300], datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    return cur.lastrowid


@app.get("/api/recipe-images/<path:filename>")
def recipe_image(filename):
    safe = os.path.basename(filename)
    if safe != filename or not safe:
        abort(404)
    return send_from_directory(db.RECIPE_IMAGE_DIR, safe)


@app.get("/api/recipes")
def list_recipes():
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT r.*, COUNT(ri.id) AS ingredient_count
               FROM recipes r
               LEFT JOIN recipe_ingredients ri ON ri.recipe_id = r.id
               GROUP BY r.id
               ORDER BY r.updated_at DESC, r.id DESC"""
        ).fetchall()
        return jsonify({
            "recipes_version": int(db.get_meta(conn, "recipes_version", "1")),
            "recipes": [_recipe_summary(r) for r in rows],
        })


@app.get("/api/recipes/<int:recipe_id>")
def get_recipe(recipe_id):
    with db.connect() as conn:
        rec = _recipe_detail(conn, recipe_id)
        if not rec:
            abort(404)
        return jsonify(rec)


@app.post("/api/recipes/import")
def import_recipe_route():
    data = body()
    url = (data.get("url") or "").strip()
    text = (data.get("text") or "").strip()
    try:
        with db.connect() as conn:
            parsed = recipes.import_recipe(conn, url=url or None, text=text or None)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            cur = conn.execute(
                """INSERT INTO recipes(title, source_url, image_url, servings, prep_time, cook_time, steps_json, notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    parsed["title"],
                    parsed["source_url"],
                    parsed["image_url"],
                    parsed["servings"],
                    parsed["prep_time"],
                    parsed["cook_time"],
                    json.dumps(parsed["steps"], ensure_ascii=False),
                    parsed["notes"],
                    now,
                    now,
                ),
            )
            recipe_id = cur.lastrowid
            _save_recipe_ingredients(conn, recipe_id, parsed["ingredients"])
            db.bump_recipes_version(conn)
            conn.commit()
            return jsonify(_recipe_detail(conn, recipe_id)), 201
    except recipes.RecipeError as err:
        return jsonify({"error": err.message}), err.status


@app.post("/api/recipes")
def create_recipe():
    data = body()
    title = " ".join(str(data.get("title") or "").split())[:140]
    if not title:
        return jsonify({"error": "Χρειάζεται τίτλος συνταγής."}), 400
    servings = max(1, min(500, int(data.get("servings") or 4)))
    prep_time = " ".join(str(data.get("prep_time") or "").split())[:40]
    cook_time = " ".join(str(data.get("cook_time") or "").split())[:40]
    notes = str(data.get("notes") or "").strip()[:500]
    steps = [" ".join(str(s).split())[:1000] for s in (data.get("steps") or []) if str(s).strip()]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db.connect() as conn:
        raw_ings = data.get("ingredients") or []
        resolved = []
        for ing in raw_ings:
            if ing.get("product_id"):
                resolved.append(ing)
            else:
                matched = recipes.match_ingredients_to_catalog(conn, [{
                    "name": ing.get("name", ""),
                    "catalog_name": "",
                    "amount": ing.get("amount", ""),
                    "is_pantry": ing.get("is_pantry", False),
                }])
                if matched:
                    resolved.append(matched[0])
        cur = conn.execute(
            """INSERT INTO recipes(title, source_url, image_url, servings, prep_time, cook_time, steps_json, notes, created_at, updated_at)
               VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?)""",
            (title, str(data.get("source_url") or "")[:500], servings, prep_time, cook_time,
             json.dumps(steps, ensure_ascii=False), notes, now, now),
        )
        recipe_id = cur.lastrowid
        _save_recipe_ingredients(conn, recipe_id, resolved)
        db.bump_recipes_version(conn)
        conn.commit()
        return jsonify(_recipe_detail(conn, recipe_id)), 201


@app.patch("/api/recipes/<int:recipe_id>")
def update_recipe(recipe_id):
    data = body()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not row:
            abort(404)
        title = " ".join(str(data.get("title", row["title"]) or "").split())[:140] or row["title"]
        servings = max(1, min(500, int(data.get("servings", row["servings"]) or row["servings"])))
        prep_time = " ".join(str(data.get("prep_time", row["prep_time"]) or "").split())[:40]
        cook_time = " ".join(str(data.get("cook_time", row["cook_time"]) or "").split())[:40]
        notes = str(data.get("notes", row["notes"]) or "").strip()[:500]
        if "steps" in data:
            steps = [" ".join(str(s).split())[:1000] for s in (data.get("steps") or []) if str(s).strip()]
            steps_json = json.dumps(steps, ensure_ascii=False)
        else:
            steps_json = row["steps_json"]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            """UPDATE recipes
               SET title = ?, servings = ?, prep_time = ?, cook_time = ?, steps_json = ?, notes = ?, updated_at = ?
               WHERE id = ?""",
            (title, servings, prep_time, cook_time, steps_json, notes, now, recipe_id),
        )
        if "ingredients" in data and isinstance(data["ingredients"], list):
            resolved = []
            for ing in data["ingredients"]:
                name = " ".join(str(ing.get("name") or "").split())[:120]
                if not name:
                    continue
                if "product_id" in ing and ing["product_id"]:
                    resolved.append(ing)
                elif ing.get("product_id") is None and not ing.get("auto_match", True):
                    resolved.append(ing)
                else:
                    matched = recipes.match_ingredients_to_catalog(conn, [{
                        "name": name,
                        "catalog_name": "",
                        "amount": ing.get("amount", ""),
                        "is_pantry": ing.get("is_pantry", False),
                    }])
                    if matched:
                        resolved.append(matched[0])
            _save_recipe_ingredients(conn, recipe_id, resolved)
        db.bump_recipes_version(conn)
        conn.commit()
        return jsonify(_recipe_detail(conn, recipe_id))


@app.delete("/api/recipes/<int:recipe_id>")
def delete_recipe(recipe_id):
    with db.connect() as conn:
        row = conn.execute("SELECT image_url FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not row:
            abort(404)
        img = row["image_url"] or ""
        conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
        db.bump_recipes_version(conn)
        conn.commit()
        # Clean up cached local image if no other recipe references it
        if img.startswith("/api/recipe-images/"):
            still_used = conn.execute("SELECT 1 FROM recipes WHERE image_url = ? LIMIT 1", (img,)).fetchone()
            if not still_used:
                fname = os.path.basename(img)
                try:
                    os.remove(os.path.join(db.RECIPE_IMAGE_DIR, fname))
                except OSError:
                    pass
        return jsonify({"deleted": recipe_id})


@app.post("/api/recipes/<int:recipe_id>/reanalyze")
def reanalyze_recipe(recipe_id):
    body()
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not row:
                abort(404)
            source_url = (row["source_url"] or "").strip()
            if not source_url:
                return jsonify({"error": "Η συνταγή δεν έχει link πηγής για επανανάλυση."}), 400
            parsed = recipes.import_recipe(conn, url=source_url)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            image_url = parsed["image_url"] or row["image_url"]
            conn.execute(
                """UPDATE recipes
                   SET title = ?, image_url = ?, servings = ?, prep_time = ?, cook_time = ?,
                       steps_json = ?, notes = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    parsed["title"],
                    image_url,
                    parsed["servings"],
                    parsed["prep_time"],
                    parsed["cook_time"],
                    json.dumps(parsed["steps"], ensure_ascii=False),
                    parsed["notes"],
                    now,
                    recipe_id,
                ),
            )
            _save_recipe_ingredients(conn, recipe_id, parsed["ingredients"])
            db.bump_recipes_version(conn)
            conn.commit()
            return jsonify(_recipe_detail(conn, recipe_id))
    except recipes.RecipeError as err:
        return jsonify({"error": err.message}), err.status


@app.post("/api/recipes/<int:recipe_id>/add-to-list")
def add_recipe_to_list(recipe_id):
    data = body()
    with db.connect() as conn:
        rec = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not rec:
            abort(404)
        ing_ids = data.get("ingredient_ids")
        if ing_ids is not None:
            if not isinstance(ing_ids, list) or not ing_ids:
                return jsonify({"error": "Επίλεξε τουλάχιστον ένα υλικό."}), 400
            marks = ",".join("?" * len(ing_ids))
            rows = conn.execute(
                f"SELECT * FROM recipe_ingredients WHERE recipe_id = ? AND id IN ({marks}) ORDER BY position, id",
                (recipe_id, *ing_ids),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM recipe_ingredients WHERE recipe_id = ? AND is_pantry = 0 ORDER BY position, id",
                (recipe_id,),
            ).fetchall()

        target_servings = data.get("servings")
        factor = 1.0
        if target_servings and rec["servings"]:
            try:
                factor = max(0.25, min(10.0, float(target_servings) / float(rec["servings"])))
            except (TypeError, ValueError):
                factor = 1.0

        added = 0
        for r in rows:
            amount = _scale_amount(r["amount"], factor)
            pid = r["product_id"]
            if pid:
                prow = conn.execute("SELECT id, name FROM products WHERE id = ?", (pid,)).fetchone()
                if prow:
                    # Preserve variant specificity in note when recipe name is more specific
                    # than the generic catalog item (e.g. "Λικέρ πικραμύγδαλο" -> "Λικέρ").
                    detail = ""
                    r_norm = db.normalize(r["name"])
                    p_norm = db.normalize(prow["name"])
                    if r_norm != p_norm and r_norm.startswith(p_norm + " "):
                        detail = r["name"][len(prow["name"]):].strip()
                    elif r_norm != p_norm and p_norm not in r_norm:
                        detail = r["name"]
                    parts = [p for p in (detail, amount) if p]
                    note_body = " · ".join(parts)
                    note = f"{note_body} ({rec['title']})" if note_body else rec["title"]
                    _add_recipe_item(conn, prow["id"], prow["name"], note)
                    added += 1
                    continue
            note = f"{amount} ({rec['title']})" if amount else rec["title"]
            custom_pid = _custom_product(conn, r["name"])
            crow = conn.execute("SELECT name FROM products WHERE id = ?", (custom_pid,)).fetchone()
            _add_recipe_item(conn, custom_pid, crow["name"], note)
            added += 1

        db.bump_version(conn)
        conn.commit()
        state_data = list_state(conn)
        state_data["added_count"] = added
        return jsonify(state_data)


# --------------------------------------------------------------------------- VibeNutrition integration

VIBENUTRITION_URL = os.environ.get("VIBENUTRITION_URL", "http://vibe-nutrition:5002").rstrip("/")


def _parse_nutrition_item(raw: str):
    """Split 'Στήθος κοτόπουλο (900 g — ...)' into (display_name, amount)."""
    text = " ".join(str(raw or "").split())
    if not text:
        return "", ""
    m = re.match(r"^([^(]+?)\s*\(([^)]+)\)(.*)$", text)
    if m:
        name = m.group(1).strip(" -·:,")
        inside = m.group(2).strip()
        # Keep concise amount before an em-dash explanation if present
        amount = inside.split("—", 1)[0].split(" - ", 1)[0].strip()
        tail = m.group(3).strip(" -·:,")
        if tail and len(name) < 40:
            name = f"{name} {tail}".strip()
        return name[:120], amount[:100]
    return text[:120], ""


def _fetch_vibenutrition_plans():
    token = os.environ.get("SCALE_BRIDGE_TOKEN", "").strip()
    if not token:
        return None, "Δεν έχει ρυθμιστεί το token σύνδεσης με το VibeNutrition."
    url = f"{VIBENUTRITION_URL}/api/integration/shopping-lists"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as err:
        return None, f"Σφάλμα σύνδεσης VibeNutrition (HTTP {err.code})."
    except Exception:
        return None, "Δεν ήταν δυνατή η σύνδεση με το VibeNutrition."


@app.get("/api/nutrition")
def get_nutrition_lists():
    data, err = _fetch_vibenutrition_plans()
    if err:
        return jsonify({"connected": False, "error": err, "plans": []})

    with db.connect() as conn:
        open_rows = conn.execute("SELECT product_id, name FROM list_items WHERE checked = 0").fetchall()
        open_pids = {r["product_id"] for r in open_rows if r["product_id"] is not None}
        open_names = {db.normalize(r["name"]) for r in open_rows}

        enriched_plans = []
        for plan in data.get("plans") or []:
            enriched_cats = []
            for cat in plan.get("shopping_list") or []:
                raw_items = cat.get("items") or []
                parsed_for_match = []
                meta_raw = []
                for raw in raw_items:
                    name, amount = _parse_nutrition_item(raw)
                    if not name:
                        continue
                    parsed_for_match.append({"name": name, "amount": amount, "is_pantry": False})
                    meta_raw.append((str(raw).strip(), name, amount))

                matched = recipes.match_ingredients_to_catalog(conn, parsed_for_match) if parsed_for_match else []
                cat_items = []
                for (raw_text, orig_name, orig_amount), m_item in zip(meta_raw, matched):
                    pid = m_item.get("product_id")
                    img = None
                    emoji = None
                    cat_slug = None
                    if pid:
                        prow = conn.execute(
                            "SELECT id, name, image, emoji, category_slug FROM products WHERE id = ?", (pid,)
                        ).fetchone()
                        if prow:
                            img = prow["image"]
                            emoji = prow["emoji"]
                            cat_slug = prow["category_slug"]
                    in_list = (pid in open_pids) if pid else (db.normalize(orig_name) in open_names)
                    cat_items.append({
                        "raw": raw_text,
                        "name": orig_name,
                        "amount": orig_amount,
                        "product_id": pid,
                        "image": img,
                        "emoji": emoji,
                        "category": cat_slug,
                        "in_list": in_list,
                    })
                if cat_items:
                    enriched_cats.append({"category": cat.get("category") or "Άλλα", "items": cat_items})

            enriched_plans.append({
                "user_id": plan.get("user_id"),
                "username": plan.get("username"),
                "display_name": plan.get("display_name") or plan.get("username"),
                "plan_id": plan.get("plan_id"),
                "title": plan.get("title") or "Πλάνο Διατροφής",
                "target_kcal": plan.get("target_kcal"),
                "meals_per_day": plan.get("meals_per_day"),
                "categories": enriched_cats,
            })

    return jsonify({"connected": True, "error": None, "plans": enriched_plans})


@app.post("/api/nutrition/add-to-list")
def nutrition_add_to_list():
    data = body()
    items = data.get("items")
    person = " ".join(str(data.get("person") or "").split())[:40]
    if not isinstance(items, list) or not items:
        return jsonify({"error": "Επίλεξε τουλάχιστον ένα υλικό."}), 400

    with db.connect() as conn:
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            name = " ".join(str(item.get("name") or "").split())[:120]
            if not name:
                continue
            amount = " ".join(str(item.get("amount") or "").split())[:100]
            pid = item.get("product_id")
            tag = f"Διατροφή · {person}" if person else "Διατροφή"

            if pid:
                prow = conn.execute("SELECT id, name FROM products WHERE id = ?", (pid,)).fetchone()
                if prow:
                    detail = ""
                    r_norm = db.normalize(name)
                    p_norm = db.normalize(prow["name"])
                    if r_norm != p_norm and r_norm.startswith(p_norm + " "):
                        detail = name[len(prow["name"]):].strip()
                    elif r_norm != p_norm and p_norm not in r_norm:
                        detail = name
                    parts = [p for p in (detail, amount) if p]
                    note_body = " · ".join(parts)
                    note = f"{note_body} ({tag})" if note_body else tag
                    _add_recipe_item(conn, prow["id"], prow["name"], note)
                    added += 1
                    continue

            note = f"{amount} ({tag})" if amount else tag
            custom_pid = _custom_product(conn, name)
            crow = conn.execute("SELECT name FROM products WHERE id = ?", (custom_pid,)).fetchone()
            _add_recipe_item(conn, custom_pid, crow["name"], note)
            added += 1

        db.bump_version(conn)
        conn.commit()
        state_data = list_state(conn)
        state_data["added_count"] = added
        return jsonify(state_data)


db.init_db()
db.load_catalog()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5050)), debug=False)
