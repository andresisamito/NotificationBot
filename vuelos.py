"""Alerta vuelos directos BCN <-> CPH (2 pers.) -> Telegram. Solo stdlib.
Avisa cuando cambia el precio total más barato de alguna de las fechas vigiladas."""
import html, json, os, re, sys, traceback, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta, date
from zoneinfo import ZoneInfo

ORIGIN, DEST, ADULTS = "BCN", "CPH", 2
TRIPS = [  # (ida, vuelta)
    ("2027-01-28", "2027-01-31"),
    ("2027-01-29", "2027-02-01"),
    ("2027-02-05", "2027-02-08"),
    ("2027-02-19", "2027-02-22"),
    ("2027-02-25", "2027-03-01"),
    ("2027-02-26", "2027-03-01"),
]
TARGET_TOTAL = 200       # presupuesto total para 2 personas
MIN_CHANGE = 2           # € de diferencia mínima para avisar
ACTOR = "scrape.badger~google-flights-scraper"
BUDGET_USD = 4.6         # mismo tope de ciclo que check.py (la cuenta de Apify es compartida)
DEFAULT_RUN_COST = 0.075  # 6 búsquedas x ~0,012 $; se recalcula con el coste real
MIN_INTERVAL_H, MAX_INTERVAL_H = 4, 24
STATE_FILE = "state_vuelos.json"
TZ = ZoneInfo("Europe/Madrid")
HEADER = "Vuelos directos BCN ⇄ CPH · 2 pers. · solo mochila"

