"""Alerta parkas/chaquetas de invierno (hombre) para Copenhague y Malmö -> Telegram. Solo stdlib.
Busca en Google Shopping España vía Apify. Avisa de prendas nuevas en precio y de bajadas."""
import hashlib, html, json, os, re, sys, traceback, unicodedata, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

# --- Ajustes -----------------------------------------------------------------
BRANDS = {  # marca: (búsqueda, texto que debe aparecer en el título)
    "The North Face": ("The North Face parka invierno impermeable hombre", ["north face"]),
    "Columbia": ("Columbia parka invierno impermeable hombre", ["columbia"]),
    "Patagonia": ("Patagonia chaqueta aislada invierno hombre", ["patagonia"]),
    "Helly Hansen": ("Helly Hansen parka invierno impermeable hombre", ["helly hansen"]),
    "Adidas": ("Adidas Terrex parka invierno hombre", ["adidas"]),
    "Carhartt": ("Carhartt parka invierno hombre", ["carhartt"]),
}
TARGET = 100             # € presupuesto
MAX_PRICE = 130          # € hasta aquí avisa como "cerca del presupuesto"
MIN_PRICE = 35           # por debajo casi todo son accesorios o anuncios dudosos
MIN_DROP = 0.05          # bajada mínima para volver a avisar (5 %)
MAX_ALERTS = 10          # prendas por mensaje
INTERVAL_H = 9              # el cron corre cada 12 h; margen por retrasos de GitHub
LAST_CHECK = datetime(2027, 2, 28, 23, 59, tzinfo=timezone.utc)
ACTOR = "scrape.badger~google-shopping-scraper"
BUDGET_USD = 4.6         # mismo tope que check.py y vuelos.py (cuenta de Apify compartida)
RUN_COST = 0.03          # 6 páginas x 0,003 $ + resultados, con margen
FORGET_DAYS = 45
STATE_FILE = "state_parkas.json"
TZ = ZoneInfo("Europe/Madrid")
HEADER = "Parkas invierno · Copenhague/Malmö"

# --- Filtros sobre el título (sin tildes, en minúsculas) ----------------------
WARM = re.compile(r"\b(parkas?|plumas|plumon|plumifer\w*|down|puffer|acolchad\w*|insulated|aislad\w*|aislante|"
                  r"primaloft|thermoball|omni-?heat|nano puff|thermal|termic\w*|invierno|winter|sherpa|3 ?en ?1|3 ?in ?1|"
                  r"interchange|triclimate|insulator|padded|mcmurdo|nuptse)\b")
DRY = re.compile(r"\b(impermeable|waterproof|gore-?tex|dryvent|omni-?tech|helly ?tech|h2no|futurelight|rain\.?rdy|"
                 r"rain defender|storm defender|wp)\b")
GARMENT = re.compile(r"\b(parkas?|chaquetas?|jackets?|abrigos?|coats?|anoraks?|plumifer\w*|plumas|hoody|hoodie|"
                     r"mcmurdo|nuptse)\b")
EXCLUDE = re.compile(r"\b(mujer|mujeres|women'?s?|woman|wmns|dama|femme|damen|nin[oa]s?|kids?|junior|jr|juvenil|infantil|"
                     r"bebe|baby|boys?|girls?|youth|toddler|teen|chalecos?|vests?|gilet|pantalon\w*|pants?|botas?|boots?|"
                     r"zapat\w*|guantes?|gloves?|gorr[oa]s?|beanie|mochila|calcetin\w*|sudadera|sweatshirt|camiseta|"
                     r"perro|usad[oa]s?|segunda mano|used|pre-?owned|vintage|refurbished|reacondicionad\w*)\b")
SECOND_HAND = re.compile(r"vinted|ebay|wallapop|etsy|depop|vestiaire|grailed|milanuncios|todocoleccion|aliexpress|"
                         r"temu|shein|dhgate|joom|wish\b", re.I)

APIFY = os.environ.get("APIFY_TOKEN", "")
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
FORCE = os.environ.get("FORCE") == "true"


