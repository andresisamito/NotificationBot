"""Paso 2 del rediseño: lee Barrabes, Forum Sport y Nike, filtra, puntúa y guarda el top 10. Solo stdlib.
Además prueba el acceso a tiendas nuevas. No envía Telegram ni usa Apify: el resultado queda en state_parkas.json.
Respeta robots.txt, se identifica como bot y no insiste donde lo bloquean."""
import gzip, html, json, os, re, time, unicodedata, urllib.error, urllib.parse, urllib.request, zlib
from collections import Counter
from datetime import datetime, timezone

STATE_FILE = "state_parkas.json"
UA = "NotificationBot/2.0 (alerta personal de precios; pocas lecturas al dia)"
BOT = "notificationbot"
FORCE = os.environ.get("FORCE") == "true"
PAUSE_S, MAX_SECONDS = 3, 18 * 60

# Reglas acordadas
MIN_PRICE, MAX_PRICE, MIN_DISCOUNT = 60, 130, 30
SIZE, TOP, MAX_PER_BRAND = "M", 10, 5
MIN_COLD = 0.4                       # sin abrigo no entra
WEIGHTS = {"precio": .30, "descuento": .25, "frio": .20, "agua": .15, "capucha": .10}
BRANDS = {"The North Face": r"the north face|\btnf\b", "Columbia": r"\bcolumbia\b", "Helly Hansen": r"helly hansen",
          "adidas": r"\badidas\b", "Carhartt": r"\bcarhartt\b", "Nike": r"\bnike\b"}

FORUM = "https://www.forumsport.com/es-es/montana/ropa-montana/ropa-montana-hombre/chaquetas-montana-hombre/"
SHOPS = {
    "Barrabes": {
        "listados": [f"https://www.barrabes.com/{x}" for x in (
            "chaquetas-fibra-hombre/c-13", "chaquetas-pluma-hombre/c-12", "chaquetas-esqui-hombre/c-1393",
            "chaquetas-impermeables-hombre/c-10", "chaquetas-montana-hombre/c-9")],
        "ficha": r"(?:https://www\.barrabes\.com)?/[\w%.\-]+/product-\d+", "max": 30},
    "Forum Sport": {
        "listados": [FORUM + c + p for c in ("chaqueta-impermeable-hombre-40334-c", "chaqueta-outdoor-hombre-40332-c")
                     for p in ("", "?page=2", "?page=3")],
        "ficha": r"(?:https://www\.forumsport\.com)?/es-es/[\w%.\-]+-\d{6,}-p(?![\w\-])", "max": 45,
        "antes": True},              # aún no sé si el precio va antes o después del enlace: mira ambos lados
    "Nike": {
        "listados": ["https://www.nike.com/es/w/hombre-ofertas-chaquetas-y-chalecos-3yaepz50r7yznik1"],
        "ficha": r"(?:https://www\.nike\.com)?/es/t/[\w%.\-]+/[A-Z0-9]{6}-\d{3}", "max": 12, "marca": "Nike"},
}
PROBES = {  # tienda: (listado, ficha o patrón para tomarla del listado)
    "Hardloop": ("https://www.hardloop.es/productos/2326-columbia-rabejas",
                 "https://www.hardloop.es/producto/118101-columbia-puffecttm-iv-hooded-jacket-chaqueta-de-fibra-sintetica-hombre"),
    "Atmosfera Sport": ("https://www.atmosferasport.es/chaqueta-the-north-face-outlet-hombre-3211",
                        "https://www.atmosferasport.es/the-north-face/chaqueta-de-esqui-the-north-face-descendant-azul-hombre-177592.html"),
    "Trekkinn": ("https://www.tradeinn.com/trekkinn/en/columbia/347/m",
                 "https://www.tradeinn.com/trekkinn/en/helly-hansen-banff-insulated-jacket/141144363/p"),
    "SportsShoes": ("https://www.sportsshoes.com/es-es/products/mens/clothing/jackets", r"/es-es/product/[^\"'?#\s]+"),
    "Blue Tomato": ("https://www.blue-tomato.com/es-ES/",
                    "https://www.blue-tomato.com/es-ES/product/Columbia-Point+Park+II+Insulated+Chaqueta-736888"),
    "Bergfreunde": ("https://www.bergfreunde.es/outlet/parkas/", r"https://www\.bergfreunde\.es/[a-z0-9\-]+-parka/"),
    "Alltricks": ("https://www.alltricks.es/C-2112649-liquidacion-chaquetones-y-parkas", r"/F-\d+[^\"'?#\s]+"),
}

