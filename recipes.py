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

# Staples that almost every kitchen already has (unchecked by default in shopping checklist).
PANTRY_STAPLES = {
    "αλατι", "πιπερι", "αλατοπιπερο", "νερο", "ελαιολαδο", "ηλιελαιο",
    "σπορελαιο", "ξυδι", "ξιδι", "ζαχαρη", "ριγανη", "θυμαρι", "δεντρολιβανο",
    "δαφνη", "φυλλα δαφνης", "κανελα", "παπρικα", "κυμινο", "μοσχοκαρυδο",
    "αλευρι", "αλευρι για ολες τις χρησεις", "μπεικιν παουντερ", "σοδα μαγειρικης",
}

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


def parse_recipe_with_ai(source_data, catalog_names):
    catalog_block = (
        f"\nΣχετικά προϊόντα καταλόγου (διάλεξε ακριβές όνομα για `catalog_name` αν ταιριάζει):\n{', '.join(catalog_names)}"
        if catalog_names else ""
    )

    # Fast path for Greek JSON-LD recipes: keep exact title/servings/times/steps from the site,
    # and use Ollama strictly to normalize & match the ingredients list (faster & never overflows context).
    if (
        source_data["kind"] == "jsonld"
        and source_data.get("ingredients")
        and _has_greek(source_data.get("title", "") + " " + " ".join(source_data["ingredients"][:3]))
    ):
        system_prompt = (
            "Είσαι βοηθός λίστας supermarket. "
            "Μετατρέπεις τη λίστα υλικών μιας ελληνικής συνταγής σε ΜΟΝΟ ένα έγκυρο JSON object:\n"
            '{"ingredients": [{"name": "Καθαρό γενικό όνομα προϊόντος στα Ελληνικά χωρίς ποσότητα/κοπή (π.χ. Ντομάτες, Αλεύρι, Μέλι)", '
            '"catalog_name": "Ακριβές όνομα από τον κατάλογο αν ταιριάζει, αλλιώς κενό", '
            '"amount": "Ποσότητα και προετοιμασία (π.χ. 500 γρ., 2 κ.σ.)", '
            '"is_pantry": false}]}\n'
            "Κανόνες: Κράτα ΟΛΑ τα υλικά της λίστας. "
            "`is_pantry: true` μόνο για βασικά ντουλαπιού (αλάτι, πιπέρι, νερό, ελαιόλαδο, ηλιέλαιο, σπορέλαιο, ξύδι, ζάχαρη, ρίγανη, θυμάρι, κανέλα, γαρύφαλλο, πάπρικα, σόδα μαγειρικής, μπέικιν πάουντερ)."
            f"{catalog_block}"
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
        '    {"name": "Καθαρό γενικό όνομα προϊόντος στα Ελληνικά χωρίς ποσότητα/κοπή (π.χ. Ντομάτες, Φέτα, Κιμάς μοσχαρίσιος)", '
        '"catalog_name": "Ακριβές όνομα από τον κατάλογο αν ταιριάζει, αλλιώς κενό", '
        '"amount": "Ποσότητα και προετοιμασία (π.χ. 200 γρ., 2 μέτριες)", '
        '"is_pantry": false}\n'
        "  ],\n"
        '  "steps": ["Βήμα εκτέλεσης χωρίς αρίθμηση"],\n'
        '  "notes": "Προαιρετική συμβουλή ή κενό"\n'
        "}\n"
        "Κανόνες: Όλα στα Ελληνικά (μετάφρασε αν είναι ξενόγλωσση). "
        "`is_pantry: true` μόνο για βασικά ντουλαπιού (αλάτι, πιπέρι, νερό, ελαιόλαδο, ξύδι, ζάχαρη, ρίγανη, θυμάρι, κανέλα, πάπρικα). "
        "Μην επινοείς υλικά ή βήματα. Χωρίς αρίθμηση στα steps."
        f"{catalog_block}"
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
        user_prompt = header + "Κείμενο συνταγής:\n" + source_data.get("text", "")[:6000]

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
            cat_name = _clean_text(item.get("catalog_name") or "")[:120]
            amount = _clean_text(item.get("amount") or "")[:120]
            is_pantry = bool(item.get("is_pantry", False))
            if not is_pantry and db.normalize(name) in PANTRY_STAPLES:
                is_pantry = True
            ingredients.append({
                "name": name,
                "catalog_name": cat_name,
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
    """Resolve each extracted ingredient to an active product_id when a strong match exists."""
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
        # Prefer bundled food products over custom or non-food collisions
        if norm not in by_norm or (is_food and not by_norm[norm][1]):
            by_norm[norm] = (r, is_food)
        if folded not in by_fold or (is_food and not by_fold[folded][1]):
            by_fold[folded] = (r, is_food)
        if is_food:
            food_items.append((r, set(_stemmed_tokens(r["name"]))))

    def find_match(candidate):
        if not candidate:
            return None
        norm = db.normalize(candidate)
        if norm in by_norm:
            return by_norm[norm][0]
        folded = db.fold(norm)
        if folded in by_fold:
            return by_fold[folded][0]
        q_tokens = set(_stemmed_tokens(candidate))
        if not q_tokens:
            return None
        best_row = None
        best_score = 0.0
        for r, p_tokens in food_items:
            if not p_tokens:
                continue
            inter = q_tokens & p_tokens
            if not inter:
                continue
            jaccard = len(inter) / len(q_tokens | p_tokens)
            p_first = _stemmed_tokens(r["name"])[:1]
            q_first = _stemmed_tokens(candidate)[:1]
            if len(q_tokens) == 1 and len(p_tokens) == 1 and inter:
                score = 0.95
            elif q_tokens == p_tokens:
                score = 0.98
            elif jaccard >= 0.66:
                score = jaccard
            elif len(q_tokens) == 1 and p_first == q_first and len(p_tokens) == 2:
                # e.g. "Κρεμμύδια" -> "Κρεμμύδια ξερά"
                score = 0.7
            elif len(p_tokens) == 1 and p_first == q_first:
                # e.g. "Πιπεριά πράσινη" -> "Πιπεριές"
                score = 0.68
            else:
                continue
            if score > best_score:
                best_score = score
                best_row = r
        return best_row

    matched = []
    for ing in ingredients:
        row = find_match(ing.get("catalog_name")) or find_match(ing.get("name"))
        if row:
            is_pantry = bool(ing.get("is_pantry", False)) or (db.normalize(row["name"]) in PANTRY_STAPLES)
            matched.append({
                "product_id": row["id"],
                "name": row["name"],
                "amount": ing.get("amount", ""),
                "qty": 1.0,
                "is_pantry": is_pantry,
            })
        else:
            matched.append({
                "product_id": None,
                "name": ing["name"],
                "amount": ing.get("amount", ""),
                "qty": 1.0,
                "is_pantry": bool(ing.get("is_pantry", False)),
            })
    return matched


def import_recipe(conn, *, url=None, text=None):
    """End-to-end import: acquire content -> Ollama parse -> match catalog -> cache photo."""
    if url:
        source_data = fetch_recipe_page(url)
    elif text:
        cleaned = (text or "").strip()
        if len(cleaned) < 10:
            raise RecipeError("Επικόλλησε λίγο περισσότερο κείμενο συνταγής.")
        source_data = {"kind": "text", "title": "", "image_url": "", "source_url": "", "text": cleaned[:15000]}
    else:
        raise RecipeError("Δώσε είτε link συνταγής είτε κείμενο.")

    catalog_names = _candidate_catalog_names(conn, source_data)
    recipe = parse_recipe_with_ai(source_data, catalog_names)
    recipe["ingredients"] = match_ingredients_to_catalog(conn, recipe["ingredients"])
    if recipe.get("image_url"):
        recipe["image_url"] = cache_recipe_image(recipe["image_url"])
    return recipe