def norm(s):
    s = unicodedata.normalize("NFD", str(s or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn")).strip()


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"last_run": None, "seen": {}}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def telegram(text):
    data = urllib.parse.urlencode({
        "chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=data, timeout=30)


def send_blocks(blocks):
    """Agrupa bloques sin pasar el límite de 4096 caracteres de Telegram."""
    msg = ""
    for b in blocks:
        if msg and len(msg) + len(b) + 2 > 3900:
            telegram(msg)
            msg = ""
        msg = f"{msg}\n\n{b}" if msg else b
    if msg:
        telegram(msg)


def notify_once(state, key, text):
    flags = state.setdefault("notified", {})
    if not flags.get(key):
        telegram(f"{HEADER}\n\n{text}")
        flags[key] = True
        save_state(state)


def clear_notice(state, key):
    state.setdefault("notified", {}).pop(key, None)


def apify(url, body=None, timeout=60):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {APIFY}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def apify_usage():
    d = apify("https://api.apify.com/v2/users/me/limits")["data"]
    end = datetime.fromisoformat(d["monthlyUsageCycle"]["endAt"].replace("Z", "+00:00"))
    return float(d["current"]["monthlyUsageUsd"]), end


def search(query):
    qs = urllib.parse.urlencode({"maxTotalChargeUsd": "0.05", "memory": "512", "timeout": "170"})
    return apify(f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items?{qs}",
                 {"q": query, "gl": "es", "hl": "es", "max_pages": 1,
                  "min_price": MIN_PRICE, "max_price": MAX_PRICE}, timeout=180)


def number(v):
    """Precio como número: acepta 99.95, '1.299,95 €' o {'extracted': 99.95, 'value': ...}."""
    if isinstance(v, dict):
        got = number(v.get("extracted"))
        return got if got is not None else number(v.get("value"))
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"\d[\d.,]*", str(v))
    if not m:
        return None
    s = m.group(0).rstrip(".,")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse(item, brand):
    """Devuelve la prenda si encaja con los filtros; si no, None."""
    title, merchant = str(item.get("title") or ""), str(item.get("merchant") or "?")
    t, price = norm(title), number(item.get("price"))
    cur = item["price"].get("currency") if isinstance(item.get("price"), dict) else None
    if price is None or not MIN_PRICE <= price <= MAX_PRICE or (cur and cur not in ("EUR", "€")):
        return None
    if not any(b in t for b in BRANDS[brand][1]) or EXCLUDE.search(t) or SECOND_HAND.search(merchant):
        return None
    if not GARMENT.search(t) or not WARM.search(t):
        return None
    old = next((n for k in ("old_price", "original_price", "oldPrice", "originalPrice")
                if (n := number(item.get(k))) and n > price), None)
    link = str(item.get("link") or "")
    if link.startswith("/"):
        link = "https://www.google.com" + link
    if not link.startswith("http"):
        link = "https://www.google.com/search?" + urllib.parse.urlencode(
            {"q": f"{title} {merchant}", "udm": "28", "gl": "es", "hl": "es"})
    key = hashlib.sha1(f"{t}|{norm(merchant)}".encode()).hexdigest()[:16]
    return {"key": key, "brand": brand, "title": title, "merchant": merchant, "price": round(price, 2),
            "old": old, "link": link, "dry": bool(DRY.search(t)), "parka": "parka" in t}


def rank(p):
    """Primero dentro del presupuesto; luego impermeable, parka, y lo más barato."""
    return (p["price"] > TARGET, not p["dry"], not p["parka"], p["price"])


def euros(v):
    return f"{v:.2f}".replace(".", ",").replace(",00", "") + " €"


def block(p, reason):
    tags = [x for x, ok in (("parka", p["parka"]), ("impermeable", p["dry"])) if ok] or ["impermeabilidad sin confirmar"]
    off = f" (antes {euros(p['old'])}, -{round(100 * (1 - p['price'] / p['old']))} %)" if p["old"] else ""
    near = "" if p["price"] <= TARGET else " · cerca del presupuesto"
    return (f"<b>{html.escape(reason)} · {euros(p['price'])}</b>{off}{near}\n"
            f"<a href=\"{html.escape(p['link'])}\">{html.escape(p['title'][:140])}</a>\n"
            f"{html.escape(p['merchant'])} · {', '.join(tags)}")


def main():
    now = datetime.now(timezone.utc)
    state = load_state()
    if now > LAST_CHECK:
        notify_once(state, "end", "Alerta finalizada (plazo hasta el 28/02). Puedes desactivar el workflow en GitHub → Actions.")
        print("Fuera de plazo."); return
    if state["last_run"] and not FORCE:
        if now - datetime.fromisoformat(state["last_run"]) < timedelta(hours=INTERVAL_H - 0.5):
            print("Aún no toca."); return
    try:
        used, cycle_end = apify_usage()
    except urllib.error.HTTPError as e:
        notify_once(state, "apify_error", f"No puedo buscar: Apify respondió {e.code} al consultar el saldo. "
                    "Revisa el secreto APIFY_TOKEN. No volveré a avisar hasta que se arregle.")
        print(f"Error Apify {e.code}"); return
    clear_notice(state, "apify_error")
    if BUDGET_USD - used < RUN_COST:
        notify_once(state, "budget", f"Sin búsquedas: presupuesto de Apify agotado ({used:.2f} $ de {BUDGET_USD:.2f} $). "
                    f"Se reanudan el {cycle_end.astimezone(TZ):%d/%m}.")
        print("Presupuesto agotado."); return
    clear_notice(state, "budget")

    found, errors, total = {}, [], 0
    for brand, (query, _) in BRANDS.items():
        try:
            items = search(query)
        except Exception as e:  # noqa
            errors.append(f"{brand}: {e}")
            print(f"Error {brand}: {e}", file=sys.stderr)
            continue
        total += len(items)
        if items and not state.get("sample"):
            state["sample"] = json.dumps(items[0], ensure_ascii=False)[:1500]
        ok = [p for p in (parse(i, brand) for i in items if isinstance(i, dict)) if p]
        print(f"{brand}: {len(items)} resultados, {len(ok)} encajan")
        for p in ok:
            if p["key"] not in found or p["price"] < found[p["key"]]["price"]:
                found[p["key"]] = p
    if not total:
        notify_once(state, "scrape_error", "La búsqueda en Google Shopping no devolvió nada:\n" +
                    html.escape("\n".join(errors)[-1200:] or "0 resultados en todas las marcas"))
        state["last_run"] = now.isoformat()
        save_state(state)
        return
    clear_notice(state, "scrape_error")

    seen, alerts = state["seen"], []
    for p in sorted(found.values(), key=rank):
        prev = seen.get(p["key"])
        if prev is None:
            alerts.append((p, "Nueva"))
        elif p["price"] <= prev["price"] * (1 - MIN_DROP):
            alerts.append((p, f"Bajó de {euros(prev['price'])}"))

    if alerts or FORCE:
        blocks = [f"{HEADER} · {now.astimezone(TZ):%d/%m %H:%M}"]
        if alerts:
            blocks += [block(p, r) for p, r in alerts[:MAX_ALERTS]]
            if len(alerts) > MAX_ALERTS:
                blocks.append(f"Y {len(alerts) - MAX_ALERTS} más con peor encaje o precio.")
        elif found:
            blocks.append("Sin novedades. Lo mejor ahora mismo:")
            blocks += [block(p, p["brand"]) for p in sorted(found.values(), key=rank)[:5]]
        else:
            blocks.append(f"Nada encaja con los filtros ({total} resultados revisados).")
        if errors:
            blocks.append("Fallaron: " + html.escape("; ".join(errors))[:400])
        blocks.append(f"Hombre · nuevo · hasta {MAX_PRICE} €. Confirma talla, abrigo y tienda antes de comprar.")
        send_blocks(blocks)

    # Se guarda la referencia más alta desde el último aviso, para detectar bajadas graduales.
    alerted = {p["key"] for p, _ in alerts}
    for k, p in found.items():
        ref = p["price"] if k in alerted or k not in seen else max(p["price"], seen[k]["price"])
        seen[k] = {"price": ref, "title": p["title"][:80], "last": now.date().isoformat()}
    limit = (now - timedelta(days=FORGET_DAYS)).date().isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v["last"] >= limit}
    state["last_run"] = now.isoformat()
    save_state(state)
    print(f"{total} resultados, {len(found)} encajan, {len(alerts)} avisos.")


def run():
    try:
        main()
    except Exception:
        err = traceback.format_exc()[-1500:]
        try:
            telegram(f"{HEADER}\n\nError en la alerta:\n<pre>{html.escape(err)}</pre>")
        finally:
            raise


if __name__ == "__main__":
    run()
