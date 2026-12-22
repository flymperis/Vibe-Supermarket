/* Vibe Supermarket — the whole front end. Vanilla JS, no build step. */
(() => {
    "use strict";

    const $ = (sel, el = document) => el.querySelector(sel);
    const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
    const POLL_MS = 2500;

    const S = {
        version: 0,
        recipesVersion: 0,
        items: [],
        products: new Map(),      // id → product, for every product we've rendered
        categories: null,
        catMap: new Map(),
        view: "list",
        catalog: { cat: null },
        search: { q: "", seq: 0 },
        suggestions: null,
        recipes: null,
        recipesFilter: "",
        activeRecipe: null,
        activeServings: 4,
        doneSteps: new Set(),
        nutrition: null,
        nutritionUserIdx: 0,
    };

    // ------------------------------------------------------------------ utils

    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const qtyFmt = (q) => (Number.isInteger(q) ? String(q) : q.toFixed(1).replace(".", ","));
    const icon = (id) => `<svg><use href="#i-${id}"/></svg>`;
    const initial = (name) => esc((name || "?").trim().charAt(0).toUpperCase());
    const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
    const vibrate = () => navigator.vibrate && navigator.vibrate(8);

    async function api(method, url, data) {
        const opts = { method, headers: {} };
        if (data !== undefined) {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(data);
        }
        const r = await fetch(url, opts);
        let json = null;
        try { json = await r.json(); } catch {}
        if (!r.ok) {
            const err = new Error(json?.error || `${r.status}`);
            err.status = r.status;
            throw err;
        }
        if (json && Array.isArray(json.items) && "version" in json) applyState(json);
        return json;
    }

    async function mutate(method, url, data) {
        try {
            return await api(method, url, data);
        } catch (e) {
            toast("Κάτι πήγε στραβά — δοκίμασε ξανά");
            poll(true);
            throw e;
        }
    }

    // ------------------------------------------------------------------ live sync

    let pollTimer = null;
    let pollBusy = false;

    async function poll(force) {
        if (pollBusy) return;
        pollBusy = true;
        try {
            const r = await fetch(`/api/state?v=${force ? 0 : S.version}`);
            if (!r.ok) throw new Error();
            const s = await r.json();
            $("#sync-dot").classList.remove("offline");
            if (!s.unchanged) {
                const fromRemote = S.version && s.version !== S.version;
                applyState(s);
                if (fromRemote) pulse();
            }
        } catch {
            $("#sync-dot").classList.add("offline");
        } finally {
            pollBusy = false;
        }
    }

    function startPolling() {
        clearInterval(pollTimer);
        pollTimer = setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
    }
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
    window.addEventListener("focus", () => poll());
    window.addEventListener("online", () => poll());

    function pulse() {
        const d = $("#sync-dot");
        d.classList.remove("pulse");
        void d.offsetWidth;
        d.classList.add("pulse");
    }

    function applyState(s) {
        const recipesChanged = s.recipes_version && S.recipesVersion && s.recipes_version !== S.recipesVersion;
        S.version = s.version;
        if (s.recipes_version) S.recipesVersion = s.recipes_version;
        S.items = s.items;
        renderList();
        refreshTiles();
        if (S.sheetSync) S.sheetSync();
        if (S.view === "nutrition" && S.nutrition) drawNutrition();
        if (recipesChanged) {
            S.recipes = null;
            if (S.view === "recipes") renderRecipes(true);
            if (S.activeRecipe) refreshActiveRecipe();
        } else if (S.activeRecipe) {
            renderActiveRecipe();
        }
    }

    const openItemFor = (pid) => S.items.find((i) => i.product_id === pid && !i.checked);

    // ------------------------------------------------------------------ list view

    function renderList() {
        const open = S.items.filter((i) => !i.checked);
        const done = S.items.filter((i) => i.checked);
        const el = $("#list-content");

        const badge = $("#tab-badge");
        badge.hidden = !open.length;
        badge.textContent = open.length;

        $("#list-summary").textContent = !S.items.length
            ? "Τίποτα για ψώνια ακόμα"
            : open.length
                ? `${plural(open.length, "πράγμα", "πράγματα")} να πάρουμε${done.length ? ` · ${done.length} στο καλάθι` : ""}`
                : "Όλα στο καλάθι 🎉";

        if (!S.items.length) {
            el.innerHTML = `
                <div class="empty">
                    <div class="big">🛒</div>
                    <h2>Η λίστα είναι άδεια</h2>
                    <p>Πάτα στην αναζήτηση και γράψε τι χρειάζεστε. Ό,τι προσθέτει ο ένας το βλέπει αμέσως και ο άλλος.</p>
                </div>
                <div id="empty-suggest"></div>`;
            renderEmptySuggestions();
            return;
        }

        const groups = new Map();
        for (const it of open) {
            const key = it.category_name;
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(it);
        }
        let html = "";
        for (const [name, items] of groups) {
            html += `<div class="group-title">${esc(name)} <span class="count">${items.length}</span></div>
                     <div class="card">${items.map(rowHTML).join("")}</div>`;
        }
        if (done.length) {
            html += `<div class="group-title">Στο καλάθι <span class="count">${done.length}</span>
                        <span class="spacer"></span><button data-act="clear-checked">Καθαρισμός</button></div>
                     <div class="card">${done.map(rowHTML).join("")}</div>`;
        }
        el.innerHTML = html;
    }

    function thumbHTML(item, cls = "thumb") {
        if (item.image) return `<img class="${cls}" src="${item.image}" alt="" loading="lazy">`;
        if (item.emoji) return `<div class="${cls} emoji">${esc(item.emoji)}</div>`;
        return `<div class="${cls} letter">${initial(item.name)}</div>`;
    }

    function photoHTML(p) {
        if (p.image) return `<img src="${p.image}" alt="" loading="lazy">`;
        if (p.emoji) return `<span class="emoji">${esc(p.emoji)}</span>`;
        return `<span class="letter">${initial(p.name)}</span>`;
    }

    function rowHTML(it) {
        const meta = [];
        if (it.custom) meta.push("Δικό μας");
        if (it.note) meta.push(`<span class="note">${esc(it.note)}</span>`);
        return `
            <div class="swipe-wrap" data-id="${it.id}">
                <div class="swipe-bg">${icon("trash")}</div>
                <div class="row ${it.checked ? "done" : ""}" data-id="${it.id}">
                    <button class="check" data-act="toggle" aria-label="Το πήραμε">${icon("check")}</button>
                    ${thumbHTML(it)}
                    <div class="row-main">
                        <div class="row-name">${esc(it.name)}</div>
                        ${meta.length ? `<div class="row-meta">${meta.join(" · ")}</div>` : ""}
                    </div>
                    <button class="qty-pill ${it.qty === 1 ? "more" : ""}" data-act="open" aria-label="Λεπτομέρειες">
                        ${it.qty === 1 ? icon("chevron") : qtyFmt(it.qty)}</button>
                </div>
            </div>`;
    }

    async function renderEmptySuggestions() {
        const sug = await loadSuggestions();
        const host = $("#empty-suggest");
        if (!host) return;
        const picks = dedupe([...sug.favorites, ...sug.frequent]).slice(0, 12);
        if (!picks.length) return;
        host.innerHTML = `<div class="section-head"><h2>Μήπως χρειάζεστε;</h2></div>
                          <div class="grid">${picks.map(tileHTML).join("")}</div>`;
    }

    function dedupe(list) {
        const seen = new Set();
        return list.filter((p) => !seen.has(p.id) && seen.add(p.id));
    }

    // list interactions
    $("#list-content").addEventListener("click", (e) => {
        const act = e.target.closest("[data-act]");
        if (act?.dataset.act === "clear-checked") return clearChecked();
        const row = e.target.closest(".row");
        if (!row || row.dataset.swiped) return;
        const it = S.items.find((i) => i.id === +row.dataset.id);
        if (!it) return;
        if (row.dataset.longpress) return;
        // Tap the circle to check it off; tap anywhere else on the row to open details.
        if (act?.dataset.act === "toggle") toggleItem(it);
        else openItemSheet(it);
    });

    async function toggleItem(it) {
        vibrate();
        it.checked = !it.checked;
        renderList();
        await mutate("PATCH", `/api/items/${it.id}`, { checked: it.checked });
    }

    async function clearChecked() {
        const done = S.items.filter((i) => i.checked);
        S.items = S.items.filter((i) => !i.checked);
        renderList();
        await mutate("POST", "/api/items/clear-checked", {});
        toast(`Καθαρίστηκαν ${plural(done.length, "προϊόν", "προϊόντα")}`, "Αναίρεση", () =>
            mutate("POST", "/api/items/restore", { items: done }));
    }

    async function deleteItem(it) {
        S.items = S.items.filter((i) => i.id !== it.id);
        renderList();
        refreshTiles();
        await mutate("DELETE", `/api/items/${it.id}`);
        toast(`Αφαιρέθηκε: ${it.name}`, "Αναίρεση", () => mutate("POST", "/api/items/restore", { items: [it] }));
    }

    // swipe-left to delete, long-press to open details
    (() => {
        let start = null;
        const list = $("#list-content");
        list.addEventListener("pointerdown", (e) => {
            const row = e.target.closest(".row");
            if (!row || e.target.closest(".check")) return;
            delete row.dataset.swiped;
            delete row.dataset.longpress;
            start = { x: e.clientX, y: e.clientY, row, dx: 0, locked: null };
            start.timer = setTimeout(() => {
                if (!start || start.locked) return;
                row.dataset.longpress = "1";
                vibrate();
                const it = S.items.find((i) => i.id === +row.dataset.id);
                if (it) openItemSheet(it);
            }, 500);
        });
        list.addEventListener("pointermove", (e) => {
            if (!start) return;
            const dx = e.clientX - start.x, dy = e.clientY - start.y;
            if (start.locked === null && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
                start.locked = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
                clearTimeout(start.timer);
            }
            if (start.locked !== "x") return;
            start.dx = Math.min(0, dx);
            start.row.classList.add("swiping");
            start.row.style.transform = `translateX(${start.dx}px)`;
        });
        const end = () => {
            if (!start) return;
            clearTimeout(start.timer);
            const { row, dx, locked } = start;
            start = null;
            row.classList.remove("swiping");
            if (locked === "x") {
                row.dataset.swiped = "1";
                setTimeout(() => delete row.dataset.swiped, 50);
            }
            if (dx < -Math.min(110, row.offsetWidth * 0.3)) {
                row.style.transform = "translateX(-100%)";
                const it = S.items.find((i) => i.id === +row.dataset.id);
                if (it) setTimeout(() => deleteItem(it), 160);
            } else {
                row.style.transform = "";
            }
        };
        list.addEventListener("pointerup", end);
        list.addEventListener("pointercancel", end);
        list.addEventListener("contextmenu", (e) => { if (e.target.closest(".row")) e.preventDefault(); });
    })();

    // ------------------------------------------------------------------ product tiles

    function remember(list) {
        for (const p of list) S.products.set(p.id, p);
        return list;
    }

    function tileControls(p) {
        const it = openItemFor(p.id);
        return it
            ? `<div class="stepper">
                   <button data-act="dec" aria-label="Λιγότερο">${icon(it.qty <= 1 ? "trash" : "minus")}</button>
                   <span>${qtyFmt(it.qty)}</span>
                   <button data-act="inc" aria-label="Περισσότερο">${icon("plus")}</button>
               </div>`
            : `<button class="add-btn" data-act="add" aria-label="Προσθήκη">${icon("plus")}</button>`;
    }

    function tileHTML(p) {
        S.products.set(p.id, p);
        const inList = !!openItemFor(p.id);
        return `
            <div class="tile ${inList ? "in-list" : ""}" data-pid="${p.id}">
                <button class="tile-photo" data-act="add" aria-label="Προσθήκη ${esc(p.name)}">${photoHTML(p)}</button>
                <button class="fav-btn ${p.favorite ? "on" : ""}" data-act="fav" aria-label="Αγαπημένο">${icon("heart")}</button>
                <div class="tile-body">
                    <div class="tile-name">${esc(p.name)}</div>
                    <div class="tile-foot">
                        <div class="tile-tag">${p.custom ? "Δικό μας" : ""}</div>
                        <div class="ctl">${tileControls(p)}</div>
                    </div>
                </div>
            </div>`;
    }

    function refreshTiles() {
        for (const tile of $$(".tile[data-pid]")) {
            const p = S.products.get(+tile.dataset.pid);
            if (!p) continue;
            const ctl = tileControls(p);
            const host = $(".ctl", tile);
            if (host.innerHTML.trim() !== ctl.trim()) host.innerHTML = ctl;
            tile.classList.toggle("in-list", !!openItemFor(p.id));
        }
    }

    async function addProduct(p, qty = 1) {
        vibrate();
        // Optimistic: show it on the list immediately.
        const existing = openItemFor(p.id);
        if (existing) existing.qty += qty;
        else S.items.push({ id: -Date.now(), product_id: p.id, name: p.name, qty, note: "", checked: false,
            image: p.image, emoji: p.emoji, category_name: S.catMap.get(p.category)?.name || "Άλλα", custom: p.custom });
        refreshTiles();
        renderList();
        await mutate("POST", "/api/items", { product_id: p.id, qty });
    }

    async function changeQty(p, delta) {
        const it = openItemFor(p.id);
        if (!it) return addProduct(p);
        vibrate();
        const qty = it.qty + delta;
        if (qty <= 0) S.items = S.items.filter((i) => i !== it);
        else it.qty = qty;
        refreshTiles();
        renderList();
        await mutate("PATCH", `/api/items/${it.id}`, { qty: Math.max(0, qty) });
    }

    async function toggleFav(p, btn) {
        p.favorite = !p.favorite;
        for (const t of $$(`.tile[data-pid="${p.id}"] .fav-btn`)) t.classList.toggle("on", p.favorite);
        if (btn) btn.classList.toggle("on", p.favorite);
        vibrate();
        S.suggestions = null;
        await mutate("POST", `/api/favorites/${p.id}`, { favorite: p.favorite });
    }

    document.addEventListener("click", (e) => {
        const act = e.target.closest("[data-act]");
        const tile = e.target.closest(".tile[data-pid]");
        if (!act || !tile) return;
        if (tile.dataset.longpress) { delete tile.dataset.longpress; return; }
        const p = S.products.get(+tile.dataset.pid);
        if (!p) return;
        const a = act.dataset.act;
        if (a === "add") {
            // Tapping the photo again adds one more; the toast confirms which list it went to.
            if (openItemFor(p.id)) changeQty(p, 1); else addProduct(p);
        }
        else if (a === "inc") changeQty(p, 1);
        else if (a === "dec") changeQty(p, -1);
        else if (a === "fav") toggleFav(p);
        else if (a === "details") openProductSheet(p);
    });

    // Long-press a tile for its details (favourite, edit/delete our own products).
    (() => {
        let timer = null;
        document.addEventListener("pointerdown", (e) => {
            const tile = e.target.closest(".tile[data-pid]");
            if (!tile || e.target.closest(".ctl, .fav-btn")) return;
            const x = e.clientX, y = e.clientY;
            const cancel = (ev) => {
                if (ev.type === "pointermove" && Math.hypot(ev.clientX - x, ev.clientY - y) < 10) return;
                clearTimeout(timer);
                document.removeEventListener("pointermove", cancel);
                document.removeEventListener("pointerup", cancel);
            };
            document.addEventListener("pointermove", cancel);
            document.addEventListener("pointerup", cancel);
            timer = setTimeout(() => {
                const p = S.products.get(+tile.dataset.pid);
                if (!p) return;
                tile.dataset.longpress = "1";
                vibrate();
                openProductSheet(p);
            }, 500);
        });
        document.addEventListener("contextmenu", (e) => { if (e.target.closest(".tile")) e.preventDefault(); });
    })();

    // ------------------------------------------------------------------ tabs & history

    // Each overlay (search, sheet, sub-page) pushes a history entry so the phone's
    // back gesture closes it instead of leaving the app.
    const layers = [];
    function pushLayer(close) {
        layers.push(close);
        history.pushState({ layer: layers.length }, "");
    }
    function popLayer() {
        if (layers.length) history.back();
    }
    window.addEventListener("popstate", () => {
        const close = layers.pop();
        if (close) close();
    });

    function showView(name) {
        S.view = name;
        for (const v of $$(".view")) v.hidden = v.dataset.view !== name;
        for (const b of $$(".tabbar button")) b.classList.toggle("active", b.dataset.tab === name);
        if (name === "nutrition") renderNutrition();
        if (name === "recipes") renderRecipes();
        if (name === "frequent") renderFrequent();
        if (name === "catalog" && !S.catalog.rendered) renderCatalog();
        window.scrollTo(0, 0);
    }
    for (const b of $$(".tabbar button")) {
        b.addEventListener("click", () => {
            if (S.view === b.dataset.tab) {
                if (b.dataset.tab === "catalog" && S.catalog.cat) catalogBack();
                window.scrollTo({ top: 0, behavior: "smooth" });
                return;
            }
            showView(b.dataset.tab);
        });
    }

    // ------------------------------------------------------------------ nutrition view

    function nutritionItemInList(item) {
        if (item.product_id) return !!openItemFor(item.product_id);
        const norm = normGr(item.name);
        return S.items.some((x) => !x.checked && normGr(x.name) === norm);
    }

    async function renderNutrition(force) {
        const el = $("#nutrition-content");
        if (!S.nutrition || force) {
            el.innerHTML = `<div class="empty"><p>Φόρτωση εβδομαδιαίας διατροφής...</p></div>`;
            try {
                S.nutrition = await api("GET", "/api/nutrition");
            } catch {
                S.nutrition = { connected: false, error: "Αποτυχία σύνδεσης με το VibeNutrition.", plans: [] };
            }
        }
        drawNutrition();
    }

    function drawNutrition() {
        const el = $("#nutrition-content");
        const usersHost = $("#nutrition-users");
        const addAllBtn = $("#nutrition-add-all-btn");
        const sub = $("#nutrition-subtitle");
        const data = S.nutrition;

        if (!data || !data.connected) {
            usersHost.hidden = true;
            addAllBtn.hidden = true;
            sub.textContent = "Εκτός σύνδεσης";
            el.innerHTML = `
                <div class="empty">
                    <div class="big">🥗</div>
                    <h2>Δεν συνδέθηκε με το VibeNutrition</h2>
                    <p>${esc(data?.error || "Έλεγξε ότι τρέχει το VibeNutrition.")}</p>
                </div>`;
            return;
        }

        const plans = data.plans || [];
        if (!plans.length) {
            usersHost.hidden = true;
            addAllBtn.hidden = true;
            sub.textContent = "Κανένα ενεργό πλάνο";
            el.innerHTML = `
                <div class="empty">
                    <div class="big">🥗</div>
                    <h2>Δεν υπάρχει ενεργό πλάνο διατροφής</h2>
                    <p>Φτιάξε το εβδομαδιαίο πλάνο σου στο <strong>nutrition.pixleye.com</strong> και τα υλικά θα εμφανιστούν αυτόματα εδώ!</p>
                </div>`;
            return;
        }

        if (S.nutritionUserIdx >= plans.length) S.nutritionUserIdx = 0;
        const plan = plans[S.nutritionUserIdx];
        sub.textContent = `${plan.title}${plan.target_kcal ? ` · ${plan.target_kcal} kcal` : ""}`;

        if (plans.length > 1) {
            usersHost.hidden = false;
            usersHost.innerHTML = plans.map((p, idx) =>
                `<button class="nut-pill ${idx === S.nutritionUserIdx ? "active" : ""}" data-nut-u="${idx}">${esc(p.display_name)}</button>`
            ).join("");
            for (const btn of $$("[data-nut-u]", usersHost)) {
                btn.addEventListener("click", () => {
                    S.nutritionUserIdx = +btn.dataset.nutU;
                    drawNutrition();
                });
            }
        } else {
            usersHost.hidden = true;
        }

        const allItems = [];
        let html = "";
        for (const cat of plan.categories || []) {
            html += `<div class="group-title">${esc(cat.category)} <span class="count">${cat.items.length}</span></div><div class="card">`;
            for (const item of cat.items) {
                const idx = allItems.length;
                allItems.push(item);
                const inList = nutritionItemInList(item);
                const meta = [];
                if (item.amount) meta.push(`<span class="note">${esc(item.amount)}</span>`);
                if (inList) meta.push("Ήδη στη λίστα");
                html += `
                    <div class="row nut-row ${inList ? "in-list" : ""}" data-nut-idx="${idx}">
                        ${thumbHTML(item)}
                        <div class="row-main">
                            <div class="row-name">${esc(item.name)}</div>
                            ${meta.length ? `<div class="row-meta">${meta.join(" · ")}</div>` : ""}
                        </div>
                        <button class="nut-add-btn ${inList ? "added" : ""}" data-nut-add="${idx}" aria-label="Προσθήκη στη λίστα">
                            ${inList ? icon("check") : icon("plus")}
                        </button>
                    </div>`;
            }
            html += `</div>`;
        }

        const missing = allItems.filter((it) => !nutritionItemInList(it));
        addAllBtn.hidden = !allItems.length;
        addAllBtn.querySelector("span").textContent = missing.length ? `Όλα (${missing.length})` : "Στη λίστα ✓";
        addAllBtn.disabled = !missing.length;
        addAllBtn.onclick = async () => {
            if (!missing.length) return;
            addAllBtn.disabled = true;
            try {
                const res = await api("POST", "/api/nutrition/add-to-list", {
                    person: plan.display_name,
                    items: missing.map((i) => ({ product_id: i.product_id, name: i.name, amount: i.amount })),
                });
                drawNutrition();
                toast(`Προστέθηκαν ${plural(res.added_count || missing.length, "υλικό", "υλικά")} στη λίστα`, "Λίστα", () => showView("list"));
            } catch (e) {
                addAllBtn.disabled = false;
                toast(e.message || "Κάτι πήγε στραβά");
            }
        };

        el.innerHTML = html;

        for (const btn of $$("[data-nut-add]", el)) {
            btn.addEventListener("click", async () => {
                const item = allItems[+btn.dataset.nutAdd];
                if (!item) return;
                vibrate();
                btn.disabled = true;
                try {
                    await api("POST", "/api/nutrition/add-to-list", {
                        person: plan.display_name,
                        items: [{ product_id: item.product_id, name: item.name, amount: item.amount }],
                    });
                    drawNutrition();
                    toast(`Στη λίστα: ${item.name}`, "Λίστα", () => showView("list"));
                } catch (e) {
                    btn.disabled = false;
                    toast(e.message || "Κάτι πήγε στραβά");
                }
            });
        }
    }

    $("#nutrition-refresh-btn")?.addEventListener("click", () => renderNutrition(true));

    // ------------------------------------------------------------------ recipes view

    const normGr = (s) => String(s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/ς/g, "σ");

    function parseNumToken(tok) {
        const vulgar = { "½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3 };
        tok = tok.trim();
        const mixed = tok.match(/^(\d+)\s+([½¼¾⅓⅔]|\d+\s*\/\s*\d+)$/);
        if (mixed) return +mixed[1] + parseNumToken(mixed[2]);
        if (tok in vulgar) return vulgar[tok];
        if (tok.includes("/")) { const [a, b] = tok.split("/"); return +b ? +a / +b : 0; }
        return parseFloat(tok.replace(",", "."));
    }

    function fmtScaled(val) {
        if (val >= 20 || Math.abs(val - Math.round(val)) < 0.04) return String(Math.round(val));
        if (val < 1) return val.toFixed(2).replace(/0+$/, "").replace(/\.$/, "").replace(".", ",");
        return val.toFixed(1).replace(/\.0$/, "").replace(".", ",");
    }

    function scaleAmount(amount, factor) {
        if (!amount || Math.abs(factor - 1) < 0.005) return amount || "";
        const num = "(?:\\d+\\s+[½¼¾⅓⅔]|\\d+\\s+\\d+\\s*\\/\\s*\\d+|\\d+\\s*\\/\\s*\\d+|\\d+(?:[.,]\\d+)?|[½¼¾⅓⅔])";
        const text = String(amount).trim();
        const rangeRe = new RegExp(`^(${num})(\\s*[-–—]\\s*)(${num})(.*)$`);
        const mr = text.match(rangeRe);
        if (mr) {
            return `${fmtScaled(parseNumToken(mr[1]) * factor)}${mr[2]}${fmtScaled(parseNumToken(mr[3]) * factor)}${mr[4]}`;
        }
        const singleRe = new RegExp(`^(${num})(.*)$`);
        const ms = text.match(singleRe);
        if (ms) return `${fmtScaled(parseNumToken(ms[1]) * factor)}${ms[2]}`;
        return amount;
    }

    function hostLabel(url) {
        try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
    }

    function isIngInOpenList(ing) {
        if (ing.product_id) return !!openItemFor(ing.product_id);
        const target = normGr(ing.name);
        return S.items.some((i) => !i.checked && normGr(i.name) === target);
    }

    async function loadRecipes(force) {
        if (!S.recipes || force) {
            const res = await api("GET", "/api/recipes");
            S.recipes = res.recipes || [];
            if (res.recipes_version) S.recipesVersion = res.recipes_version;
        }
        return S.recipes;
    }

    async function renderRecipes(force) {
        const el = $("#recipes-content");
        if (!S.recipes) el.innerHTML = `<div class="spinner"></div>`;
        let list;
        try {
            list = await loadRecipes(force);
        } catch {
            el.innerHTML = `<div class="empty"><p>Δεν φορτώθηκαν οι συνταγές.</p></div>`;
            return;
        }
        $("#recipes-subtitle").textContent = !list.length
            ? "Αποθήκευσε συνταγές από link ή κείμενο με AI"
            : plural(list.length, "αποθηκευμένη συνταγή", "αποθηκευμένες συνταγές");
        $("#recipes-search-wrap").hidden = list.length < 2;

        if (!list.length) {
            el.innerHTML = `
                <div class="empty">
                    <div class="big">🍳</div>
                    <h2>Καμία συνταγή ακόμα</h2>
                    <p>Βάλε ένα link από site συνταγών (Άκης, Αργυρώ κ.ά.) ή επικόλλησε κείμενο και το AI θα αναγνωρίσει τα υλικά αυτόματα.</p>
                    <div style="margin-top:20px;max-width:280px;margin-left:auto;margin-right:auto">
                        <button class="btn primary" id="empty-add-recipe">${icon("sparkles")}Εισαγωγή συνταγής</button>
                    </div>
                </div>`;
            $("#empty-add-recipe", el)?.addEventListener("click", () => openImportRecipeSheet("url"));
            return;
        }

        const q = normGr(S.recipesFilter.trim());
        const shown = q ? list.filter((r) => normGr(r.title).includes(q) || normGr(r.source_url).includes(q)) : list;
        if (!shown.length) {
            el.innerHTML = `<div class="empty"><p>Δεν βρέθηκε συνταγή για «${esc(S.recipesFilter)}».</p></div>`;
            return;
        }

        el.innerHTML = `<div class="recipe-grid">${shown.map((r) => {
            const time = r.cook_time || r.prep_time;
            return `
                <button class="recipe-card" data-recipe-id="${r.id}">
                    <div class="recipe-cover">
                        ${r.image_url ? `<img src="${esc(r.image_url)}" alt="" loading="lazy">` : `<span class="emoji">🍳</span>`}
                    </div>
                    <div class="recipe-card-body">
                        <div class="recipe-card-title">${esc(r.title)}</div>
                        <div class="recipe-meta-row">
                            <span class="meta-pill">${plural(r.ingredient_count, "υλικό", "υλικά")}</span>
                            <span class="meta-pill">${plural(r.servings, "μερίδα", "μερίδες")}</span>
                            ${time ? `<span class="meta-pill">${icon("clock")}${esc(time)}</span>` : ""}
                        </div>
                    </div>
                </button>`;
        }).join("")}</div>`;
    }

    $("#recipe-add-btn").addEventListener("click", () => openImportRecipeSheet("url"));
    $("#recipes-content").addEventListener("click", (e) => {
        const card = e.target.closest("[data-recipe-id]");
        if (card) openRecipeDetail(+card.dataset.recipeId);
    });
    const rFilter = $("#recipes-filter"), rFilterClear = $("#recipes-filter-clear");
    rFilter.addEventListener("input", () => {
        S.recipesFilter = rFilter.value;
        rFilterClear.hidden = !rFilter.value;
        renderRecipes(false);
    });
    rFilterClear.addEventListener("click", () => {
        rFilter.value = "";
        S.recipesFilter = "";
        rFilterClear.hidden = true;
        renderRecipes(false);
        rFilter.focus();
    });

    // ------------------------------------------------------------------ import recipe sheet

    function openImportRecipeSheet(initialMode = "url", initialValue = "", initialError = "") {
        let mode = initialMode;
        const renderBody = (root) => {
            root.innerHTML = `
                <h2>Νέα συνταγή με AI</h2>
                <div class="muted">Το τοπικό AI αναγνωρίζει τα υλικά, τα ταιριάζει στον κατάλογο και κρατάει τα βήματα.</div>
                <div class="seg import-seg" id="imp-seg">
                    <button data-mode="url" class="${mode === "url" ? "active" : ""}">${icon("link")}Από Link</button>
                    <button data-mode="text" class="${mode === "text" ? "active" : ""}">${icon("file-text")}Από Κείμενο</button>
                </div>
                <div id="imp-err" class="error-box" ${initialError ? "" : "hidden"}>${esc(initialError)}</div>
                <div id="imp-form">
                    ${mode === "url" ? `
                        <label class="field">
                            <span>Link συνταγής</span>
                            <input id="imp-url" type="url" inputmode="url" autocomplete="off" autocorrect="off"
                                   placeholder="https://akispetretzikis.com/recipe/..." value="${esc(initialValue)}">
                        </label>
                        <p class="muted" style="margin:-6px 2px 14px;font-size:13px">Δουλεύει με ελληνικά &amp; ξένα sites (Άκης, Αργυρώ, Γ. Τσούλης, AllRecipes κ.ά.).</p>
                    ` : `
                        <label class="field">
                            <span>Κείμενο συνταγής</span>
                            <textarea id="imp-text" rows="6" placeholder="Επικόλλησε υλικά &amp; εκτέλεση από Instagram, YouTube, Viber/WhatsApp...">${esc(initialValue)}</textarea>
                        </label>
                    `}
                    <div class="actions">
                        <button class="btn primary" id="imp-go">${icon("sparkles")}Ανάλυση με AI</button>
                    </div>
                </div>
                <div id="imp-busy" class="import-busy" hidden>
                    <div class="spinner"></div>
                    <strong>${mode === "url" ? "Φόρτωση σελίδας & ανάλυση με AI…" : "Ανάλυση συνταγής με AI…"}</strong>
                    <p>Το τοπικό Ollama αναγνωρίζει υλικά και βήματα (συνήθως 5–20 δευτερόλεπτα).</p>
                </div>`;

            $("#imp-seg", root).addEventListener("click", (e) => {
                const b = e.target.closest("[data-mode]");
                if (!b || b.dataset.mode === mode) return;
                mode = b.dataset.mode;
                initialValue = "";
                initialError = "";
                renderBody(root);
            });

            const submit = async () => {
                const errBox = $("#imp-err", root);
                const payload = mode === "url"
                    ? { url: ($("#imp-url", root)?.value || "").trim() }
                    : { text: ($("#imp-text", root)?.value || "").trim() };
                if ((mode === "url" && !payload.url) || (mode === "text" && payload.text.length < 10)) {
                    errBox.textContent = mode === "url" ? "Βάλε πρώτα το link της συνταγής." : "Επικόλλησε λίγο περισσότερο κείμενο.";
                    errBox.hidden = false;
                    return;
                }
                errBox.hidden = true;
                $("#imp-form", root).hidden = true;
                $("#imp-seg", root).style.pointerEvents = "none";
                $("#imp-seg", root).style.opacity = ".5";
                $("#imp-busy", root).hidden = false;
                try {
                    const rec = await api("POST", "/api/recipes/import", payload);
                    S.recipes = null;
                    if (S.view === "recipes") renderRecipes(true);
                    closeSheet();
                    toast("Η συνταγή αποθηκεύτηκε!");
                    setTimeout(() => openRecipeDetail(rec.id, rec), 80);
                } catch (e) {
                    $("#imp-busy", root).hidden = true;
                    $("#imp-form", root).hidden = false;
                    $("#imp-seg", root).style.pointerEvents = "";
                    $("#imp-seg", root).style.opacity = "";
                    errBox.textContent = e.message || "Κάτι πήγε στραβά κατά την ανάλυση.";
                    errBox.hidden = false;
                }
            };

            $("#imp-go", root).addEventListener("click", submit);
            $("#imp-url", root)?.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } });
            const field = mode === "url" ? $("#imp-url", root) : $("#imp-text", root);
            if (!initialError) setTimeout(() => field?.focus(), 60);
        };
        openSheet("", renderBody);
    }

    // ------------------------------------------------------------------ recipe detail overlay

    const recipeDetailEl = $("#recipe-detail");
    let recipeDetailOpen = false;

    async function openRecipeDetail(id, preloaded) {
        S.doneSteps = new Set();
        recipeDetailEl.hidden = false;
        recipeDetailEl.scrollTop = 0;
        document.body.style.overflow = "hidden";
        if (!recipeDetailOpen) {
            recipeDetailOpen = true;
            pushLayer(() => {
                recipeDetailOpen = false;
                S.activeRecipe = null;
                recipeDetailEl.hidden = true;
                document.body.style.overflow = "";
            });
        }
        if (preloaded) {
            S.activeRecipe = preloaded;
            S.activeServings = preloaded.servings || 4;
            renderActiveRecipe();
            return;
        }
        $("#recipe-detail-bar-title").textContent = "Συνταγή";
        $("#recipe-detail-content").innerHTML = `<div class="spinner"></div>`;
        try {
            const rec = await api("GET", `/api/recipes/${id}`);
            if (!recipeDetailOpen) return;
            S.activeRecipe = rec;
            S.activeServings = rec.servings || 4;
            renderActiveRecipe();
        } catch {
            toast("Η συνταγή δεν βρέθηκε");
            closeRecipeDetail();
        }
    }

    async function refreshActiveRecipe() {
        if (!S.activeRecipe || !recipeDetailOpen) return;
        try {
            const rec = await api("GET", `/api/recipes/${S.activeRecipe.id}`);
            if (!recipeDetailOpen) return;
            S.activeRecipe = rec;
            renderActiveRecipe();
        } catch {
            closeRecipeDetail();
        }
    }

    function closeRecipeDetail() {
        if (!recipeDetailOpen) return;
        recipeDetailOpen = false;
        S.activeRecipe = null;
        popLayer();
    }

    $("#recipe-back").addEventListener("click", closeRecipeDetail);
    $("#recipe-reanalyze-btn").addEventListener("click", async () => {
        const rec = S.activeRecipe;
        if (!rec || !rec.source_url) return;
        const btn = $("#recipe-reanalyze-btn");
        btn.disabled = true;
        toast("Επανανάλυση συνταγής με AI…");
        try {
            const fresh = await api("POST", `/api/recipes/${rec.id}/reanalyze`, {});
            S.activeRecipe = fresh;
            S.activeServings = fresh.servings || 4;
            S.recipes = null;
            if (S.view === "recipes") renderRecipes(true);
            renderActiveRecipe();
            toast("Η συνταγή ενημερώθηκε!");
        } catch (e) {
            toast(e.message || "Αποτυχία επανανάλυσης");
        } finally {
            btn.disabled = false;
        }
    });
    $("#recipe-edit-btn").addEventListener("click", () => { if (S.activeRecipe) openEditRecipeSheet(S.activeRecipe); });
    $("#recipe-delete-btn").addEventListener("click", () => {
        const rec = S.activeRecipe;
        if (!rec) return;
        openSheet(`
            <h2>Διαγραφή συνταγής;</h2>
            <p class="muted" style="margin:6px 0 18px">Θα διαγραφεί η συνταγή «${esc(rec.title)}». Ό,τι έχεις ήδη προσθέσει στη λίστα ψωνιών θα παραμείνει.</p>
            <div class="actions">
                <button class="btn danger" id="r-del-yes">${icon("trash")}Ναι, διαγραφή</button>
                <button class="btn" id="r-del-no">Ακύρωση</button>
            </div>`, (root) => {
            $("#r-del-no", root).addEventListener("click", closeSheet);
            $("#r-del-yes", root).addEventListener("click", async () => {
                closeSheet();
                try {
                    await api("DELETE", `/api/recipes/${rec.id}`);
                    S.recipes = null;
                    if (S.view === "recipes") renderRecipes(true);
                    toast("Η συνταγή διαγράφηκε");
                    setTimeout(closeRecipeDetail, 80);
                } catch {
                    toast("Δεν ήταν δυνατή η διαγραφή");
                }
            });
        });
    });

    function renderActiveRecipe() {
        const rec = S.activeRecipe;
        if (!rec) return;
        $("#recipe-detail-bar-title").textContent = rec.title;
        $("#recipe-reanalyze-btn").hidden = !rec.source_url;
        const baseServ = rec.servings || 4;
        const factor = S.activeServings / baseServ;
        const host = rec.source_url ? hostLabel(rec.source_url) : "";
        const nonPantryCount = rec.ingredients.filter((i) => !i.is_pantry).length;

        const el = $("#recipe-detail-content");
        el.innerHTML = `
            <div class="recipe-hero">
                ${rec.image_url ? `<div class="recipe-hero-cover"><img src="${esc(rec.image_url)}" alt=""></div>` : ""}
                <div class="recipe-hero-body">
                    <h2>${esc(rec.title)}</h2>
                    <div class="recipe-meta-row">
                        <span class="meta-pill accent">${plural(rec.ingredients.length, "υλικό", "υλικά")}</span>
                        ${rec.prep_time ? `<span class="meta-pill">${icon("clock")}Προετ. ${esc(rec.prep_time)}</span>` : ""}
                        ${rec.cook_time ? `<span class="meta-pill">${icon("clock")}Μαγ. ${esc(rec.cook_time)}</span>` : ""}
                    </div>
                    ${rec.source_url ? `<a class="recipe-source-link" href="${esc(rec.source_url)}" target="_blank" rel="noopener noreferrer">${icon("external")}${esc(host || "Άνοιγμα πηγής")}</a>` : ""}
                    <div class="servings-bar">
                        <span class="label">Μερίδες${S.activeServings !== baseServ ? ` (×${fmtScaled(factor)})` : ""}</span>
                        <div class="mini-stepper">
                            <button data-serv="-1" aria-label="Λιγότερες μερίδες">${icon("minus")}</button>
                            <span>${plural(S.activeServings, "μερίδα", "μερίδες")}</span>
                            <button data-serv="1" aria-label="Περισσότερες μερίδες">${icon("plus")}</button>
                        </div>
                    </div>
                    <div class="scale-pills">
                        ${[[0.5, "½×"], [1, "1×"], [2, "2×"], [3, "3×"]].map(([mult, label]) => {
                            const target = Math.max(1, Math.min(500, Math.round(baseServ * mult)));
                            return `<button class="scale-pill ${S.activeServings === target ? "active" : ""}" data-scale-target="${target}">${label}</button>`;
                        }).join("")}
                    </div>
                </div>
            </div>

            <button class="btn primary recipe-cta" id="r-add-list">
                ${icon("cart")}Προσθήκη στη λίστα (${nonPantryCount || rec.ingredients.length})
            </button>

            <div class="group-title">Υλικά <span class="count">${rec.ingredients.length}</span></div>
            <div class="card">
                ${rec.ingredients.map((ing) => {
                    const scaled = scaleAmount(ing.amount, factor);
                    const inList = isIngInOpenList(ing);
                    const badges = [];
                    if (inList) badges.push(`<span class="badge-soft in-list">Στη λίστα</span>`);
                    if (ing.is_pantry) badges.push(`<span class="badge-soft">Ντουλάπι</span>`);
                    if (!ing.product_id) badges.push(`<span class="badge-soft">Εκτός καταλόγου</span>`);
                    return `
                        <div class="ing-row">
                            ${thumbHTML(ing)}
                            <div class="row-main">
                                <div class="row-name">${esc(ing.name)}</div>
                                ${scaled ? `<div class="ing-amount">${esc(scaled)}</div>` : ""}
                                ${badges.length ? `<div class="ing-badges">${badges.join("")}</div>` : ""}
                            </div>
                        </div>`;
                }).join("")}
            </div>

            ${rec.steps && rec.steps.length ? `
                <div class="group-title">Εκτέλεση <span class="count">${rec.steps.length}</span></div>
                <div class="card step-card">
                    ${rec.steps.map((st, idx) => `
                        <button class="step-item ${S.doneSteps.has(idx) ? "done" : ""}" data-step="${idx}">
                            <span class="step-num">${S.doneSteps.has(idx) ? "✓" : idx + 1}</span>
                            <span class="step-text">${esc(st)}</span>
                        </button>`).join("")}
                </div>` : ""}

            ${rec.notes ? `
                <div class="group-title">Σημειώσεις</div>
                <div class="card recipe-notes-box">${esc(rec.notes)}</div>` : ""}
        `;

        const stepSize = baseServ >= 25 ? 5 : 1;
        for (const b of $$("[data-serv]", el)) {
            b.addEventListener("click", () => {
                vibrate();
                const delta = +b.dataset.serv * stepSize;
                S.activeServings = Math.max(1, Math.min(500, S.activeServings + delta));
                renderActiveRecipe();
            });
        }
        for (const b of $$("[data-scale-target]", el)) {
            b.addEventListener("click", () => {
                vibrate();
                S.activeServings = Math.max(1, Math.min(500, +b.dataset.scaleTarget));
                renderActiveRecipe();
            });
        }
        for (const b of $$("[data-step]", el)) {
            b.addEventListener("click", () => {
                vibrate();
                const i = +b.dataset.step;
                if (S.doneSteps.has(i)) S.doneSteps.delete(i); else S.doneSteps.add(i);
                renderActiveRecipe();
            });
        }
        $("#r-add-list", el)?.addEventListener("click", () => openAddRecipeToListSheet(rec, S.activeServings));
    }

    // ------------------------------------------------------------------ add recipe to list checklist sheet

    function openAddRecipeToListSheet(rec, targetServings) {
        const baseServ = rec.servings || 4;
        const factor = targetServings / baseServ;
        const selected = new Set(rec.ingredients.filter((i) => !i.is_pantry).map((i) => i.id));
        if (!selected.size) rec.ingredients.forEach((i) => selected.add(i.id));

        const renderChecklist = (root) => {
            root.innerHTML = `
                <h2>Προσθήκη στη λίστα</h2>
                <div class="muted">${esc(rec.title)} · ${plural(targetServings, "μερίδα", "μερίδες")} — ξε-τικάρισε όσα έχεις ήδη σπίτι.</div>
                <div class="checklist-bar">
                    <span>Επιλεγμένα: <strong>${selected.size}</strong> / ${rec.ingredients.length}</span>
                    <div style="display:flex;gap:12px">
                        <button id="cl-all">Όλα</button>
                        <button id="cl-shop">Χωρίς ντουλάπι</button>
                    </div>
                </div>
                <div class="checklist-list">
                    ${rec.ingredients.map((ing) => {
                        const on = selected.has(ing.id);
                        const scaled = scaleAmount(ing.amount, factor);
                        const inList = isIngInOpenList(ing);
                        const meta = [];
                        if (scaled) meta.push(`<span class="note">${esc(scaled)}</span>`);
                        if (ing.is_pantry) meta.push("Ντουλάπι");
                        if (inList) meta.push("Ήδη στη λίστα");
                        return `
                            <button class="checklist-item ${on ? "selected" : ""}" data-ing-id="${ing.id}">
                                <span class="check">${icon("check")}</span>
                                ${thumbHTML(ing)}
                                <div class="row-main">
                                    <div class="row-name">${esc(ing.name)}</div>
                                    ${meta.length ? `<div class="row-meta">${meta.join(" · ")}</div>` : ""}
                                </div>
                            </button>`;
                    }).join("")}
                </div>
                <div class="actions">
                    <button class="btn primary" id="cl-submit" ${selected.size ? "" : "disabled"}>
                        ${icon("cart")}Προσθήκη ${plural(selected.size, "υλικού", "υλικών")} στη λίστα
                    </button>
                </div>`;

            for (const row of $$("[data-ing-id]", root)) {
                row.addEventListener("click", () => {
                    vibrate();
                    const id = +row.dataset.ingId;
                    if (selected.has(id)) selected.delete(id); else selected.add(id);
                    renderChecklist(root);
                });
            }
            $("#cl-all", root).addEventListener("click", () => {
                rec.ingredients.forEach((i) => selected.add(i.id));
                renderChecklist(root);
            });
            $("#cl-shop", root).addEventListener("click", () => {
                selected.clear();
                rec.ingredients.filter((i) => !i.is_pantry).forEach((i) => selected.add(i.id));
                renderChecklist(root);
            });
            $("#cl-submit", root).addEventListener("click", async () => {
                if (!selected.size) return;
                const btn = $("#cl-submit", root);
                btn.disabled = true;
                try {
                    const res = await api("POST", `/api/recipes/${rec.id}/add-to-list`, {
                        ingredient_ids: [...selected],
                        servings: targetServings,
                    });
                    closeSheet();
                    renderActiveRecipe();
                    toast(`Προστέθηκαν ${plural(res.added_count || selected.size, "υλικό", "υλικά")} στη λίστα`, "Λίστα", () => {
                        closeRecipeDetail();
                        setTimeout(() => showView("list"), 60);
                    });
                } catch (e) {
                    btn.disabled = false;
                    toast(e.message || "Κάτι πήγε στραβά");
                }
            });
        };
        openSheet("", renderChecklist);
    }

    // ------------------------------------------------------------------ edit recipe sheet

    function openEditRecipeSheet(rec) {
        const ings = rec.ingredients.map((i) => ({
            product_id: i.product_id,
            name: i.name,
            origName: i.name,
            amount: i.amount || "",
            is_pantry: !!i.is_pantry,
        }));

        openSheet(`
            <h2 style="margin-bottom:14px">Επεξεργασία συνταγής</h2>
            <label class="field"><span>Τίτλος</span><input id="er-title" value="${esc(rec.title)}" maxlength="140"></label>
            <div class="field-row-2">
                <label class="field"><span>Μερίδες</span><input id="er-serv" type="number" min="1" max="500" value="${rec.servings || 4}"></label>
                <label class="field"><span>Χρόνος μαγειρέματος</span><input id="er-cook" value="${esc(rec.cook_time || "")}" placeholder="π.χ. 45 λεπτά" maxlength="40"></label>
            </div>
            <label class="field"><span>Χρόνος προετοιμασίας</span><input id="er-prep" value="${esc(rec.prep_time || "")}" placeholder="π.χ. 20 λεπτά" maxlength="40"></label>
            <div class="field">
                <span>Υλικά (Όνομα · Ποσότητα · Ντουλάπι)</span>
                <div class="edit-ing-list" id="er-ings"></div>
                <button class="btn" id="er-add-ing" style="height:40px;font-size:14px">${icon("plus")}Προσθήκη υλικού</button>
            </div>
            <label class="field"><span>Εκτέλεση (ένα βήμα ανά γραμμή)</span>
                <textarea id="er-steps" rows="6">${esc((rec.steps || []).join("\n"))}</textarea>
            </label>
            <label class="field"><span>Σημειώσεις</span>
                <input id="er-notes" value="${esc(rec.notes || "")}" maxlength="500" placeholder="Προαιρετικές σημειώσεις">
            </label>
            <div class="actions">
                <button class="btn primary" id="er-save">${icon("check")}Αποθήκευση</button>
            </div>`, (root) => {
            const ingHost = $("#er-ings", root);
            const drawIngs = () => {
                ingHost.innerHTML = ings.map((ing, idx) => `
                    <div class="edit-ing-row" data-idx="${idx}">
                        <input class="ei-name" value="${esc(ing.name)}" placeholder="Υλικό">
                        <input class="ei-amt" value="${esc(ing.amount)}" placeholder="Ποσότητα">
                        <button type="button" class="pantry-toggle ${ing.is_pantry ? "on" : ""}" title="Βασικό ντουλαπιού">Ντ.</button>
                        <button type="button" class="edit-ing-del" aria-label="Αφαίρεση">${icon("x")}</button>
                    </div>`).join("");
                for (const row of $$(".edit-ing-row", ingHost)) {
                    const idx = +row.dataset.idx;
                    $(".ei-name", row).addEventListener("input", (e) => {
                        ings[idx].name = e.target.value;
                        if (ings[idx].name.trim() !== ings[idx].origName) ings[idx].product_id = null;
                    });
                    $(".ei-amt", row).addEventListener("input", (e) => { ings[idx].amount = e.target.value; });
                    $(".pantry-toggle", row).addEventListener("click", () => {
                        ings[idx].is_pantry = !ings[idx].is_pantry;
                        drawIngs();
                    });
                    $(".edit-ing-del", row).addEventListener("click", () => {
                        ings.splice(idx, 1);
                        drawIngs();
                    });
                }
            };
            drawIngs();
            $("#er-add-ing", root).addEventListener("click", () => {
                ings.push({ product_id: null, name: "", origName: "", amount: "", is_pantry: false });
                drawIngs();
                ingHost.lastElementChild?.querySelector(".ei-name")?.focus();
            });
            $("#er-save", root).addEventListener("click", async () => {
                const title = $("#er-title", root).value.trim();
                if (!title) return toast("Βάλε τίτλο συνταγής");
                const payload = {
                    title,
                    servings: Math.max(1, Math.min(500, +$("#er-serv", root).value || 4)),
                    prep_time: $("#er-prep", root).value.trim(),
                    cook_time: $("#er-cook", root).value.trim(),
                    notes: $("#er-notes", root).value.trim(),
                    steps: $("#er-steps", root).value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean),
                    ingredients: ings.filter((i) => i.name.trim()).map((i) => ({
                        product_id: i.product_id,
                        name: i.name.trim(),
                        amount: i.amount.trim(),
                        is_pantry: i.is_pantry,
                    })),
                };
                try {
                    const updated = await api("PATCH", `/api/recipes/${rec.id}`, payload);
                    S.activeRecipe = updated;
                    S.activeServings = updated.servings || 4;
                    S.recipes = null;
                    if (S.view === "recipes") renderRecipes(true);
                    renderActiveRecipe();
                    closeSheet();
                    toast("Η συνταγή ενημερώθηκε");
                } catch (e) {
                    toast(e.message || "Σφάλμα αποθήκευσης");
                }
            });
        });
    }

    // ------------------------------------------------------------------ frequent view

    async function loadSuggestions(force) {
        if (!S.suggestions || force) S.suggestions = await api("GET", "/api/suggestions");
        for (const k of ["favorites", "frequent", "recent", "custom"]) remember(S.suggestions[k]);
        return S.suggestions;
    }

    async function renderFrequent() {
        const el = $("#frequent-content");
        if (!S.suggestions) el.innerHTML = `<div class="spinner"></div>`;
        const s = await loadSuggestions(true);
        const section = (title, hint, list) => list.length
            ? `<div class="section-head"><h2>${title}</h2><span>${hint}</span></div><div class="grid">${list.map(tileHTML).join("")}</div>`
            : "";
        const frequent = s.frequent.filter((p) => !p.favorite);
        let html = section("Αγαπημένα", `${s.favorites.length}`, s.favorites)
            + section("Τα παίρνουμε συχνά", "από το ιστορικό", frequent.slice(0, 16))
            + section("Δικά μας προϊόντα", "εκτός καταλόγου", s.custom);
        if (!html) {
            html = `<div class="empty"><div class="big">⭐</div><h2>Τίποτα ακόμα</h2>
                    <p>Πάτα την καρδιά σε ένα προϊόν για να μπει στα αγαπημένα. Ό,τι τσεκάρετε στη λίστα μαζεύεται εδώ αυτόματα.</p></div>`;
        }
        el.innerHTML = html;
    }

    // ------------------------------------------------------------------ catalog view

    async function loadCategories() {
        if (!S.categories) {
            S.categories = await api("GET", "/api/categories");
            S.catMap = new Map(S.categories.map((c) => [c.slug, c]));
        }
        return S.categories;
    }

    async function renderCatalog() {
        S.catalog.rendered = true;
        const el = $("#catalog-content");
        const { cat } = S.catalog;
        $("#catalog-back").hidden = !cat;
        const cats = await loadCategories();
        if (!cat) {
            const total = cats.reduce((t, c) => t + c.count, 0);
            $("#catalog-title").textContent = "Κατάλογος";
            $("#catalog-subtitle").textContent = `${total} είδη σε ${cats.length} κατηγορίες`;
            el.innerHTML = `<div class="cat-grid">${cats.filter((c) => c.count).map((c) => `
                <button class="cat" data-cat="${c.slug}" style="background-image:url('${c.image || ""}')">
                    <span>${esc(c.name)}<small>${c.count} είδη</small></span>
                </button>`).join("")}</div>`;
            return;
        }
        const c = S.catMap.get(cat);
        $("#catalog-title").textContent = c.name;
        $("#catalog-subtitle").textContent = "Πάτα τη φωτογραφία για να μπει στη λίστα";
        el.innerHTML = `<div class="spinner"></div>`;
        const r = await api("GET", `/api/products?${new URLSearchParams({ cat, limit: 200 })}`);
        if (S.catalog.cat !== cat) return;
        el.innerHTML = `<div class="grid">${remember(r.items).map(tileHTML).join("")}</div>`;
    }

    $("#catalog-content").addEventListener("click", (e) => {
        const b = e.target.closest("[data-cat]");
        if (!b) return;
        const y = window.scrollY;
        S.catalog.cat = b.dataset.cat;
        pushLayer(async () => {
            S.catalog.cat = null;
            await renderCatalog();
            window.scrollTo(0, y);
        });
        renderCatalog();
        window.scrollTo(0, 0);
    });
    function catalogBack() { popLayer(); }
    $("#catalog-back").addEventListener("click", catalogBack);

    // ------------------------------------------------------------------ search

    const searchEl = $("#search");
    const input = $("#search-input");

    function openSearch() {
        searchEl.hidden = false;
        document.body.style.overflow = "hidden";
        input.value = "";
        S.search.q = "";
        renderSearch();
        input.focus();
        pushLayer(() => {
            searchEl.hidden = true;
            document.body.style.overflow = "";
            input.blur();
        });
    }
    for (const b of $$("[data-open-search]")) b.addEventListener("click", openSearch);
    $("#search-close").addEventListener("click", popLayer);
    $("#search-clear").addEventListener("click", () => { input.value = ""; onSearchInput(); input.focus(); });

    let searchTimer = null;
    function onSearchInput() {
        $("#search-clear").hidden = !input.value;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { S.search.q = input.value.trim(); renderSearch(); }, 160);
    }
    input.addEventListener("input", onSearchInput);
    input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            const q = input.value.trim();
            if (q) addCustom(q);
        }
    });

    async function addCustom(name) {
        vibrate();
        input.value = "";
        $("#search-clear").hidden = true;
        S.search.q = "";
        S.suggestions = null;
        await mutate("POST", "/api/items", { name });
        toast(`Προστέθηκε: ${name}`);
        renderSearch();
        input.focus();
    }

    async function renderSearch() {
        const el = $("#search-content");
        const q = S.search.q;
        const seq = ++S.search.seq;
        if (!q) {
            const s = await loadSuggestions();
            if (seq !== S.search.seq) return;
            const picks = dedupe([...s.favorites, ...s.frequent, ...s.recent]).slice(0, 18);
            el.innerHTML = picks.length
                ? `<div class="section-head"><h2>Γρήγορη προσθήκη</h2><span>αγαπημένα & συχνά</span></div>
                   <div class="grid">${picks.map(tileHTML).join("")}</div>`
                : `<div class="empty"><div class="big">🔎</div><h2>Τι χρειάζεστε;</h2>
                   <p>Γράψε στα ελληνικά ή greeklish (π.χ. «gala»). Αν δεν υπάρχει, πάτα Enter και μπαίνει όπως το έγραψες.</p></div>`;
            return;
        }
        const custom = `
            <button class="custom-add" data-custom>
                <span class="plus">${icon("plus")}</span>
                <span>Προσθήκη «${esc(q)}»<small>ως δικό μας προϊόν (ή πάτα Enter)</small></span>
            </button>`;
        if (!el.querySelector(".grid")) el.innerHTML = custom + `<div class="spinner"></div>`;
        const r = await api("GET", `/api/products?${new URLSearchParams({ q, limit: 60 })}`);
        if (seq !== S.search.seq) return;
        el.innerHTML = custom + (r.items.length
            ? `<div class="grid">${remember(r.items).map(tileHTML).join("")}</div>`
            : `<div class="empty"><p>Δεν βρέθηκε κάτι στον κατάλογο για «${esc(q)}».</p></div>`);
    }
    $("#search-content").addEventListener("click", (e) => {
        if (e.target.closest("[data-custom]")) addCustom(S.search.q || input.value.trim());
    });

    // ------------------------------------------------------------------ sheets

    const sheet = $("#sheet"), scrim = $("#scrim");
    let sheetOpen = false;

    function openSheet(html, onMount) {
        S.sheetSync = null;
        $("#sheet-body").innerHTML = html;
        sheet.hidden = scrim.hidden = false;
        if (!sheetOpen) {
            sheetOpen = true;
            pushLayer(() => { sheetOpen = false; S.sheetSync = null; sheet.hidden = scrim.hidden = true; });
        }
        onMount && onMount($("#sheet-body"));
    }
    const closeSheet = () => {
        S.sheetSync = null;
        if (!sheetOpen) return;
        sheetOpen = false;           // set now: popstate arrives async, don't go back twice
        popLayer();
    };
    scrim.addEventListener("click", closeSheet);

    // drag the sheet down to close
    (() => {
        let y0 = null;
        sheet.addEventListener("touchstart", (e) => {
            if (e.target.closest(".checklist-list")?.scrollTop > 0) return;
            if (e.target.closest("textarea")) return;
            if (sheet.scrollTop <= 0) y0 = e.touches[0].clientY;
        }, { passive: true });
        sheet.addEventListener("touchmove", (e) => {
            if (y0 == null) return;
            const dy = e.touches[0].clientY - y0;
            if (dy > 0) sheet.style.transform = `translateY(${dy}px)`;
        }, { passive: true });
        sheet.addEventListener("touchend", (e) => {
            if (y0 == null) return;
            const dy = e.changedTouches[0].clientY - y0;
            y0 = null;
            sheet.style.transform = "";
            if (dy > 100) closeSheet();
        });
    })();

    function categoryOptions(selected) {
        return `<option value="">Άλλα</option>` + (S.categories || []).map((c) =>
            `<option value="${c.slug}" ${c.slug === selected ? "selected" : ""}>${esc(c.name)}</option>`).join("");
    }

    async function openItemSheet(it) {
        if (it.id < 0) return;
        await loadCategories().catch(() => {});
        const p = it.product_id ? S.products.get(it.product_id) : null;
        let qty = it.qty;
        openSheet(`
            <div class="sheet-head">
                ${thumbHTML(it)}
                <div>
                    <h2>${esc(it.name)}</h2>
                    <div class="muted">${esc(it.custom ? "Δικό μας" : it.category_name)}</div>
                </div>
            </div>
            <div class="big-stepper">
                <button data-q="-1" aria-label="Λιγότερο">${icon("minus")}</button>
                <output id="sq">${qtyFmt(qty)}</output>
                <button data-q="1" aria-label="Περισσότερο">${icon("plus")}</button>
            </div>
            <label class="field"><span>Σημείωση</span>
                <textarea id="s-note" rows="2" placeholder="π.χ. το light, 2 κιλά, όχι πολύ ώριμες" maxlength="300" enterkeyhint="done">${esc(it.note)}</textarea>
            </label>
            ${it.custom && it.product_id ? `
                <label class="field"><span>Όνομα</span><input id="s-name" value="${esc(it.name)}" maxlength="120"></label>
                <label class="field"><span>Διάδρομος / κατηγορία</span><select id="s-cat">${categoryOptions(it.category)}</select></label>` : ""}
            <div class="actions">
                <div class="btn-row">
                    <button class="btn" id="s-fav">${icon("heart")}<span>${it.favorite ? "Αγαπημένο ✓" : "Αγαπημένο"}</span></button>
                    <button class="btn" id="s-toggle">${icon("check")}${it.checked ? "Ξε-τσεκάρισμα" : "Το πήραμε"}</button>
                </div>
                <button class="btn danger" id="s-del">${icon("trash")}Αφαίρεση από τη λίστα</button>
            </div>`, (root) => {
            const out = $("#sq", root);
            let qtyTimer = null;
            for (const b of $$("[data-q]", root)) {
                b.addEventListener("click", () => {
                    qty = Math.max(1, qty + +b.dataset.q);
                    out.textContent = qtyFmt(qty);
                    vibrate();
                    clearTimeout(qtyTimer);
                    qtyTimer = setTimeout(async () => {
                        try { await mutate("PATCH", `/api/items/${it.id}`, { qty }); } finally { qtyTimer = null; }
                    }, 250);
                });
            }
            // Live: if the other phone changes this item while the sheet is open, follow it.
            S.sheetSync = () => {
                const fresh = S.items.find((i) => i.id === it.id);
                if (!fresh) return closeSheet();
                if (qtyTimer === null && fresh.qty !== qty) { qty = fresh.qty; out.textContent = qtyFmt(qty); }
                const noteEl = $("#s-note", root);
                if (document.activeElement !== noteEl && fresh.note !== noteEl.value) noteEl.value = it.note = fresh.note;
            };
            const note = $("#s-note", root);
            const saveNote = () => { if (note.value !== it.note) { it.note = note.value; mutate("PATCH", `/api/items/${it.id}`, { note: note.value }); } };
            note.addEventListener("change", saveNote);
            note.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); saveNote(); note.blur(); } });
            const name = $("#s-name", root), cat = $("#s-cat", root);
            const saveProduct = () => mutate("PATCH", `/api/products/${it.product_id}`, { name: name.value, category: cat.value });
            name?.addEventListener("change", saveProduct);
            cat?.addEventListener("change", saveProduct);
            $("#s-fav", root).addEventListener("click", async (e) => {
                it.favorite = !it.favorite;
                e.currentTarget.querySelector("span").textContent = it.favorite ? "Αγαπημένο ✓" : "Αγαπημένο";
                if (p) p.favorite = it.favorite;
                S.suggestions = null;
                vibrate();
                await mutate("POST", `/api/favorites/${it.product_id}`, { favorite: it.favorite });
            });
            $("#s-toggle", root)?.addEventListener("click", () => { closeSheet(); toggleItem(it); });
            $("#s-del", root).addEventListener("click", () => { closeSheet(); deleteItem(it); });
        });
    }

    function openProductSheet(p) {
        openSheet(`
            <div class="sheet-photo ${p.image ? "" : "soft"}">${photoHTML(p)}</div>
            <h2>${esc(p.name)}</h2>
            <div class="muted" style="margin-bottom:18px">
                ${esc(p.custom ? "Δικό μας" : S.catMap.get(p.category)?.name || "")}
                ${p.bought ? ` · το έχουμε πάρει ${plural(p.bought, "φορά", "φορές")}` : ""}
            </div>
            <div class="actions">
                <button class="btn primary" id="p-add">${icon("plus")}${openItemFor(p.id) ? "Ένα ακόμα" : "Στη λίστα"}</button>
                <div class="btn-row">
                    <button class="btn" id="p-fav">${icon("heart")}<span>${p.favorite ? "Αγαπημένο ✓" : "Αγαπημένο"}</span></button>
                    ${p.custom ? `<button class="btn danger" id="p-del">${icon("trash")}Διαγραφή</button>`
                               : `<button class="btn" id="p-close">${icon("x")}Κλείσιμο</button>`}
                </div>
            </div>`, (root) => {
            $("#p-add", root).addEventListener("click", () => { addProduct(p); closeSheet(); toast(`Στη λίστα: ${p.name}`); });
            $("#p-fav", root).addEventListener("click", (e) => {
                toggleFav(p);
                e.currentTarget.querySelector("span").textContent = p.favorite ? "Αγαπημένο ✓" : "Αγαπημένο";
            });
            $("#p-close", root)?.addEventListener("click", closeSheet);
            $("#p-del", root)?.addEventListener("click", async () => {
                closeSheet();
                await mutate("DELETE", `/api/products/${p.id}`);
                S.suggestions = null;
                if (S.view === "frequent") renderFrequent();
                toast("Το προϊόν διαγράφηκε");
            });
        });
    }

    // ------------------------------------------------------------------ settings

    function currentTheme() { return localStorage.getItem("theme") || "auto"; }
    function setTheme(t) {
        if (t === "auto") { localStorage.removeItem("theme"); delete document.documentElement.dataset.theme; }
        else { localStorage.setItem("theme", t); document.documentElement.dataset.theme = t; }
    }

    async function openSettings() {
        openSheet(`
            <h2 style="margin-bottom:16px">Ρυθμίσεις</h2>
            <div class="settings-list">
                <div class="settings-item">
                    ${icon("moon")}
                    <div class="grow">Εμφάνιση</div>
                    <div class="seg" id="theme-seg">
                        ${[["auto", "Αυτόματο"], ["light", "Φωτεινό"], ["dark", "Σκούρο"]].map(([v, l]) =>
                            `<button data-theme-v="${v}" class="${currentTheme() === v ? "active" : ""}">${l}</button>`).join("")}
                    </div>
                </div>
                <button class="settings-item" id="clear-all" ${S.items.length ? "" : "disabled"}>
                    ${icon("trash")}<div class="grow">Άδειασμα λίστας<small>Αφαιρεί όλα τα προϊόντα (με αναίρεση)</small></div>
                </button>
            </div>
            <p class="muted" style="text-align:center;margin:18px 0 0;font-size:12px">Κράτα πατημένο ένα προϊόν για αγαπημένο ή διαγραφή.</p>
        `, (root) => {
            $("#theme-seg", root).addEventListener("click", (e) => {
                const b = e.target.closest("[data-theme-v]");
                if (!b) return;
                setTheme(b.dataset.themeV);
                for (const x of $$("[data-theme-v]", root)) x.classList.toggle("active", x === b);
            });
            $("#clear-all", root).addEventListener("click", async () => {
                const all = S.items.slice();
                closeSheet();
                S.items = [];
                renderList();
                refreshTiles();
                for (const it of all) await api("DELETE", `/api/items/${it.id}`);
                toast("Η λίστα άδειασε", "Αναίρεση", () => mutate("POST", "/api/items/restore", { items: all }));
            });
        });
    }
    for (const b of $$("[data-open-settings]")) b.addEventListener("click", openSettings);

    // ------------------------------------------------------------------ toast

    let toastTimer;
    function toast(text, actionLabel, action) {
        const t = $("#toast"), btn = $("#toast-action");
        $("#toast-text").textContent = text;
        btn.hidden = !actionLabel;
        btn.textContent = actionLabel || "";
        btn.onclick = () => { t.hidden = true; action && action(); };
        t.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { t.hidden = true; }, actionLabel ? 5000 : 2200);
    }

    // ------------------------------------------------------------------ boot

    loadCategories().catch(() => {});
    poll(true);
    startPolling();
})();
