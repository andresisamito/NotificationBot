"""Paso 1 del rediseño: prueba de acceso a las tiendas desde GitHub Actions. Solo stdlib.
Lee pocas páginas públicas, respeta robots.txt y guarda el resultado en state_parkas.json.
No envía Telegram ni usa Apify. La alerta anterior está en el historial (commit cf472a0)."""
import gzip, html, json, os, re, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser, zlib
from datetime import datetime, timezone

STATE_FILE = "state_parkas.json"
UA = "NotificationBot/2.0 (alerta personal de precios; pocas lecturas al dia)"
PAUSE_S = 3
FORCE = os.environ.get("FORCE") == "true"
STORES = {  # tienda: (listado, ficha)
    "Deporvillage": ("https://www.deporvillage.com/chaquetas-outdoor:columbia:hombre",
                     "https://www.deporvillage.com/chaqueta-con-capucha-columbia-tunnel-falls-ii-interchange"),
    "Barrabes": ("https://www.barrabes.com/chaquetas-impermeables-hombre/c-10",
                 "https://www.barrabes.com/columbia-inner-limits-insulated-jkt-phoenix/product-614485"),
    "Forum Sport": ("https://www.forumsport.com/es-es/montana-10004-c",
                    "https://www.forumsport.com/es-es/helly-hansen-chaquetas-hombre-dubliner-insulated-jacket-53117-1000467555-p"),
    "adidas": ("https://www.adidas.es/chaquetas_de_invierno-outlet",
               "https://www.adidas.es/parka-de-plumon-ligera-con-capucha-essentials-climawarm-3-stripes/JM4061.html"),
    "Carhartt": ("https://www.carhartt.com/es-es/c/colecciones/rain-defender/euc2000061",
                 "https://www.carhartt.com/es-es/p/chaqueta-active-jac-super-dux-con-forro-sherpa-y-corte-holgado/105001"),
    "The North Face": ("https://www.thenorthface.com/es-es/c/outlet/outlet-hombre-550274",
                       "https://www.thenorthface.com/es-es/p/hombre-211701/chaqueta-con-aislamiento-termico-dryvent-quest-para-hombre-NF0A8G0T"),
    "Nike": ("https://www.nike.com/es/w/hombre-chaquetas-y-chalecos-50r7yz5r810z8yq3kznik1",
             "https://www.nike.com/es/t/windrunner-parka-de-plumon-EOHrEQiX"),
}
PRICE = re.compile(r"(?:€\s?\d{2,3}(?:[.,]\d{2})?|\d{2,3}(?:[.,]\d{2})?\s?(?:€|&euro;))")
LD = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
WALL = re.compile(r"captcha|access denied|request was blocked|just a moment|verify you are human|unusual traffic", re.I)


def fetch(url, limit=6_000_000):
    """Devuelve (código, url final, texto, error)."""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "es-ES,es;q=0.9",
        "Accept-Encoding": "gzip, deflate"})
    try:
        r = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        r = e
    except Exception as e:  # noqa
        return None, url, "", f"{type(e).__name__}: {e}"[:200]
    try:
        raw, enc = r.read(limit), (r.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw)
        return r.getcode(), r.geturl(), raw.decode("utf-8", "replace"), None
    except Exception as e:  # noqa
        return r.getcode(), url, "", f"{type(e).__name__}: {e}"[:200]


def robots_for(url):
    p = urllib.parse.urlsplit(url)
    code, _, text, _ = fetch(f"{p.scheme}://{p.netloc}/robots.txt", 1_000_000)
    rp = urllib.robotparser.RobotFileParser()
    if code == 200 and "<html" not in text[:500].lower():
        rp.parse(text.splitlines())
    elif code is not None and 400 <= code < 500 or code == 200:
        rp.parse([])            # sin reglas publicadas
    else:
        return code, None       # caído: no se lee nada
    return code, rp


def ld_products(text):
    """Bloques JSON-LD que contienen un producto o un listado."""
    types, sample = set(), None
    for block in LD.findall(text):
        try:
            data = json.loads(html.unescape(block.strip()) if "&quot;" in block else block.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                t = o.get("@type")
                for x in (t if isinstance(t, list) else [t]):
                    if x:
                        types.add(str(x))
                if sample is None and t in ("Product", "ProductGroup"):
                    sample = json.dumps(o, ensure_ascii=False)[:1200]
                stack += list(o.values())
            elif isinstance(o, list):
                stack += o
    return sorted(types), sample


def visible(text):
    text = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def probe(url, rp):
    if not rp.can_fetch("NotificationBot", url):
        return {"ok": False, "motivo": "robots.txt no lo permite"}
    t0 = time.time()
    code, final, text, err = fetch(url)
    vis = visible(text)
    prices = [m for m in PRICE.finditer(vis)]
    types, sample = ld_products(text)
    wall = bool(WALL.search(vis[:3000]))
    out = {"ok": code == 200 and bool(prices or sample) and not (wall and not prices),
           "codigo": code, "bytes": len(text), "seg": round(time.time() - t0, 1), "precios": len(prices),
           "jsonld": types[:12]}
    if err:
        out["error"] = err
    if final != url:
        out["redirige"] = final[:200]
    if not out["ok"]:
        out["motivo"] = ("muro anti-bots" if wall else f"respuesta {code}" if code != 200 else "sin precios en el HTML")
        out["texto"] = vis[:200]
        return out
    if sample:
        out["producto"] = sample
    if prices:
        i = prices[min(2, len(prices) - 1)].start()
        out["muestra"] = vis[max(0, i - 250):i + 150]
    links = dict.fromkeys(urllib.parse.urljoin(final, html.unescape(h)) for h in re.findall(r'href="([^"#]+)"', text)
                          if re.search(r"chaqueta|parka|abrigo|jacket|/t/", h, re.I))
    out["enlaces"] = [x[:180] for x in links][:12]
    return out


def main():
    try:
        with open(STATE_FILE) as f:
            prev = json.load(f)
    except (FileNotFoundError, ValueError):
        prev = {}
    if prev.get("prueba_acceso") and not FORCE:
        print("La prueba ya se hizo. Usa 'Run workflow' para repetirla."); return
    res = {}
    for name, (listing, product) in STORES.items():
        code, rp = robots_for(listing)
        r = {"robots": code}
        for kind, url in (("listado", listing), ("ficha", product)):
            time.sleep(PAUSE_S)
            r[kind] = probe(url, rp) if rp else {"ok": False, "motivo": f"robots.txt no responde ({code})"}
        res[name] = r
        line = " | ".join(f"{k}: {'OK' if r[k]['ok'] else r[k].get('motivo')}" for k in ("listado", "ficha"))
        print(f"{name:15} {line}")
    good = [n for n, r in res.items() if r["listado"]["ok"] and r["ficha"]["ok"]]
    print(f"\nAcceso completo: {len(good)} de {len(STORES)}: {', '.join(good) or 'ninguna'}")
    with open(STATE_FILE, "w") as f:
        json.dump({"prueba_acceso": datetime.now(timezone.utc).isoformat(), "tiendas": res}, f,
                  ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
