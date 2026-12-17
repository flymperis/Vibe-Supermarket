"""Recipe import (URL + pasted text), Ollama AI extraction, and catalog matching."""
import hashlib
import html as html_lib
import ipaddress
import json
import os
import re
import socket
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import db

OLLAMA_URL = lambda: os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
OLLAMA_MODEL = lambda: os.environ.get("OLLAMA_MODEL", "qwen3:8b")
OLLAMA_TIMEOUT = lambda: int(os.environ.get("OLLAMA_TIMEOUT", "180"))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Categories in static/catalog/catalog.json that represent food/cooking ingredients.
NON_FOOD_CATEGORIES = {
    "vrefikes-paidikes-trofes",
    "trofes-eidi-gia-katoikidia",
    "eidi-mias-chrisis-eidi-parti",
    "chartika-panes-servietes",
    "kallyntika-eidi-prosopikis-ygieinis",
    "aporrypantika-eidi-katharismoy",
    "eidi-oikiakis-chrisis",
    "chartopoleio",
}

# Strict everyday kitchen staples unchecked by default in the shopping checklist.
# Baking staples like butter, flour, sugar, honey, walnuts, spices stay CHECKED by default
# so you never forget to buy 1 kg flour or 500 g butter for a recipe.
PANTRY_STAPLES = {
    "νερο", "αλατι", "πιπερι", "αλατοπιπερο", "ελαιολαδο",
    "ξυδι", "ξιδι", "ριγανη", "θυμαρι", "δαφνη", "φυλλα δαφνησ",
}

# Words indicating a distinct shelf product that must NOT be collapsed into a generic single-word item
# (e.g. "άχνη ζάχαρη" != "ζάχαρη", "μαγειρική σόδα" != "σόδα", "ξύσμα πορτοκαλιού" != "πορτοκάλια").
DISTINCT_QUALIFIERS = {
    "αχνη", "καστανη", "φαρινα", "ολικησ", "μαγειρικη", "μαγειρικησ",
    "ξυσμα", "χυμοσ", "χυμο", "σιροπι", "κρεμα", "σαλτσα", "ζωμοσ",
    "παστα", "σκονη", "φιλε", "μοσχοκαρυδο", "πιπερια",
}

# Explicit normalized aliases -> exact normalized catalog product name.
INGREDIENT_SYNONYMS = {
    "κρυσταλλικη ζαχαρη": "ζαχαρη",
    "ζαχαρη κρυσταλλικη": "ζαχαρη",
    "λευκη ζαχαρη": "ζαχαρη",
    "ζαχαρη αχνη": "αχνη ζαχαρη",
    "αλευρι γοχ": "αλευρι για ολεσ τισ χρησεισ",
    "αλευρι γ ο χ": "αλευρι για ολεσ τισ χρησεισ",
    "αλευρι για ολεσ τισ χρησεισ": "αλευρι για ολεσ τισ χρησεισ",
    "αλευρι απλο": "αλευρι για ολεσ τισ χρησεισ",
    "αλευρι μαλακο": "αλευρι για ολεσ τισ χρησεισ",
    "αλευρι που φουσκωνει μονο του": "αλευρι φαρινα",
    "φαρινα": "αλευρι φαρινα",
    "αλευρι ολικησ": "αλευρι ολικησ αλεσησ",
    "βανιλινη": "βανιλια",
    "βανιλιεσ": "βανιλια",
    "εκχυλισμα βανιλιασ": "βανιλια",
    "χυμοσ πορτοκαλιου": "χυμοσ πορτοκαλι φρεσκοσ",
    "χυμο πορτοκαλιου": "χυμοσ πορτοκαλι φρεσκοσ",
    "φρεσκοσ χυμοσ πορτοκαλιου": "χυμοσ πορτοκαλι φρεσκοσ",
    "σοδα μαγειρικησ": "μαγειρικη σοδα",
    "σοδα φαγητου": "μαγειρικη σοδα",
    "διττανθρακικη σοδα": "μαγειρικη σοδα",
    "γαριφαλο τριμμενο": "γαριφαλο",
    "τριμμενο γαριφαλο": "γαριφαλο",
    "ολοκληρα γαριφαλα": "γαριφαλο",
    "ολοκληρο γαριφαλο": "γαριφαλο",
    "γαριφαλα": "γαριφαλο",
    "γαρυφαλλο": "γαριφαλο",
    "γαρυφαλλα": "γαριφαλο",
    "τριμμενο μοσχοκαρυδο": "μοσχοκαρυδο",
    "μοσχοκαρυδο τριμμενο": "μοσχοκαρυδο",
    "στικ κανελασ": "κανελα",
    "ξυλα κανελασ": "κανελα",
    "ξυλακια κανελασ": "κανελα",
    "κανελα σκονη": "κανελα",
    "κανελα τριμμενη": "κανελα",
    "καρυδοψιχα": "καρυδια",
    "καρυδια ψιλοκομμενα": "καρυδια",
    "κρεμμυδι ξερο": "κρεμμυδια ξερα",
    "ξερο κρεμμυδι": "κρεμμυδια ξερα",
    "αμυγδαλα φιλε": "αμυγδαλο φιλε",
    "ξυδι": "ξιδι",
}