NOT_WANTED = re.compile(
    r"\b(mujer|women|woman|wmns|dama|nin[oa]s?|kids?|junior|juvenil|infantil|chalecos?|vests?|gilet|pantalon\w*|pants?|"
    r"botas?|zapat\w*|guantes?|softshell|forro polar|fleece|futurefleece|polar|sudadera|camiseta|chandal|futbol|golf|"
    r"cortavientos|poncho|segunda mano|usad[oa])\b")
NOISE = re.compile(r"\b(?:no (?:es |son )?(?:impermeable|waterproof)|(?:sin|no) (?:aislamiento|aislad\w+|relleno)|"
                   r"(?:cremalleras?|bolsillos?|costuras?) impermeables?|"
                   r"(?:alternativa|similar|equivalente|parecid[oa]) (?:al?|a la) (?:plumon|plumas?)|"
                   r"(?:sin|compatible con|para) (?:la )?capucha)\b")
DOWN = re.compile(r"\b(plumon|plumas?|plumifer\w*|down|goose)\b")
SYNTH = re.compile(r"\b(insulat\w*|insulad\w*|aislamiento|aislante|aislad[oa]|primaloft|thermoball|thermarator|sherpa|"
                   r"borreg\w*|3 ?(?:en|in) ?1|interchange|triclimate|acolchad\w*|guatead\w*|padded|puffer|puffect|"
                   r"rellen[oa]|fibra sintetica|synthetic|therma ?fit|climawarm|omni heat infinity|parka termica)\b")
LINED = re.compile(r"\b(forro (?:interior )?(?:de )?(?:polar|fleece)|omni heat|windwall)\b")
WATERPROOF = re.compile(r"\b(impermeable|waterproof|gore ?tex|dryvent|omni ?tech|helly ?tech|futurelight|outdry|"
                        r"storm ?fit adv|rain ?rdy|drypeak|1[05][ .]?000 ?mm)\b")
REPELLENT = re.compile(r"\b(repelentes?|hidrorrepelente|resistentes? al agua|water ?(?:repellent|resistant)|hidrofug\w*|"
                       r"dwr|omni ?shield|rain defender|semi ?impermeable|repel)\b")
HOOD = re.compile(r"\b(capucha|hood|hooded|hoody|hoodie|hdd|hd)\b")
FILLER = set("""chaqueta parka abrigo anorak jacket jkt coat hombre men mens man m de para con y la el the new insulated ins
impermeable insulada outdoor montana esqui hooded hoody hoodie hood hdd hd capucha columbia nike adidas carhartt helly
hansen north face terrex tnf""".split())

NUM = r"(\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d{1,4}(?:[.,]\d{2})?)"
PRICE = re.compile(rf"(?:€\s?{NUM}|{NUM}\s?(?:€|EUR\b))")
LD = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
WALL = re.compile(r"captcha|access denied|request was blocked|just a moment|one moment, please|verify you are human|"
                  r"unusual traffic|verificaci[oó]n de seguridad", re.I)
SIZES = re.compile(r"(?<![\w'’.])(?:XXS|XS|S|M|L|XL|XXL|XXXL|[2-5]XL)(?![\w'’.])")


# ---------- Lectura ----------
def fetch(url, limit=8_000_000):
    """Devuelve (código, url final, texto, error)."""
    req = urllib.request.Request(urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]"), headers={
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
            raw = zlib.decompressobj(31).decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw)
        return r.getcode(), r.geturl(), raw.decode("utf-8", "replace"), None
    except Exception as e:  # noqa
        return r.getcode(), url, "", f"{type(e).__name__}: {e}"[:200]