APIFY = os.environ["APIFY_TOKEN"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHAT_ID"]
FORCE = os.environ.get("FORCE") == "true"
WEEKDAYS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"last_run": None, "seen": {}, "run_cost": DEFAULT_RUN_COST}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def telegram(text):
    data = urllib.parse.urlencode({
        "chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": "true"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage", data=data, timeout=30)


def notify_once(state, key, text):
    flags = state.setdefault("notified", {})
    if not flags.get(key):
        telegram(f"{HEADER}\n\n{text}")
        flags[key] = True
        save_state(state)


def clear_notice(state, key):
    state.setdefault("notified", {}).pop(key, None)


def apify_usage():
    with urllib.request.urlopen(f"https://api.apify.com/v2/users/me/limits?token={APIFY}", timeout=30) as r:
        d = json.load(r)["data"]
    end = datetime.fromisoformat(d["monthlyUsageCycle"]["endAt"].replace("Z", "+00:00"))
    return float(d["current"]["monthlyUsageUsd"]), end


def search(out, ret):
    inp = {"departure_id": ORIGIN, "arrival_id": DEST, "outbound_date": out, "return_date": ret,
           "trip_type": "round_trip", "adults": ADULTS, "travel_class": "economy",
           "stops": "nonstop", "currency": "EUR", "gl": "es", "hl": "es"}
    qs = urllib.parse.urlencode({"token": APIFY, "maxTotalChargeUsd": "0.05", "memory": "512", "timeout": "170"})
    req = urllib.request.Request(
        f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items?{qs}",
        data=json.dumps(inp).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def walk(obj, path=""):
    """Recorre el JSON devolviendo (ruta, clave, valor) de cada hoja."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, path.rsplit(".", 1)[-1], obj


AIRLINE_KEY = re.compile(r"airline|carrier|operat|marketing", re.I)
TIME_RE = re.compile(r"(?:T|\s|^)(\d{1,2}:\d{2})")


def airline_of(item):
    for path, key, v in walk(item):
        if isinstance(v, str) and v and AIRLINE_KEY.search(path) and not re.search(r"logo|url|code|http", path + v, re.I):
            return v.split(" · ")[0].strip()
    return "?"


def dep_of(item):
    """Hora de salida del primer tramo: primera hora en una ruta con 'depart'."""
    for path, key, v in walk(item):
        if re.search(r"depart", path, re.I):
            m = TIME_RE.search(str(v))
            if m:
                return m.group(1)
    return "?"


def parse(items):
    """Opciones directas, de la más barata a la más cara: [{price, airline, dep}]."""
    out = []
    for it in items or []:
        try:
            price = float(it["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if it.get("stops") not in (0, None):
            continue
        segs = it.get("flights") or []
        if len(segs) > 1:
            continue
        out.append({"price": round(price), "airline": airline_of(it), "dep": dep_of(it)})
    return sorted(out, key=lambda x: x["price"])


def label(out, ret):
    a, b = date.fromisoformat(out), date.fromisoformat(ret)
    return f"{WEEKDAYS[a.weekday()]} {a:%d/%m} – {WEEKDAYS[b.weekday()]} {b:%d/%m}"


def link(out, ret):
    q = f"Flights to {DEST} from {ORIGIN} on {out} through {ret} nonstop {ADULTS} adults"
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode({"q": q, "curr": "EUR", "hl": "es", "gl": "ES"})


def ryanair_link(out, ret):
    return "https://www.ryanair.com/es/es/trip/flights/select?" + urllib.parse.urlencode({
        "adults": ADULTS, "teens": 0, "children": 0, "infants": 0, "dateOut": out, "dateIn": ret,
        "isConnectedFlight": "false", "isReturn": "true", "discount": 0,
        "originIata": ORIGIN, "destinationIata": DEST})


def links(out, ret, airline):
    a = [f"<a href=\"{html.escape(link(out, ret))}\">Google Flights</a>"]
    if airline == "?" or "ryanair" in airline.lower():
        a.append(f"<a href=\"{html.escape(ryanair_link(out, ret))}\">Ryanair</a>")
    return " · ".join(a)


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(TZ).date()
    state = load_state()
    trips = [t for t in TRIPS if date.fromisoformat(t[0]) > today]
    if not trips:
        notify_once(state, "end", "Alerta finalizada: ya pasaron todas las fechas. "
                    "Puedes desactivar el workflow en GitHub → Actions.")
        print("Fuera de plazo."); return
    last_check = datetime.fromisoformat(max(t[0] for t in trips)).replace(tzinfo=TZ)

    run_cost = state.get("run_cost", DEFAULT_RUN_COST) * len(trips) / len(TRIPS)
    try:
        used, cycle_end = apify_usage()
    except urllib.error.HTTPError as e:
        notify_once(state, "apify_error", f"No puedo buscar: Apify respondió {e.code} al consultar el saldo. "
                    "Revisa el secreto APIFY_TOKEN. No volveré a avisar hasta que se arregle.")
        print(f"Error Apify {e.code}"); return
    clear_notice(state, "apify_error")
    remaining = BUDGET_USD - used
    if remaining < run_cost:
        notify_once(state, "budget", f"Sin búsquedas: presupuesto de Apify agotado ({used:.2f} $ de {BUDGET_USD:.2f} $). "
                    f"Se reanudan el {cycle_end.astimezone(TZ):%d/%m} con el nuevo ciclo.")
        print("Presupuesto agotado."); return
    clear_notice(state, "budget")
    horizon_h = max(1.0, (min(cycle_end, last_check) - now).total_seconds() / 3600)
    interval_h = min(MAX_INTERVAL_H, max(MIN_INTERVAL_H, horizon_h / (remaining / run_cost)))
    print(f"Gastado {used:.2f} $, quedan {remaining:.2f} $, coste/busqueda {run_cost:.3f} $ -> intervalo {interval_h:.1f} h")
    if state["last_run"] and not FORCE:
        if now - datetime.fromisoformat(state["last_run"]) < timedelta(hours=interval_h - 0.25):
            print("Aun no toca."); return

    seen, alerts, rows, errors, first_run = state["seen"], [], [], [], not state["seen"]
    for out, ret in trips:
        key = f"{out}_{ret}"
        try:
            raw = search(out, ret)
            if raw and not state.get("sample"):
                state["sample"] = json.dumps(raw[0], ensure_ascii=False)[:2000]
            opts = parse(raw)
        except Exception as e:  # noqa
            errors.append(f"{label(out, ret)}: {e}")
            print(f"Error {key}: {e}", file=sys.stderr)
            continue
        name = f"<b>{label(out, ret)}</b>"
        prev = seen.get(key)
        if not opts:
            rows.append((10**9, f"{name} · sin vuelos directos\n  {links(out, ret, '?')}"))
            if prev and prev.get("price") is not None:
                alerts.append((0, f"<b>Sin directos disponibles</b> (antes {prev['price']} €)\n{name}"))
            seen[key] = {"price": None}
            continue
        best = opts[0]
        price = best["price"]
        cheapest = " / ".join(f"{o['airline']} {o['dep']} {o['price']} €" for o in opts[:3])
        flag = " · DENTRO DEL PRESUPUESTO" if price <= TARGET_TOTAL else ""
        trend = ""
        if prev and prev.get("price") is not None and price != prev["price"]:
            trend = f" ({price - prev['price']:+d} € vs anterior)"
        rows.append((price, f"{name} · <b>{price} €</b>{trend}{flag}\n  {html.escape(cheapest)}\n  "
                            f"{links(out, ret, best['airline'])}"))
        detail = (f"{name}\n{html.escape(best['airline'])} sale {best['dep']} · total 2 pers. ida y vuelta\n"
                  f"{links(out, ret, best['airline'])}")
        if prev and prev.get("price") is not None and abs(price - prev["price"]) >= MIN_CHANGE:
            verb = "Bajó" if price < prev["price"] else "Subió"
            alerts.append((price, f"<b>{verb}: {prev['price']} € → {price} € ({price - prev['price']:+d} €)</b>{flag}\n{detail}"))
        elif prev and prev.get("price") is None:
            alerts.append((price, f"<b>Vuelven a haber directos: {price} €</b>{flag}\n{detail}"))
        elif prev is None and not first_run:
            alerts.append((price, f"<b>Nueva fecha vigilada: {price} €</b>{flag}\n{detail}"))
        seen[key] = {"price": price, "airline": best["airline"], "dep": best["dep"]}
    alerts = [a for _, a in sorted(alerts, key=lambda x: x[0])]
    lines = [r for _, r in sorted(rows, key=lambda x: x[0])]

    if len(errors) == len(trips):
        notify_once(state, "scrape_error", "La búsqueda en Google Flights falló (Apify):\n" + html.escape("\n".join(errors)[-1200:]))
        return
    clear_notice(state, "scrape_error")

    after = used
    try:
        after, _ = apify_usage()
        if after > used:
            per_full = (after - used) * len(TRIPS) / len(trips)
            state["run_cost"] = round(0.7 * state.get("run_cost", DEFAULT_RUN_COST) + 0.3 * per_full, 4)
    except Exception:  # noqa
        pass
    state["seen"], state["last_run"] = seen, now.isoformat()
    save_state(state)

    if not (alerts or first_run or FORCE):
        print("Sin cambios de precio; no aviso."); return
    parts = [f"{HEADER} · {now.astimezone(TZ):%d/%m %H:%M}"]
    if alerts:
        parts.append("\n\n".join(alerts))
    parts.append(("Precios actuales" if not first_run else "Precios de partida") +
                 " (total 2 pers., de menor a mayor):\n" + "\n".join(lines))
    if errors:
        parts.append("Fallaron: " + html.escape("; ".join(errors))[:500])
    nxt = now + timedelta(hours=interval_h)
    parts.append(f"Aviso si el precio sube o baja ≥{MIN_CHANGE} €. Próxima búsqueda: ~{nxt.astimezone(TZ):%d/%m %H:%M} · "
                 f"Apify: {after:.2f} $ de {BUDGET_USD:.2f} $")
    telegram("\n\n".join(parts))
    print(f"{len(alerts)} avisos.")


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