TAP_WATER_NAMES = {"νερο", "νερο βρυσησ", "νερο ζεστο", "νερο κρυο", "νερο χλιαρο", "βραστο νερο"}

MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}


class RecipeError(Exception):
    """User-facing Greek error during recipe fetching or AI extraction."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------------- URL safety

def _validate_url(url):
    url = (url or "").strip()
    if not url:
        raise RecipeError("Δώσε ένα έγκυρο link συνταγής.")
    # Handle iOS Share text that includes a title before the URL
    m = re.search(r"https?://\S+", url, re.I)
    if m:
        url = m.group(0).rstrip(".,;)>\"'")
    elif not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RecipeError("Μη έγκυρο URL συνταγής.")
    if os.environ.get("ALLOW_PRIVATE_URLS") == "1":
        return url
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        raise RecipeError("Μη επιτρεπτή διεύθυνση URL.")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise RecipeError(f"Δεν βρέθηκε το site ({host}).") from exc
    for _, _, _, _, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise RecipeError("Μη επιτρεπτή διεύθυνση URL.")
    return url


def _safe_get(url, max_bytes, timeout=20, accept=None):
    """Fetch a URL while validating every redirect target against SSRF."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "el-GR,el;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    if accept:
        headers["Accept"] = accept
    current = _validate_url(url)
    for _ in range(6):
        try:
            resp = requests.get(current, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        except requests.RequestException as exc:
            raise RecipeError("Δεν ήταν δυνατή η φόρτωση της σελίδας.") from exc
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("Location")
            resp.close()
            if not loc:
                raise RecipeError("Μη έγκυρη ανακατεύθυνση σελίδας.")
            current = _validate_url(urljoin(current, loc))
            continue
        if resp.status_code >= 400:
            code = resp.status_code
            resp.close()
            raise RecipeError(f"Το site απάντησε με σφάλμα (HTTP {code}). Δοκίμασε να κάνεις επικόλληση του κειμένου της συνταγής.")
        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                resp.close()
                raise RecipeError("Η σελίδα ή η εικόνα είναι πολύ μεγάλη.")
            chunks.append(chunk)
        content_type = resp.headers.get("Content-Type", "")
        raw_bytes = b"".join(chunks)
        resp.close()
        return raw_bytes, content_type, current
    raise RecipeError("Πάρα πολλές ανακατευθύνσεις στη σελίδα.")


def _decode_html(raw_bytes, content_type):
    """Decode HTML bytes reliably (requests defaults text/html without charset to ISO-8859-1)."""
    m = re.search(r"charset=([^\s;\"']+)", content_type or "", re.I)
    if m:
        return raw_bytes.decode(m.group(1).strip(), errors="replace")
    head = raw_bytes[:4096]
    m2 = re.search(rb"<meta[^>]+charset=[\"']?\s*([A-Za-z0-9._-]+)", head, re.I)
    if m2:
        return raw_bytes.decode(m2.group(1).decode("ascii", errors="ignore"), errors="replace")
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return raw_bytes.decode("windows-1253", errors="replace")


# --------------------------------------------------------------------------- HTML / JSON-LD parsing

def _clean_text(s):
    if not s:
        return ""
    s = html_lib.unescape(str(s))
    return re.sub(r"\s+", " ", s).strip()


def _format_iso_duration(value):
    """Convert ISO-8601 duration like 'PT1H20M' or 'PT35M' into readable Greek."""
    if not value:
        return ""
    s = str(value).strip()
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", s, re.I)
    if not m:
        return _clean_text(s)[:40]
    days, hours, mins, _secs = (int(x) if x else 0 for x in m.groups())
    hours += days * 24
    parts = []
    if hours:
        parts.append(f"{hours} {'ώρα' if hours == 1 else 'ώρες'}")
    if mins:
        parts.append(f"{mins} {'λεπτό' if mins == 1 else 'λεπτά'}")
    return " ".join(parts)


def _parse_servings(value):
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, (int, float)) and value >= 1:
        return max(1, min(500, int(round(value))))
    m = re.search(r"(\d+)", str(value or ""))
    if m:
        return max(1, min(500, int(m.group(1))))
    return 4