class Robots:
    """robots.txt con comodines (* y $); gana la regla más larga, y Allow en caso de empate."""

    def __init__(self, text=""):
        groups, agents, rules = [], [], None
        for line in text.splitlines():
            key, _, val = line.split("#", 1)[0].partition(":")
            key, val = key.strip().lower(), val.strip()
            if key == "user-agent":
                if rules is not None or not agents:
                    agents, rules = [], None
                    groups.append((agents, []))
                agents.append(val.lower())
            elif key in ("allow", "disallow") and groups:
                rules = groups[-1][1]
                if val:
                    rx = re.escape(val).replace(r"\*", ".*")
                    rules.append((len(val), key == "allow", re.compile(rx[:-2] + "$" if rx.endswith(r"\$") else rx)))
        mine = [r for a, r in groups if any(x != "*" and x and x in BOT for x in a)]
        self.rules = [x for r in (mine or [r for a, r in groups if "*" in a]) for x in r]

    def ok(self, url):
        p = urllib.parse.urlsplit(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        hits = [(n, allow) for n, allow, rx in self.rules if rx.match(path)]
        return max(hits)[1] if hits else True


def robots_for(url):
    p = urllib.parse.urlsplit(url)
    code, _, text, _ = fetch(f"{p.scheme}://{p.netloc}/robots.txt", 1_000_000)
    if code == 200 and "<html" not in text[:500].lower():
        return code, Robots(text)
    if code == 200 or code and 400 <= code < 500:
        return code, Robots()       # sin reglas publicadas
    return code, None               # caído: no se lee nada


# ---------- Utilidades ----------
def norm(s):
    s = unicodedata.normalize("NFD", html.unescape(html.unescape(str(s or ""))).lower())
    return re.sub(r"[^a-z0-9.]+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn")).strip()