def _extract_image_from_ld(val):
    if not val:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        for item in val:
            img = _extract_image_from_ld(item)
            if img:
                return img
    if isinstance(val, dict):
        return str(val.get("url") or val.get("@id") or "").strip()
    return ""


def _extract_instructions(val):
    steps = []
    if not val:
        return steps
    if isinstance(val, str):
        for line in re.split(r"\r?\n+", val):
            line = _clean_text(line)
            if line:
                steps.append(line)
        return steps
    if isinstance(val, dict):
        t = val.get("@type", "")
        if isinstance(t, list):
            t = " ".join(str(x) for x in t)
        if "HowToSection" in str(t) and val.get("itemListElement"):
            section = _clean_text(val.get("name", ""))
            sub = _extract_instructions(val["itemListElement"])
            if section and sub:
                steps.append(f"{section}: {sub[0]}")
                steps.extend(sub[1:])
            else:
                steps.extend(sub)
            return steps
        txt = _clean_text(val.get("text") or val.get("name") or "")
        if txt:
            steps.append(txt)
        return steps
    if isinstance(val, list):
        for item in val:
            steps.extend(_extract_instructions(item))
    return steps


def _find_recipe_ld(obj):
    if isinstance(obj, list):
        for item in obj:
            found = _find_recipe_ld(item)
            if found:
                return found
    elif isinstance(obj, dict):
        t = obj.get("@type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        if any(str(x).lower().endswith("recipe") for x in types):
            return obj
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in obj:
                found = _find_recipe_ld(obj[key])
                if found:
                    return found
    return None


def _enrich_ingredients_with_html_notes(soup, ingredients):
    """Merge inline HTML ingredient notes (e.g. Akis '<span class=\"ing-note\">, ή κονιάκ ή ρούμι</span>')
    that recipe sites often omit from JSON-LD recipeIngredient strings."""
    note_spans = soup.select(".ing-note, .ingredient-note")
    if not note_spans:
        return ingredients
    notes_by_base = {}
    for sp in note_spans:
        note_txt = _clean_text(sp.get_text(" ", strip=True))
        if not note_txt:
            continue
        parent = sp.find_parent("label") or sp.find_parent("li")
        if not parent:
            continue
        full = _clean_text(parent.get_text(" ", strip=True))
        base = _clean_text(full.replace(note_txt, ""))
        key = db.normalize(base)
        if key and key not in notes_by_base:
            notes_by_base[key] = note_txt
    if not notes_by_base:
        return ingredients
    enriched = []
    for line in ingredients:
        key = db.normalize(line)
        note_txt = notes_by_base.get(key)
        if not note_txt:
            # Fallback: match by significant words if spacing/punctuation differs slightly
            line_words = {w for w in re.findall(r"[^\W_]+", key) if len(w) >= 3}
            for bkey, bnote in notes_by_base.items():
                bwords = {w for w in re.findall(r"[^\W_]+", bkey) if len(w) >= 3}
                if bwords and bwords == line_words:
                    note_txt = bnote
                    break
        if note_txt and db.normalize(note_txt) not in key:
            sep = "" if note_txt.startswith((",", "(", ";")) else " "
            enriched.append(f"{line}{sep}{note_txt}")
        else:
            enriched.append(line)
    return enriched


def _expand_abbreviations(line):
    """Expand common Greek culinary abbreviations before AI parsing."""
    s = re.sub(r"(?i)\bγ\.?\s*[οό]\.?\s*χ\.?(?=\s|$|[,;.)])", "για όλες τις χρήσεις", line)
    return _clean_text(s)


def extract_page_data(html_text, page_url):
    """Extract structured JSON-LD recipe data if present, plus fallback readable text and cover image."""
    soup = BeautifulSoup(html_text, "html.parser")

    og_title = ""
    og_image = ""
    t_meta = soup.find("meta", attrs={"property": "og:title"}) or soup.find("meta", attrs={"name": "twitter:title"})
    if t_meta and t_meta.get("content"):
        og_title = _clean_text(t_meta["content"])
    elif soup.title and soup.title.string:
        og_title = _clean_text(soup.title.string)

    i_meta = soup.find("meta", attrs={"property": "og:image"}) or soup.find("meta", attrs={"name": "twitter:image"})
    if i_meta and i_meta.get("content"):
        og_image = urljoin(page_url, i_meta["content"].strip())

    # 1. Try JSON-LD Recipe
    recipe_ld = None
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text() or ""
        raw = raw.strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        recipe_ld = _find_recipe_ld(parsed)
        if recipe_ld:
            break

    if recipe_ld:
        ld_img = _extract_image_from_ld(recipe_ld.get("image"))
        image_url = urljoin(page_url, ld_img) if ld_img else og_image
        ingredients = [_clean_text(x) for x in (recipe_ld.get("recipeIngredient") or []) if _clean_text(x)]
        ingredients = _enrich_ingredients_with_html_notes(soup, ingredients)
        ingredients = [_expand_abbreviations(x) for x in ingredients]
        instructions = _extract_instructions(recipe_ld.get("recipeInstructions"))
        if ingredients or instructions:
            return {
                "kind": "jsonld",
                "title": _clean_text(recipe_ld.get("name")) or og_title,
                "image_url": image_url,
                "servings": _parse_servings(recipe_ld.get("recipeYield")),
                "prep_time": _format_iso_duration(recipe_ld.get("prepTime")),
                "cook_time": _format_iso_duration(recipe_ld.get("cookTime") or recipe_ld.get("totalTime")),
                "ingredients": ingredients,
                "instructions": instructions,
            }

    # 2. Fallback: readable page text
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "iframe", "form"]):
        tag.decompose()
    container = soup.find("article") or soup.find("main") or soup.body or soup
    text = container.get_text("\n", strip=True)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    cleaned = "\n".join(lines)[:6000]
    if len(cleaned) < 40:
        raise RecipeError("Δεν βρέθηκε περιεχόμενο συνταγής στη σελίδα. Δοκίμασε επικόλληση κειμένου.")
    return {
        "kind": "text",
        "title": og_title,
        "image_url": og_image,
        "text": cleaned,
    }


def fetch_recipe_page(url):
    raw, content_type, final_url = _safe_get(
        url,
        max_bytes=MAX_HTML_BYTES,
        timeout=20,
        accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    )
    if "html" not in content_type.lower() and "xml" not in content_type.lower() and not raw.lstrip().startswith(b"<"):
        raise RecipeError("Το link δεν οδηγεί σε σελίδα συνταγής (HTML).")
    html_text = _decode_html(raw, content_type)
    data = extract_page_data(html_text, final_url)
    data["source_url"] = final_url
    return data


def cache_recipe_image(image_url):
    """Download and cache a recipe cover image under DATA_DIR/recipe_images/."""
    if not image_url:
        return ""
    try:
        raw, content_type, _ = _safe_get(
            image_url, max_bytes=MAX_IMAGE_BYTES, timeout=12, accept="image/*,*/*;q=0.8"
        )
    except RecipeError:
        return ""
    mime = content_type.split(";", 1)[0].strip().lower()
    ext = ALLOWED_IMAGE_TYPES.get(mime)
    if not ext:
        # Guess from magic bytes if server sent octet-stream
        if raw.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = ".webp"
        else:
            return ""
    os.makedirs(db.RECIPE_IMAGE_DIR, exist_ok=True)
    digest = hashlib.sha1(raw).hexdigest()[:16]
    filename = f"{digest}{ext}"
    path = os.path.join(db.RECIPE_IMAGE_DIR, filename)
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(raw)
    return f"/api/recipe-images/{filename}"


# --------------------------------------------------------------------------- Ollama AI parsing