def number(s):
    s = str(s if s is not None else "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):
        s = s.replace(".", "")
    try:
        return float(s.replace(",", "."))
    except ValueError:
        return None


def visible(text):
    text = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def discount(price, old):
    return round((1 - price / old) * 100) if price and old and old > price else 0


def pairs(vis):
    """Parejas (precio, precio anterior) que aparecen juntas en el texto."""
    p = [(m.start(), m.end(), number(m.group(1) or m.group(2))) for m in PRICE.finditer(vis)]
    return [(min(a[2], b[2]), max(a[2], b[2])) for a, b in zip(p, p[1:])
            if b[0] - a[1] <= 60 and a[2] and b[2] and a[2] != b[2]]


def fits(price, old):
    return bool(price and MIN_PRICE <= price <= MAX_PRICE and discount(price, old) >= MIN_DISCOUNT)


def brand_of(text):
    t = norm(text)
    return next((b for b, rx in BRANDS.items() if re.search(rx, t)), None)


def traits(text):
    """(frío 0-1, agua 0-1, capucha) según nombre, enlace y descripción de la tienda."""
    raw = norm(text)
    t = NOISE.sub(" ", raw)
    cold = 1.0 if DOWN.search(t) else .8 if SYNTH.search(t) else .4 if LINED.search(t) else 0.0
    return cold, 1.0 if WATERPROOF.search(t) else .5 if REPELLENT.search(t) else 0.0, bool(HOOD.search(t))


def score(price, disc, cold, dry, hood):
    parts = {"precio": (MAX_PRICE - price) / (MAX_PRICE - MIN_PRICE), "descuento": min(1, (disc - 30) / 30),
             "frio": cold, "agua": dry, "capucha": float(hood)}
    return round(100 * sum(WEIGHTS[k] * max(0, v) for k, v in parts.items()), 1)


# ---------- Listados ----------
def listing_items(text, shop, base):
    """Fichas del listado con los precios que las rodean: (precio, antes, lado). La ficha confirma después."""
    text, hits = text.replace("\\/", "/"), []
    for m in re.finditer(shop["ficha"], text):
        url = urllib.parse.urljoin(base, m.group(0))
        if hits and hits[-1][2] == url:
            hits[-1][1] = m.end()
        else:
            hits.append([m.start(), m.end(), url])
    out = {}
    for i, (a, b, url) in enumerate(hits):
        prev_end = hits[i - 1][1] if i else max(0, a - 8000)
        next_start = hits[i + 1][0] if i + 1 < len(hits) else b + 15000
        inside, after = visible(text[a:b]), visible(text[b:min(next_start, b + 15000)])
        before = visible(text[max(prev_end, a - 8000):a]) if shop.get("antes") else ""
        it = out.setdefault(url, {"url": url, "pares": [], "tallas": []})
        it["pares"] += [(*p, side) for side, ps in (("dentro", pairs(inside)[:1]), ("despues", pairs(after)[:1]),
                                                    ("antes", pairs(before)[-1:])) for p in ps]
        for part in (inside, after):
            ps = list(PRICE.finditer(part))
            if ps and not it["tallas"]:
                lead = re.match(rf"\W*(?:(?:{SIZES.pattern})\W+)+", part[ps[min(1, len(ps) - 1)].end():] + " ")
                it["tallas"] = SIZES.findall(lead.group(0)) if lead else []
    return list(out.values())


# ---------- Fichas ----------
def ld_nodes(text):
    nodes = []
    for block in LD.findall(text):
        for s in (block.strip(), html.unescape(block.strip())):
            try:
                stack = [json.loads(s, strict=False)]
                break
            except ValueError:
                stack = []
        while stack:
            o = stack.pop(0)
            if isinstance(o, dict):
                nodes.append(o)
                stack += [v for v in o.values() if isinstance(v, (dict, list))]
            elif isinstance(o, list):
                stack += o
    return nodes


def kind(o, *names):
    t = o.get("@type")
    return any(x in names for x in (t if isinstance(t, list) else [t]))


def offers_of(o, size=None, code=None):
    """Aplana ofertas de Product / ProductGroup como (talla, precio, en stock, código)."""
    out = []
    if not isinstance(o, dict):
        return out
    s = o.get("size")
    s = s.get("name") if isinstance(s, dict) else s
    size = str(s).strip().upper() if isinstance(s, (str, int)) else size
    code = " ".join(str(o.get(k) or "") for k in ("sku", "mpn", "@id", "url")) + " " + (code or "")
    offers = o.get("offers") or []
    for f in offers if isinstance(offers, list) else [offers]:
        if isinstance(f, dict):
            inner = f.get("offers")
            if kind(f, "AggregateOffer") and inner:
                out += offers_of({"offers": inner}, size, code)
                continue
            spec = f.get("priceSpecification")
            spec = spec[0] if isinstance(spec, list) and spec else spec
            price = number(f.get("price") or f.get("lowPrice") or (spec.get("price") if isinstance(spec, dict) else None))
            av = str(f.get("availability") or "")
            out.append((size, price, not re.search(r"OutOfStock|SoldOut|Discontinued", av, re.I), code))
    variants = o.get("hasVariant") or []
    for v in variants if isinstance(variants, list) else [variants]:
        out += offers_of(v, size, code)
    return out


def size_status(text, offers, listed):
    """(sí / no / sin confirmar, de dónde sale)."""
    sized = {s: any(ok for z, _, ok, _ in offers if z == s) for s in {o[0] for o in offers if o[0]}}
    if sized and any(SIZES.fullmatch(s) for s in sized):
        return ("sí" if sized.get(SIZE) else "no"), "datos"
    found = []
    for m in re.finditer(rf'"(?:label|localizedLabel|size|sizeName|talla)"\s*:\s*"{SIZE}"[^{{}}]{{0,300}}', text):
        st = re.search(r'"(?:status|availability|inStock|available|hasStock)"\s*:\s*"?(\w+)', m.group(0))
        if st:
            found.append(st.group(1).lower() in ("active", "true", "instock", "available", "low"))
    if found:
        return ("sí" if any(found) else "no"), "json"
    if listed:
        return ("sí" if SIZE in listed else "no"), "listado"
    marks = []
    for m in re.finditer(rf"<(?!td|th)(\w+)\b[^>]*>\s*{SIZE}\s*</", text):
        near = re.split(r"</", text[max(0, m.start() - 200):m.start()])[-1] + m.group(0)
        marks.append(not re.search(r"disabled|agotad|out-?of|unavailable|no-?stock|sin-?stock|sold", near, re.I))
    return (("sí" if any(marks) else "no"), "html") if marks else ("sin confirmar", None)


def old_price(text, vis, price, hints):
    m = re.search(rf"precio inicial:?\s*{NUM}\s?€", vis, re.I)
    if m and number(m.group(1)) > price:
        return number(m.group(1))
    for m in re.finditer(r'"(?:fullPrice|initialPrice|listPrice|originalPrice|oldPrice)"\s*:\s*"?([\d.]+)', text):
        if price < (number(m.group(1)) or 0) < price * 6:
            return number(m.group(1))
    near = [o for p, o in pairs(vis) + [h[:2] for h in hints] if abs(p - price) < .02]
    return near[0] if near else None


def read_product(item, shop_name, shop, text):
    """Devuelve (oferta, None) o (None, motivo de descarte)."""
    url, nodes = item["url"], ld_nodes(text)
    main = next((n for n in nodes if kind(n, "ProductGroup")), None) or next((n for n in nodes if kind(n, "Product")), None)
    if not main:
        return None, "sin datos de producto"
    name = re.sub(r"\s+", " ", html.unescape(html.unescape(str(main.get("name") or "")))).strip()
    b = main.get("brand")
    slug = urllib.parse.unquote(urllib.parse.urlsplit(url).path).replace("-", " ")
    brand = shop.get("marca") or brand_of(b.get("name") if isinstance(b, dict) else b) or brand_of(f"{name} {slug}")
    if not brand:
        return None, "otra marca"
    if NOT_WANTED.search(norm(f"{name} {slug}")):
        return None, "otro tipo de prenda"
    offers = offers_of(main)
    code = url.rsplit("/", 1)[-1]
    offers = [o for o in offers if code in o[3]] or offers
    if offers and not any(o[2] for o in offers):
        return None, "agotado"
    live = [o for o in offers if o[2] and o[1]]
    price = min((o[1] for o in live if o[0] == SIZE), default=None) or min((o[1] for o in live), default=None)
    if not price:
        return None, "sin precio"
    vis = visible(text)
    old = old_price(text, vis, price, item["pares"])
    if not MIN_PRICE <= price <= MAX_PRICE:
        return None, f"precio {price:.0f} €"
    if discount(price, old) < MIN_DISCOUNT:
        return None, f"descuento {discount(price, old)} %"
    size, source = size_status(text, offers, item["tallas"])
    if size == "no":
        return None, "sin talla M"
    cold, dry, hood = traits(f"{name} {slug} {main.get('description') or ''}")
    if cold < MIN_COLD:
        return None, "sin abrigo"
    disc = discount(price, old)
    low = re.search(rf"menor (?:de los )?[úu]ltimos 30 d[ií]as:?\s*{NUM}\s?€", vis, re.I)
    return {"tienda": shop_name, "marca": brand, "nombre": name, "precio": price, "antes": old, "descuento": disc,
            "frio": cold, "agua": dry, "capucha": hood, "talla_m": size, "talla_fuente": source,
            "min_30_dias": number(low.group(1)) if low else None,
            "puntos": score(price, disc, cold, dry, hood), "url": url}, None


def read_shop(name, shop, deadline):
    code, rp = robots_for(shop["listados"][0])
    info = {"robots": code, "listados": [], "descartes": {}, "ejemplos": []}
    if not rp:
        info["error"] = "robots.txt no responde"
        return [], info
    items = {}
    for url in shop["listados"]:
        if not rp.ok(url):
            info["listados"].append({"url": url, "motivo": "robots.txt no lo permite"}); continue
        time.sleep(PAUSE_S)
        code, final, text, err = fetch(url)
        found = listing_items(text, shop, final) if code == 200 else []
        info["listados"].append({"url": url, "codigo": code, "fichas": len(found),
                                 "con_precios": sum(bool(i["pares"]) for i in found), **({"error": err} if err else {})})
        if found and "muestra" not in info:      # para afinar el lector si algo no cuadra
            i = text.replace("\\/", "/").find(urllib.parse.urlsplit(found[len(found) // 2]["url"]).path)
            info["muestra"] = re.sub(r"\s+", " ", text[max(0, i - 700):i + 1500])
        for it in found:
            cur = items.setdefault(it["url"], it)
            if cur is not it:
                cur["pares"] += it["pares"]
                cur["tallas"] = cur["tallas"] or it["tallas"]
    info["fichas_unicas"] = len(items)
    mine = []
    for it in items.values():
        slug = urllib.parse.unquote(urllib.parse.urlsplit(it["url"]).path).replace("-", " ")
        if (shop.get("marca") or brand_of(slug)) and not NOT_WANTED.search(norm(slug)):
            it["slug"] = slug
            mine.append(it)
    info["de_mis_marcas"] = len(mine)
    priced = any(i["pares"] for i in mine)
    cand = [i for i in mine if any(fits(*p[:2]) for p in i["pares"])] if priced else mine
    no_size = [i for i in cand if i["tallas"] and SIZE not in i["tallas"]]
    cand = [i for i in cand if i not in no_size]
    for i in cand:
        good = [p[:2] for p in i["pares"] if fits(*p[:2])]
        i["orden"] = max((score(p, discount(p, o), *traits(i["slug"])) for p, o in good), default=0)
    cand.sort(key=lambda i: -i["orden"])
    info["candidatas"], info["sin_talla_en_listado"] = len(cand), len(no_size)
    deals, why, sides = [], Counter(), Counter()
    for it in cand[:shop["max"]]:
        if time.time() > deadline:
            info["error"] = "se acabó el tiempo"; break
        if not rp.ok(it["url"]):
            why["robots.txt no lo permite"] += 1; continue
        time.sleep(PAUSE_S)
        code, _, text, err = fetch(it["url"])
        if code == 200 and "muestra_ficha" not in info:
            info["muestra_ficha"] = [json.dumps(n, ensure_ascii=False)[:3000] for n in ld_nodes(text)
                                     if kind(n, "Product", "ProductGroup")][:1]
        try:
            deal, reason = read_product(it, name, shop, text) if code == 200 else (None, f"respuesta {code or err}")
        except Exception as e:  # noqa: una ficha rara no detiene el resto
            deal, reason = None, f"error {type(e).__name__}: {e}"[:120]
        if deal:
            deals.append(deal)
            sides.update({s for p, _, s in it["pares"] if abs(p - deal["precio"]) < .02})
        else:
            why[reason.split()[0] + " fuera de rango" if reason.startswith(("precio", "descuento")) else reason] += 1
            info["ejemplos"].append([it["url"], reason])
    info["descartes"], info["validas"], info["lado_precio"] = dict(why), len(deals), dict(sides)
    info["ejemplos"] = info["ejemplos"][:25]
    return deals, info


# ---------- Selección ----------
def model_key(d):
    words = [w for w in norm(d["nombre"]).split() if w not in FILLER]
    return d["marca"], " ".join(words[:2]), d["frio"], d["agua"]


def pick(deals):
    """Mejor oferta por modelo; primero talla M confirmada; máximo 5 por marca."""
    order, seen, per_brand, out = sorted(deals, key=lambda d: (d["talla_m"] != "sí", -d["puntos"], d["precio"])), set(), Counter(), []
    for d in order:
        k = model_key(d)
        if k in seen:
            continue
        seen.add(k)
        if per_brand[d["marca"]] < MAX_PER_BRAND:
            per_brand[d["marca"]] += 1
            out.append(d)
    return out[:TOP], out[TOP:TOP + 15]


# ---------- Prueba de acceso a tiendas nuevas ----------
def probe(url, rp):
    if not rp.ok(url):
        return {"ok": False, "motivo": "robots.txt no lo permite", "url": url}, ""
    code, final, text, err = fetch(url)
    vis = visible(text)
    found, prods = pairs(vis), [n for n in ld_nodes(text) if kind(n, "Product", "ProductGroup")]
    wall = bool(WALL.search(vis[:3000])) and not found
    out = {"ok": code == 200 and bool(found or prods or PRICE.search(vis)) and not wall, "url": url, "codigo": code,
           "bytes": len(text), "parejas_precio": len(found), "fichas_jsonld": len(prods)}
    if err:
        out["error"] = err
    if not out["ok"]:
        out["motivo"] = "muro anti-bots" if wall else f"respuesta {code}" if code != 200 else "sin precios en el HTML"
        out["texto"] = vis[:200]
        return out, text
    if prods:
        out["producto"] = json.dumps(prods[0], ensure_ascii=False)[:900]
    m = PRICE.search(vis)
    if m:
        out["muestra"] = vis[max(0, m.start() - 200):m.start() + 200]
    return out, text


def probe_shop(listing, product):
    code, rp = robots_for(listing)
    if not rp:
        return {"robots": code, "ok": False, "motivo": f"robots.txt no responde ({code})"}
    time.sleep(PAUSE_S)
    first, text = probe(listing, rp)
    r = {"robots": code, "listado": first}
    if not product.startswith("https://www") or "\\" in product:       # patrón: tomar una ficha del listado
        m = re.search(product, text)
        product = urllib.parse.urljoin(listing, m.group(0)) if m else None
    if product:
        time.sleep(PAUSE_S)
        r["ficha"], _ = probe(product, rp)
    else:
        r["ficha"] = {"ok": False, "motivo": "no encontré una ficha en el listado"}
    r["ok"] = first["ok"] and r["ficha"]["ok"]
    return r


# ---------- Principal ----------
def main():
    try:
        with open(STATE_FILE) as f:
            prev = json.load(f)
    except (FileNotFoundError, ValueError):
        prev = {}
    if prev.get("paso") == 2 and not FORCE:
        print("El paso 2 ya se ejecutó. Usa 'Run workflow' para repetirlo."); return
    deadline, deals, shops, access = time.time() + MAX_SECONDS, [], {}, {}
    for name, shop in SHOPS.items():
        try:
            found, shops[name] = read_shop(name, shop, deadline)
        except Exception as e:  # noqa: una tienda caída no detiene el resto
            found, shops[name] = [], {"error": f"{type(e).__name__}: {e}"[:200]}
        deals += found
        i = shops[name]
        print(f"{name:12} fichas {i.get('fichas_unicas', 0)} | de mis marcas {i.get('de_mis_marcas', 0)} | "
              f"candidatas {i.get('candidatas', 0)} | válidas {i.get('validas', 0)} | {i.get('descartes') or ''} {i.get('error', '')}")
    top, rest = pick(deals)
    print(f"\nTOP {len(top)} (talla {SIZE}, {MIN_PRICE}-{MAX_PRICE} €, desde -{MIN_DISCOUNT} %)")
    for n, d in enumerate(top, 1):
        dry = {1.0: "impermeable", .5: "semi impermeable"}.get(d["agua"], "sin dato de lluvia")
        print(f"{n:2}. {d['puntos']:5} | {d['precio']:.2f} € (-{d['descuento']} %) | {d['marca']} | {d['nombre']} | frío {d['frio']} | "
              f"{dry} | {'capucha' if d['capucha'] else 'sin capucha'} | talla M: {d['talla_m']} | {d['tienda']}\n    {d['url']}")
    print("\nAcceso a tiendas nuevas")
    for name, (listing, product) in PROBES.items():
        try:
            access[name] = probe_shop(listing, product)
        except Exception as e:  # noqa
            access[name] = {"ok": False, "motivo": f"{type(e).__name__}: {e}"[:200]}
        a = access[name]
        print(f"{name:16} " + (a.get("motivo") or " | ".join(
            f"{k}: {'OK' if a[k]['ok'] else a[k].get('motivo')}" for k in ("listado", "ficha"))))
    with open(STATE_FILE, "w") as f:
        json.dump({"paso": 2, "fecha": datetime.now(timezone.utc).isoformat(), "top": top, "siguientes": rest,
                   "tiendas": shops, "acceso": access}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