def _candidate_catalog_names(conn, source_data, limit=50):
    """Pick up to `limit` food catalog names whose stems appear in the recipe text,
    keeping the Ollama prompt compact (~300 tokens) so it stays 100% in GPU VRAM."""
    rows = conn.execute(
        "SELECT name, category_slug FROM products WHERE custom = 0 AND active = 1 ORDER BY rank, name"
    ).fetchall()
    food = [r["name"] for r in rows if r["category_slug"] not in NON_FOOD_CATEGORIES]
    if source_data["kind"] == "jsonld":
        blob = " ".join([source_data.get("title", ""), *source_data.get("ingredients", [])])
    else:
        blob = source_data.get("title", "") + " " + source_data.get("text", "")
    src_stems = set(_stemmed_tokens(blob))
    if not src_stems:
        return []
    scored = []
    for name in food:
        p_stems = set(_stemmed_tokens(name))
        overlap = len(src_stems & p_stems)
        if overlap:
            scored.append((overlap, -len(p_stems), name))
    scored.sort(reverse=True)
    return [name for _, _, name in scored[:limit]]


def _extract_json_object(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object in model response")
    return json.loads(text[start : end + 1])


def _call_ollama(system_prompt, user_prompt):
    url = f"{OLLAMA_URL()}/api/chat"
    model = OLLAMA_MODEL()
    timeout = OLLAMA_TIMEOUT()
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "think": False,
        "options": {"temperature": 0.1, "num_ctx": 4096},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        if resp.status_code == 400 and "think" in payload:
            payload.pop("think", None)
            resp = requests.post(url, json=payload, timeout=timeout)
    except requests.Timeout as exc:
        raise RecipeError("Το AI (Ollama) άργησε να απαντήσει — δοκίμασε ξανά σε λίγο.", status=504) from exc
    except requests.RequestException as exc:
        raise RecipeError("Δεν ήταν δυνατή η σύνδεση με το AI (Ollama) στον server.", status=502) from exc

    if resp.status_code >= 400:
        raise RecipeError(f"Σφάλμα από το Ollama (HTTP {resp.status_code}).", status=502)

    try:
        body = resp.json()
        content = body.get("message", {}).get("content") or body.get("response") or ""
        return _extract_json_object(content)
    except Exception as exc:
        raise RecipeError("Το AI δεν επέστρεψε έγκυρη δομή συνταγής — δοκίμασε ξανά.", status=502) from exc


def _has_greek(text):
    return bool(re.search(r"[\u0370-\u03FF\u1F00-\u1FFF]", text or ""))


def parse_recipe_with_ai(source_data, _catalog_names=None):
    # Fast path for Greek JSON-LD recipes: keep exact title/servings/times/steps from the site,
    # and use Ollama strictly to cleanly split each ingredient into exact product name + amount/notes.
    # Catalog matching and pantry classification are handled deterministically in Python.
    if (
        source_data["kind"] == "jsonld"
        and source_data.get("ingredients")
        and _has_greek(source_data.get("title", "") + " " + " ".join(source_data["ingredients"][:3]))
    ):
        system_prompt = (
            "Είσαι βοηθός κουζίνας. Χωρίζεις κάθε γραμμή υλικού μιας ελληνικής συνταγής σε όνομα υλικού και ποσότητα/σημείωση. "
            "Απάντησε ΜΟΝΟ με έγκυρο JSON object:\n"
            '{"ingredients": [{"name": "Ακριβές όνομα υλικού στα Ελληνικά (με τον τύπο του, χωρίς ποσότητα/μάρκα)", '
            '"amount": "Ποσότητα, μονάδα, προετοιμασία και τυχόν εναλλακτικές (π.χ. 1 κ.γ., ή κονιάκ ή ρούμι)"}]}\n'
            "Κανόνες:\n"
            "1. Κράτα ΟΛΑ τα υλικά με την ίδια σειρά — μην παραλείπεις και μην αλλάζεις υλικό.\n"
            "2. ΜΗΝ αφαιρείς ποτέ τον τύπο του υλικού: 'άχνη ζάχαρη' -> 'Άχνη ζάχαρη', 'αλεύρι για όλες τις χρήσεις' -> 'Αλεύρι για όλες τις χρήσεις', "
            "'λικέρ πικραμύγδαλο' -> 'Λικέρ πικραμύγδαλο', 'μαγειρική σόδα' -> 'Μαγειρική σόδα', 'τριμμένο μοσχοκάρυδο' -> 'Μοσχοκάρυδο', "
            "'αμύγδαλο φιλέ' -> 'Αμύγδαλο φιλέ', 'ξύσμα πορτοκαλιού' -> 'Ξύσμα πορτοκαλιού'.\n"
            "3. Κράτα τυχόν εναλλακτικές ή προετοιμασία στο `amount` (π.χ. '1 κ.γ., ή κονιάκ ή ρούμι', '1 πρέζα'). "
            "ΜΗΝ επινοείς μονάδες μέτρησης που δεν υπάρχουν στη γραμμή (π.χ. '1 πρέζα αλάτι' -> name: 'Αλάτι', amount: '1 πρέζα'· '1 βανιλίνη' -> name: 'Βανιλίνη', amount: '1')."
        )
        user_prompt = "Υλικά συνταγής:\n" + "\n".join(f"- {x}" for x in source_data["ingredients"])
        parsed = _call_ollama(system_prompt, user_prompt)
        if not isinstance(parsed, dict):
            parsed = {}
        parsed.setdefault("title", source_data.get("title", ""))
        parsed.setdefault("servings", source_data.get("servings", 4))
        parsed.setdefault("prep_time", source_data.get("prep_time", ""))
        parsed.setdefault("cook_time", source_data.get("cook_time", ""))
        parsed["steps"] = source_data.get("instructions") or []
        parsed.setdefault("notes", "")
        return _sanitize_ai_recipe(parsed, source_data)

    system_prompt = (
        "Είσαι βοηθός κουζίνας και λίστας supermarket. "
        "Εξάγεις συνταγές σε καθαρά Ελληνικά ως ΜΟΝΟ ένα έγκυρο JSON object:\n"
        "{\n"
        '  "title": "Τίτλος συνταγής στα Ελληνικά",\n'
        '  "servings": 4,\n'
        '  "prep_time": "π.χ. 20 λεπτά ή κενό",\n'
        '  "cook_time": "π.χ. 45 λεπτά ή κενό",\n'
        '  "ingredients": [\n'
        '    {"name": "Ακριβές όνομα υλικού στα Ελληνικά με τον τύπο του χωρίς ποσότητα (π.χ. Άχνη ζάχαρη, Αλεύρι για όλες τις χρήσεις, Μοσχοκάρυδο, Λικέρ πικραμύγδαλο)", '
        '"amount": "Ποσότητα, προετοιμασία και τυχόν εναλλακτικές (π.χ. 200 γρ., 1 κ.γ., ή κονιάκ)"}\n'
        "  ],\n"
        '  "steps": ["Βήμα εκτέλεσης χωρίς αρίθμηση"],\n'
        '  "notes": "Προαιρετική συμβουλή ή κενό"\n'
        "}\n"
        "Κανόνες: Όλα στα Ελληνικά (μετάφρασε αν είναι ξενόγλωσση). "
        "ΜΗΝ αφαιρείς τον τύπο υλικού (άχνη, φαρίνα, φιλέ, πικραμύγδαλο, μαγειρική σόδα, μοσχοκάρυδο). "
        "Μην επινοείς υλικά ή βήματα. Χωρίς αρίθμηση στα steps."
    )

    if source_data["kind"] == "jsonld":
        user_prompt = (
            f"Τίτλος σελίδας: {source_data.get('title', '')}\n"
            f"Μερίδες: {source_data.get('servings', 4)}\n"
            f"Χρόνος προετοιμασίας: {source_data.get('prep_time', '')}\n"
            f"Χρόνος μαγειρέματος: {source_data.get('cook_time', '')}\n\n"
            "Υλικά:\n" + "\n".join(f"- {x}" for x in source_data.get("ingredients", [])) + "\n\n"
            "Εκτέλεση:\n" + "\n".join(f"- {x}" for x in source_data.get("instructions", []))
        )
    else:
        header = f"Τίτλος σελίδας: {source_data.get('title', '')}\n\n" if source_data.get("title") else ""
        text_body = _expand_abbreviations(source_data.get("text", "")[:6000])
        user_prompt = header + "Κείμενο συνταγής:\n" + text_body

    parsed = _call_ollama(system_prompt, user_prompt)
    return _sanitize_ai_recipe(parsed, source_data)


def _strip_step_prefix(step):
    s = _clean_text(step)
    return re.sub(r"^(?:βήμα\s*\d+\s*[:.)\-]\s*|\d+\s*[.)\-]\s*|[-•*]\s*)", "", s, flags=re.I).strip()


def _sanitize_ai_recipe(parsed, source_data):
    if not isinstance(parsed, dict):
        raise RecipeError("Το AI δεν επέστρεψε έγκυρη συνταγή.", status=502)

    title = _clean_text(parsed.get("title") or source_data.get("title") or "Νέα συνταγή")[:140]
    servings = _parse_servings(parsed.get("servings") or source_data.get("servings") or 4)
    prep_time = _clean_text(parsed.get("prep_time") or source_data.get("prep_time") or "")[:40]
    cook_time = _clean_text(parsed.get("cook_time") or source_data.get("cook_time") or "")[:40]
    notes = _clean_text(parsed.get("notes") or "")[:500]

    raw_ings = parsed.get("ingredients") or []
    ingredients = []
    if isinstance(raw_ings, list):
        for item in raw_ings[:80]:
            if isinstance(item, str):
                name = _clean_text(item)[:120]
                if name:
                    ingredients.append({"name": name, "catalog_name": "", "amount": "", "is_pantry": False})
                continue
            if not isinstance(item, dict):
                continue
            name = _clean_text(item.get("name") or item.get("catalog_name") or "")[:120]
            if not name:
                continue
            name = _expand_abbreviations(name)
            amount = _clean_text(item.get("amount") or "")[:160]
            # Avoid redundant amount identical to ingredient name (e.g. name='Μέλι', amount='μέλι')
            if amount and db.normalize(amount) == db.normalize(name):
                amount = ""
            is_pantry = db.normalize(name) in PANTRY_STAPLES or db.normalize(name) in TAP_WATER_NAMES
            ingredients.append({
                "name": name,
                "amount": amount,
                "is_pantry": is_pantry,
            })

    if not ingredients:
        raise RecipeError("Δεν εντοπίστηκαν υλικά στη συνταγή. Έλεγξε το link ή το κείμενο και δοκίμασε ξανά.")

    raw_steps = parsed.get("steps") or []
    steps = []
    if isinstance(raw_steps, list):
        for st in raw_steps[:60]:
            s = _strip_step_prefix(st)
            if s:
                steps.append(s[:1000])

    return {
        "title": title,
        "source_url": source_data.get("source_url", ""),
        "image_url": source_data.get("image_url", ""),
        "servings": servings,
        "prep_time": prep_time,
        "cook_time": cook_time,
        "ingredients": ingredients,
        "steps": steps,
        "notes": notes,
    }


# --------------------------------------------------------------------------- catalog matching

def _stemmed_tokens(text):
    tokens = re.findall(r"[^\W\d_]+", db.normalize(text))
    return [db.stem(db.fold(t)) for t in tokens if len(t) >= 3]


def match_ingredients_to_catalog(conn, ingredients):
    """Resolve each extracted ingredient to an active catalog product_id strictly and safely.
    - Never collapses distinct products (e.g. άχνη ζάχαρη != ζάχαρη, μοσχοκάρυδο != καρύδια,
      μαγειρική σόδα != σόδα drink, νερό != νερό μικρό).
    - When linking a specific variant to a generic catalog item (e.g. Λικέρ πικραμύγδαλο -> Λικέρ),
      preserves the specific ingredient name so details are never lost."""
    rows = conn.execute(
        "SELECT id, name, category_slug, custom FROM products WHERE active = 1 ORDER BY custom, rank IS NULL, rank, id"
    ).fetchall()

    by_norm = {}
    by_fold = {}
    food_items = []
    for r in rows:
        is_food = (r["category_slug"] not in NON_FOOD_CATEGORIES)
        norm = db.normalize(r["name"])
        folded = db.fold(norm)
        if norm not in by_norm or (is_food and not by_norm[norm][1]):
            by_norm[norm] = (r, is_food)
        if folded not in by_fold or (is_food and not by_fold[folded][1]):
            by_fold[folded] = (r, is_food)
        if is_food:
            food_items.append((r, _stemmed_tokens(r["name"])))

    def find_match(raw_name):
        """Return (product_row, keep_specific_name) or (None, True)."""
        if not raw_name:
            return None, True
        norm = db.normalize(raw_name)
        # Never link cooking/tap water to bottled water
        if norm in TAP_WATER_NAMES:
            return None, True

        # Check explicit synonym table first
        syn = INGREDIENT_SYNONYMS.get(norm)
        if syn and syn in by_norm:
            return by_norm[syn][0], False

        # Pass 1: exact normalized match
        if norm in by_norm:
            return by_norm[norm][0], False

        # Pass 2: exact folded match (spelling/accent variants like γαρύφαλλο -> Γαρίφαλο)
        folded = db.fold(norm)
        if folded in by_fold:
            return by_fold[folded][0], False

        q_list = _stemmed_tokens(raw_name)
        q_tokens = set(q_list)
        if not q_tokens:
            return None, True
        raw_words = set(re.findall(r"[^\W\d_]+", norm))

        # Pass 3: exact stem-set equality (e.g. Ντομάτα -> Ντομάτες, Πορτοκάλι -> Πορτοκάλια)
        for r, p_list in food_items:
            p_tokens = set(p_list)
            if p_tokens and q_tokens == p_tokens:
                return r, False

        # Guard: if ingredient has a distinct shelf-product qualifier, do NOT collapse into a generic item
        if raw_words & DISTINCT_QUALIFIERS:
            return None, True

        # Pass 4: safe generalization to a generic 1-word catalog product whose first stem matches
        # (e.g. "Λικέρ πικραμύγδαλο" -> catalog "Λικέρ", keeping display name "Λικέρ πικραμύγδαλο")
        q_first = q_list[0]
        for r, p_list in food_items:
            if len(p_list) == 1 and p_list[0] == q_first and len(q_list) >= 2:
                # Never collapse spices/baking items onto unrelated single words
                return r, True
            # Single-word ingredient matching a 2-word catalog default whose first stem matches
            # (e.g. "Κρεμμύδι" -> "Κρεμμύδια ξερά", excluding bottled water / flavored variants)
            if len(q_list) == 1 and len(p_list) == 2 and p_list[0] == q_first:
                p_norm = db.normalize(r["name"])
                if not any(bad in p_norm for bad in ("μικρο", "6αδα", "καστανη", "φαρινα", "ολικησ", "σοκολατουχο")):
                    return r, False
        return None, True

    matched = []
    for ing in ingredients:
        raw_name = ing["name"]
        row, keep_specific = find_match(raw_name)
        norm_raw = db.normalize(raw_name)
        if row:
            display_name = raw_name if keep_specific else row["name"]
            is_pantry = (norm_raw in PANTRY_STAPLES) or (db.normalize(row["name"]) in PANTRY_STAPLES)
            matched.append({
                "product_id": row["id"],
                "name": display_name,
                "amount": ing.get("amount", ""),
                "qty": 1.0,
                "is_pantry": is_pantry,
            })
        else:
            is_pantry = (norm_raw in PANTRY_STAPLES) or (norm_raw in TAP_WATER_NAMES)
            matched.append({
                "product_id": None,
                "name": raw_name,
                "amount": ing.get("amount", ""),
                "qty": 1.0,
                "is_pantry": is_pantry,
            })
    return matched


def import_recipe(conn, *, url=None, text=None):
    """End-to-end import: acquire content -> Ollama parse -> strict catalog match -> cache photo."""
    if url:
        source_data = fetch_recipe_page(url)
    elif text:
        cleaned = (text or "").strip()
        if len(cleaned) < 10:
            raise RecipeError("Επικόλλησε λίγο περισσότερο κείμενο συνταγής.")
        source_data = {"kind": "text", "title": "", "image_url": "", "source_url": "", "text": cleaned[:15000]}
    else:
        raise RecipeError("Δώσε είτε link συνταγής είτε κείμενο.")

    recipe = parse_recipe_with_ai(source_data)
    recipe["ingredients"] = match_ingredients_to_catalog(conn, recipe["ingredients"])
    if recipe.get("image_url"):
        recipe["image_url"] = cache_recipe_image(recipe["image_url"])
    return recipe
