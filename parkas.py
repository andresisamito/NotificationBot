"""Alerta de parkas: lee siete tiendas, filtra, puntúa y envía por Telegram una lista al día. Solo stdlib.
No usa Apify. Cada mensaje lleva 5 fijas (las mejores ya enviadas) y hasta 5 nunca vistas; todo lo enviado
queda en state_parkas.json (historial) para que NEW y las bajadas de precio sean fiables.
Respeta robots.txt, se identifica como bot y no insiste donde lo bloquean."""
import gzip, html, json, os, re, time, unicodedata, urllib.error, urllib.parse, urllib.request, zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

STATE_FILE = "state_parkas.json"
UA = "NotificationBot/2.0 (alerta personal de precios; pocas lecturas al dia)"
BOT = "notificationbot"
FORCE = os.environ.get("FORCE") == "true"
TG_TOKEN, TG_CHAT = os.environ.get("TELEGRAM_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
TG_API = "https://api.telegram.org"
PAUSE_S, MAX_SECONDS = 3, 12 * 60     # pausa entre lecturas de una misma tienda

# Reglas acordadas
MIN_PRICE, MAX_PRICE, MIN_DISCOUNT = 60, 130, 30
SIZE, FIXED, NEW, MAX_PER_BRAND = "M", 5, 5, 5      # fijas, nuevas y tope por marca en cada mensaje
MIN_COLD = 0.3                       # sin abrigo no entra
WEIGHTS = {"precio": .30, "descuento": .25, "frio": .20, "agua": .15, "capucha": .10}
BRANDS = {"The North Face": r"the north face|\btnf\b", "Columbia": r"\bcolumbia\b", "Helly Hansen": r"helly hansen",
          "adidas": r"\badidas\b", "Carhartt": r"\bcarhartt\b", "Nike": r"\bnike\b"}

FORUM = "https://www.forumsport.com/es-es/montana/ropa-montana/ropa-montana-hombre/chaquetas-montana-hombre/"
HARD, ATMO = "https://www.hardloop.es/", "https://www.atmosferasport.es/"
BERG = "https://www.bergfreunde.es/outlet/"
SPSH = "https://www.sportsshoes.com/es-es/products/mens/clothing/jackets"
# ficha: patrón de enlace; texto: (inicio, fin) de la descripción visible cuando los datos traen poca
SHOPS = {
    "Barrabes": {
        "listados": [f"https://www.barrabes.com/{x}" for x in (
            "chaquetas-fibra-hombre/c-13", "chaquetas-pluma-hombre/c-12", "chaquetas-esqui-hombre/c-1393",
            "chaquetas-impermeables-hombre/c-10", "chaquetas-montana-hombre/c-9")],
        "ficha": r"(?:https://www\.barrabes\.com)?/[\w%.\-]+/product-\d+", "max": 25,
        "texto": (r"Características (?=[a-z])", r"Opiniones Los clientes|Ventajas de comprar|Textil est[áa]ndar")},
    "Forum Sport": {
        "listados": [FORUM + c + p for c in ("chaqueta-impermeable-hombre-40334-c", "chaqueta-outdoor-hombre-40332-c")
                     for p in ("", "?page=2", "?page=3", "?page=4")],
        "ficha": r"(?:https://www\.forumsport\.com)?/es-es/[\w%.\-]+-\d{6,}-p(?![\w\-])", "id": r"-(\d{6,})-p$", "max": 75,
        "selector_sin_stock": True},    # la ficha lista todas las tallas; las agotadas solo se ven en el navegador
    "Nike": {
        "listados": ["https://www.nike.com/es/w/hombre-ofertas-chaquetas-y-chalecos-3yaepz50r7yznik1"],
        "ficha": r"(?:https://www\.nike\.com)?/es/t/[\w%.\-]+/[A-Z0-9]{6}-\d{3}", "max": 12, "marca": "Nike"},
    "Hardloop": {
        "listados": [HARD + x for x in (
            "productos/2326-columbia-rabejas", "productos/2326-columbia-rabejas?p=2", "productos/2326-columbia-rabejas?p=3",
            "productos/3595-helly-hansen-rebajas", "productos/3595-helly-hansen-rebajas?p=2",
            "productos/3595-helly-hansen-rebajas?p=3", "outlet/7902-parkas-ofertas", "outlet/7901-chaquetas-dobles-ofertas",
            "outlet/7903-chaquetas-plumas-sinteticas-ofertas", "outlet/7905-chaquetas-esqui-ofertas")],
        "ficha": r"(?:https://www\.hardloop\.es)?/producto/\d+-[\w%.\-]+", "max": 30, "vecinos": True, "debe": r"\bhombre\b",
        "texto": (r"Contactar por mensaje", r"Nosotros también te recomendamos|La colección ")},
    "Atmosfera Sport": {
        "listados": [ATMO + x for x in ("chaqueta-the-north-face-outlet-hombre-3211", "outlet-chaquetas-esqui-y-snow-hombre-3711",
                                        "outlet-plumas-hombre-3709", "outlet-abrigos-hombre-3706")],
        "ficha": r"(?:https://www\.atmosferasport\.es)?/[\w\-]+/[\w%.\-]+-\d+\.html", "max": 20,
        "texto": (r"Descripción|Características", r"también te puede|Productos relacionados|te recomendamos|Newsletter"),
        "limite": 1600},
    "Bergfreunde": {
        "listados": [BERG + f"marcas/{m}/{c}/para--hombre/" for c in ("chaquetas-de-invierno", "chaquetas-de-fibra-sintetica")
                     for m in ("columbia", "helly-hansen", "the-north-face")]
                    + [BERG + "parkas/para--hombre/", BERG + "chaquetas-de-esqui/para--hombre/"],
        "ficha": r"(?:https://www\.bergfreunde\.es|(?<=[\"']))/(?:columbia|helly-hansen|the-north-face|adidas|carhartt|nike)-"
                 r"[a-z0-9\-]+/", "max": 20,
        "texto": (r"De un vistazo", r"Vista general de valoraciones|Nuestras valoraciones")},
    "SportsShoes": {
        "listados": [SPSH] + [f"{SPSH}?nxtPurl=EUR/mens/clothing/jackets&page={n}" for n in (2, 3, 4)],
        "ficha": r"(?:https://www\.sportsshoes\.com)?/es-es/product/[a-z0-9]+/[\w%.\-]+", "max": 15,
        "solo_datos": True},            # sus datos traen las características; el resto de la página habla de otras prendas
}

NOT_WANTED = re.compile(
    r"\b(mujer|women\w*|woman|wmns|dama|nin[oa]s?|kids?|junior|juvenil|infantil|chalecos?|vests?|gilet|pantalon\w*|pants?|"
    r"botas?|zapat\w*|guantes?|softshell|forro polar|fleece|futurefleece|polar|sudadera|camiseta|chandal|futbol|golf|"
    r"cortavientos|poncho|shirt jacket|overshirt|sobrecamisa|camisa|power grid|polartec|running|ciclismo|padel|fitness|segunda mano|usad[oa]|refurbished|reacondicionad\w*)\b")
NOISE = re.compile(r"\b(?:no (?:\w+ ){0,4}(?:impermeable|waterproof)|(?:sin|no) (?:aislamiento|aislad\w+|relleno)|"
                   r"(?:cremalleras?|bolsillos?|costuras?) impermeables?|(?:donde|cuando) (?:el|la) (?:plumon|pluma)|"
                   r"(?:alternativa|similar|equivalente|parecid[oa]) (?:al?|a la) (?:plumon|plumas?)|"
                   r"(?:sin|compatible con|para) (?:la )?capucha|capucha no)\b")
DOWN = re.compile(r"\b(plumon|plumas?|plumifer\w*|down|goose)\b")
SYNTH = re.compile(r"\b(insulat\w*|insulad\w*|aislamiento|aislante|aislad[oa]|primaloft|thermoball|thermarator|sherpa|"
                   r"borreg\w*|chaqueta de invierno|3 ?(?:en|in) ?1|interchange|triclimate|acolchad\w*|guatead\w*|padded|puffer|puffect|"
                   r"rellen[oa]|fibra sintetica|synthetic|therma ?fit|climawarm|omni heat infinity|parka termica)\b")
LINED = re.compile(r"\b(forro (?:interior )?(?:de )?(?:polar|fleece)|omni heat|windwall)\b")
WATERPROOF = re.compile(r"\b(impermeable|waterproof|gore ?tex|dryvent|omni ?tech|helly ?tech|futurelight|outdry|"
                        r"storm ?fit adv|rain ?rdy|drypeak|1[05][ .]?000 ?mm)\b")
REPELLENT = re.compile(r"\b(repelentes?|repelencia|deperlante|hidrofobic\w*|hidrorrepelente|resistentes? al agua|water ?(?:repellent|resistant)|hidrofug\w*|"
                       r"dwr|omni ?shield|rain defender|semi ?impermeable|repel)\b")
HOOD = re.compile(r"\b(capucha|hood|hooded|hoody|hoodie|hdd)\b")
NO_HOOD = re.compile(r"\b(sin capucha|capucha no)\b")
FILLER = set("""chaqueta parka abrigo anorak jacket jkt coat hombre men mens man m de para con y la el the new insulated ins
impermeable insulada outdoor montana esqui hooded hoody hoodie hood hdd hd capucha columbia nike adidas carhartt helly
hansen north face terrex tnf trekking fibra sintetica plumas invierno doble dobles chaquetas""".split())

NUM = r"(\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d{1,4}(?:[.,]\d{2})?)"
PRICE = re.compile(rf"(?:€\s?{NUM}|{NUM}\s?(?:€|EUR\b))")
LD = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
VARIANT = re.compile(r"data-variant-full-data='([^']*)'")          # Forum Sport: color, tallas con stock y precio
BAD = re.compile(r"disabled|agotad|out-?of|unavailable|not-?avail|no-?avail|no-?disp|no-?stock|sin-?stock|sold|inactiv", re.I)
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


def traits(name, slug, desc):
    """(frío 0-1, agua 0-1, capucha). La categoría de la tienda no basta para llamar impermeable a una prenda."""
    title, body = NOISE.sub(" ", norm(f"{name} {slug}")), NOISE.sub(" ", norm(desc))
    hinted = re.search(r"\b(insulad[ao]|esqui|snow)\b", title)  # lo sugiere la categoría de la tienda, no la descripción
    title = re.sub(r"\binsulad[ao]\b", " ", title)
    both = f"{title} {body}"
    synthetic = re.search(r"relleno (?:del mismo material|(?:de|en) (?:poliester|fibra)|sintetico)", body)
    cold = (.8 if synthetic else 1.0 if DOWN.search(title) or DOWN.search(body) and not SYNTH.search(both) else
            .8 if SYNTH.search(both) else .4 if LINED.search(both) else .3 if hinted else 0.0)
    category = "impermeable" in title
    title = title.replace("impermeable", " ")
    dry = (1.0 if WATERPROOF.search(f"{title} {body}") else
           .5 if category or REPELLENT.search(f"{title} {body}") else 0.0)
    hood = bool(HOOD.search(title) or HOOD.search(body) and not NO_HOOD.search(norm(desc)))
    return cold, dry, hood


def score(price, disc, cold, dry, hood):
    parts = {"precio": (MAX_PRICE - price) / (MAX_PRICE - MIN_PRICE), "descuento": min(1, (disc - 30) / 30),
             "frio": cold, "agua": dry, "capucha": float(hood)}
    return round(100 * sum(WEIGHTS[k] * max(0, v) for k, v in parts.items()), 1)


# ---------- Listados ----------
def item_id(url, shop):
    m = re.search(shop["id"], url) if shop.get("id") else None
    return m.group(1) if m else url


def listing_items(text, shop, base):
    """Fichas del listado con sus precios (precio, antes) y tallas. La ficha confirma después."""
    text, hits = text.replace("\\/", "/"), []
    for m in re.finditer(shop["ficha"], text):
        url = urllib.parse.urljoin(base, m.group(0))
        if hits and hits[-1][2] == url:
            hits[-1][1] = m.end()
        else:
            hits.append([m.start(), m.end(), url])
    out = {}
    for i, (a, b, url) in enumerate(hits):
        end = min(hits[i + 1][0] if i + 1 < len(hits) else b + 15000, b + 15000)
        it = out.setdefault(item_id(url, shop), {"url": url, "pares": [], "tallas": [], "exacto": False})
        for part in (visible(text[a:b]), visible(text[b:end])):
            it["pares"] += pairs(part)[:1]
            ps = list(PRICE.finditer(part))
            if ps and not it["tallas"]:
                lead = re.match(rf"\W*(?:(?:{SIZES.pattern})\W+)+", part[ps[min(1, len(ps) - 1)].end():] + " ")
                it["tallas"] = SIZES.findall(lead.group(0)) if lead else []
    for m in VARIANT.finditer(text):
        f = html.unescape(m.group(1)).split("#->")
        if len(f) > 6 and re.search(shop["ficha"], f[1]):
            url = urllib.parse.urljoin(base, f[1].strip())
            out[item_id(url, shop)] = {"url": url, "pares": pairs(visible(" ".join(f[6:])))[:1], "exacto": True,
                                       "tallas": [x.strip().upper() for x in f[3].split(";") if x.strip()]}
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
    """Aplana ofertas de Product / ProductGroup: (talla, precio, stock sí/no/None, código, moneda, precio anterior)."""
    out = []
    if not isinstance(o, dict):
        return out
    s = o.get("size")
    s = s.get("name") if isinstance(s, dict) else s
    m = SIZES.search(str(s).upper()) if isinstance(s, (str, int)) else re.search(rf"[|/]\s*({SIZES.pattern})\s*$", str(o.get("name") or ""))
    size = m.group(0).strip("|/ ") if m else size
    code = " ".join(str(o.get(k) or "") for k in ("sku", "mpn", "@id", "url")) + " " + (code or "")
    offers = o.get("offers") or []
    for f in offers if isinstance(offers, list) else [offers]:
        if isinstance(f, dict):
            inner = f.get("offers")
            if kind(f, "AggregateOffer") and inner:
                out += offers_of({"offers": inner}, size, code)
                continue
            spec = f.get("priceSpecification") or []
            spec = [x for x in (spec if isinstance(spec, list) else [spec]) if isinstance(x, dict)]
            now = [x for x in spec if not re.search(r"List|Strike|SRP|MSRP", str(x.get("priceType") or ""))]
            was = [number(x.get("price")) for x in spec if x not in now]
            price = number(f.get("price") or f.get("lowPrice") or (now[0].get("price") if now else None))
            av = str(f.get("availability") or "")
            out.append((size, price, None if not av else not re.search(r"OutOfStock|SoldOut|Discontinued", av, re.I), code,
                        str(f.get("priceCurrency") or (now[0].get("priceCurrency") if now else "") or "EUR"), was[0] if was else None))
    variants = o.get("hasVariant") or []
    for v in variants if isinstance(variants, list) else [variants]:
        out += offers_of(v, size, code)
    return out


def html_sizes(text):
    """Tallas del HTML: [(talla, agotada, posición)] en opciones, botones o etiquetas."""
    out = []
    for m in re.finditer(r"<option\b([^>]*)>([^<]*)</option>", text, re.I):
        t = html.unescape(m.group(2)).strip()
        z = re.match(rf"(?:EU |Talla )?({SIZES.pattern})(?=$|\s*[-–|(/])", t)
        if z:
            out.append((z.group(1), bool(BAD.search(m.group(1)) or re.search(r"agotad|sin stock|no disponible|sold out|alerta", t, re.I)), m.start()))
    if out:
        return out, True
    out = []
    for m in re.finditer(rf"<(?!td|th|option)(\w+)\b[^>]*>\s*({SIZES.pattern})\s*</", text):
        near = re.split(r"</", text[max(0, m.start() - 200):m.start()])[-1] + m.group(0)
        out.append((m.group(2), bool(BAD.search(near)), m.start()))
    return out, False


def size_status(text, offers, item, blind=False):
    """(sí / no / sin confirmar, de dónde sale). Ante la duda, no la da por disponible."""
    sized = {}
    for o in offers:
        if o[0] and o[2] is not None:
            sized[o[0]] = sized.get(o[0], False) or o[2]
    if sized:
        return ("sí" if sized.get(SIZE) else "no"), "datos"
    if item["exacto"]:
        return ("sí" if SIZE in item["tallas"] else "no"), "listado"
    found, select = html_sizes(text)
    if select and blind and not any(bad for _, bad, _ in found):
        return ("sin confirmar" if any(z == SIZE for z, _, _ in found) else "no"), "selector"
    if select:
        mine = [bad for z, bad, _ in found if z == SIZE]
        return ("sí" if mine and not all(mine) else "no"), "selector"
    if item["tallas"]:
        return ("sí" if SIZE in item["tallas"] else "no"), "listado"
    states = []
    for m in re.finditer(rf'"(?:label|localizedLabel|size|sizeName|talla)"\s*:\s*"{SIZE}"[^{{}}]{{0,300}}', text):
        st = re.search(r'"(?:status|availability|inStock|available|hasStock)"\s*:\s*"?(\w+)', m.group(0))
        if st:
            states.append(st.group(1).lower() in ("active", "true", "instock", "available", "low"))
    if states:
        return ("sí" if any(states) else "no"), "json"
    mine, others = [b for z, b, _ in found if z == SIZE], {z for z, _, _ in found if z != SIZE}
    if any(mine) or not mine and len(others) >= 2:
        return "no", "html"
    if mine and any(b for _, b, _ in found):      # la página marca las agotadas y la M no lo está
        return "sí", "html"
    return "sin confirmar", None


def color_price(vis, item):
    """(precio, origen) del color de esta ficha en Forum Sport, cuyos datos estructurados dan el del color más barato."""
    m = re.search(rf"{NUM}\s?€[^\d€]{{0,40}}?precio menor (?:de los )?[úu]ltimos 30 d[ií]as", vis, re.I)
    if m:
        return number(m.group(1)), "ficha"
    return (item["pares"][0][0], "listado") if item["exacto"] and item["pares"] else (None, None)


def old_price(text, vis, price, hints):
    listed = [o for p, o in hints if abs(p - price) < .02]
    if listed:
        return max(listed)
    m = re.search(rf"precio inicial:?\s*{NUM}\s?€", vis, re.I)
    if m and number(m.group(1)) > price:
        return number(m.group(1))
    for m in re.finditer(r'"(?:fullPrice|initialPrice|listPrice|originalPrice|oldPrice)"\s*:\s*"?([\d.]+)', text):
        if price < (number(m.group(1)) or 0) < price * 6:
            return number(m.group(1))
    near = [o for p, o in pairs(vis) if abs(p - price) < .02]
    near = [o for o in near if round(o + price, 2) not in near]      # descarta el importe del ahorro ("ahorras 120 €")
    # "a partir de": el listado da el precio de la variante más barata, pero el PVP es el mismo
    return near[0] if near else next((o for p, o in hints if p <= price < o), None)


def detail(vis, shop, name, short):
    """Texto descriptivo visible de la ficha, sin menús ni productos recomendados."""
    if shop.get("solo_datos"):
        return ""
    first, last = shop.get("texto", (None, None))
    start = re.search(first, vis) if first else None
    if start:
        a = start.end()
    elif short:                         # sin marca conocida: desde el primer precio tras el título
        m = PRICE.search(vis, max(0, vis.find(name[-25:])))
        a = m.end() if m else 0
    else:
        return ""
    end = re.search((last + "|" if last else "") + r"te recomendamos|también te puede|Productos (?:relacionados|similares)|Newsletter",
                    vis[a:])
    return vis[a:a + min(end.start() if end else 3000, shop.get("limite", 5000))]


def short_name(name, brand):
    parts = [x.strip() for x in re.split(r" [-|] ", name)]
    return " ".join(parts[:2]) if norm(parts[0]) == norm(brand) and len(parts) > 1 else parts[0]


def read_product(item, shop_name, shop, text):
    """Devuelve (oferta, None) o (None, motivo de descarte)."""
    url, nodes, vis = item["url"], ld_nodes(text), visible(text)
    main = next((n for n in nodes if kind(n, "ProductGroup")), None) or next((n for n in nodes if kind(n, "Product")), None) or {}
    name = main.get("name") or visible(" ".join(re.findall(r"(?is)<h1\b.*?</h1>", text)[:1]))
    name = re.sub(r"\s+", " ", html.unescape(html.unescape(str(name or "")))).strip()
    if not name:
        return None, "sin datos de producto"
    b = main.get("brand")
    slug = urllib.parse.unquote(urllib.parse.urlsplit(url).path).replace("-", " ").replace("/", " ")
    brand = shop.get("marca") or brand_of(b.get("name") if isinstance(b, dict) else b) or brand_of(f"{name} {slug}")
    if not brand:
        return None, "otra marca"
    gender = " ".join(str(n.get("suggestedGender") or "") for n in nodes if kind(n, "PeopleAudience"))
    if NOT_WANTED.search(norm(f"{name} {slug}")) or "Female" in gender and "Male" not in gender.replace("Female", ""):
        return None, "otro tipo de prenda"
    offers = offers_of(main)
    code = url.rstrip("/").rsplit("/", 1)[-1]
    offers = [o for o in offers if code in o[3]] or offers
    if offers and all(o[2] is False for o in offers):
        return None, "agotado"
    money = {o[4] for o in offers if o[1]}
    if money and "EUR" not in money:
        return None, "precio en " + "/".join(sorted(money))
    live = [o for o in offers if o[2] is not False and o[1]]
    mine = [o for o in live if o[0] == SIZE] or live
    best = min(mine, key=lambda o: o[1]) if mine else None
    price, origin = color_price(vis, item)
    if price:
        best = None
    elif best:
        price, origin = best[1], "datos"
    else:                               # sin datos estructurados: primer precio tras el título
        i = max(0, vis.find(name[-25:]))
        i = vis.find("Precio actual", i) if "Precio actual" in vis[i:] else i
        m = PRICE.search(vis, i)
        price, origin = number(m.group(1) or m.group(2)) if m else None, "texto"
    if not price:
        return None, "sin precio"
    old = (best[5] if best and best[5] and best[5] > price else None) or old_price(text, vis, price, item["pares"])
    if not MIN_PRICE <= price <= MAX_PRICE:
        return None, f"precio {price:.0f} €"
    disc = discount(price, old)
    if disc < MIN_DISCOUNT:
        return None, f"descuento {disc} %"
    size, source = size_status(text, offers, item, shop.get("selector_sin_stock"))
    if size == "no":
        return None, "sin talla M"
    desc = str(main.get("description") or "")
    extra = main.get("additionalProperty") or []
    extra = " . ".join(f"{x.get('name')} {x.get('value')}" for x in extra if isinstance(x, dict)) if isinstance(extra, list) else ""
    desc = f"{desc} . {extra} . {detail(vis, shop, name, len(desc) < 150)}"
    cold, dry, hood = traits(name, slug, desc)
    if cold < MIN_COLD:
        return None, "sin abrigo"
    low = re.search(rf"menor (?:de los )?[úu]ltimos 30 d[ií]as:?\s*{NUM}\s?€", vis, re.I)
    ref = re.match(r"[A-Z0-9]{5,}", str(main.get("mpn") or "").upper())
    return {"tienda": shop_name, "marca": brand, "nombre": short_name(name, brand), "precio": price, "precio_fuente": origin, "antes": old,
            "descuento": disc, "frio": cold, "agua": dry, "capucha": hood, "talla_m": size, "talla_fuente": source,
            "min_30_dias": number(low.group(1)) if low else None, "ref": ref.group(0) if ref else None,
            "puntos": score(price, disc, cold, dry, hood), "url": url, "texto": norm(desc)[:200]}, None


def wanted(it, shop):
    it["slug"] = urllib.parse.unquote(urllib.parse.urlsplit(it["url"]).path).replace("-", " ").replace("/", " ")
    slug = norm(it["slug"])
    return bool((shop.get("marca") or brand_of(slug)) and not NOT_WANTED.search(slug)
                and (not shop.get("debe") or re.search(shop["debe"], slug)))


def candidate(it):
    good = [p for p in it["pares"] if fits(*p)]
    it["orden"] = max((score(p, discount(p, o), *traits("", it["slug"], "")) for p, o in good), default=0)
    if re.search(r"insula|down|outdoor|plum|fibra|invierno|parka|acolch", it["slug"]):
        it["orden"] += 15                   # primero las que parecen de abrigo; los impermeables finos, al final
    return bool(good)


def read_shop(name, shop, deadline):
    code, rp = robots_for(shop["listados"][0])
    info = {"robots": code, "listados": [], "descartes": {}, "ejemplos": []}
    if not rp:
        info["error"] = "robots.txt no responde"
        return [], info
    items = {}
    for url in shop["listados"]:
        if time.time() > deadline:
            info["error"] = "se acabó el tiempo"; break
        if not rp.ok(url):
            info["listados"].append({"url": url, "motivo": "robots.txt no lo permite"}); continue
        time.sleep(PAUSE_S)
        code, final, text, err = fetch(url)
        found = listing_items(text, shop, final) if code == 200 else []
        row = {"url": url, "codigo": code, "fichas": len(found), "con_precios": sum(bool(i["pares"]) for i in found)}
        if any(i["exacto"] for i in found):
            row["exactas"] = sum(i["exacto"] for i in found)
        if err or not found:
            row["texto"] = err or visible(text)[:200]
        info["listados"].append(row)
        for it in found:
            k = item_id(it["url"], shop)
            cur = items.get(k)
            if not cur or it["exacto"]:
                items[k] = it
            elif not cur["exacto"]:
                cur["pares"] += it["pares"]
                cur["tallas"] = cur["tallas"] or it["tallas"]
    mine = [it for it in items.values() if wanted(it, shop)]
    priced = any(i["pares"] for i in mine)
    cand = [i for i in mine if candidate(i) or not priced]
    no_size = [i for i in cand if i["tallas"] and SIZE not in i["tallas"]]
    queue = sorted((i for i in cand if i not in no_size), key=lambda i: -i["orden"])
    info.update(fichas_unicas=len(items), de_mis_marcas=len(mine), candidatas=len(queue), sin_talla_en_listado=len(no_size))
    deals, why, read = [], Counter(), 0
    while queue and read < shop["max"]:
        it = queue.pop(0)
        if time.time() > deadline:
            info["error"] = "se acabó el tiempo"; break
        if not rp.ok(it["url"]):
            why["robots.txt no lo permite"] += 1; continue
        time.sleep(PAUSE_S)
        code, final, text, err = fetch(it["url"])
        read += 1
        try:
            deal, reason = read_product(it, name, shop, text) if code == 200 else (None, f"respuesta {code or err}")
        except Exception as e:  # noqa: una ficha rara no detiene el resto
            deal, reason = None, f"error {type(e).__name__}: {e}"[:120]
        if deal:
            deals.append(deal)
        else:
            why[reason.split()[0] + " fuera de rango" if reason.startswith(("precio ", "descuento ")) and "en " not in reason else reason] += 1
            info["ejemplos"].append([it["url"], reason])
        if shop.get("vecinos") and code == 200:                 # las recomendadas traen precio y son del mismo tipo
            for n in listing_items(text, shop, final):
                k = item_id(n["url"], shop)
                if k not in items:
                    items[k] = n
                    if wanted(n, shop) and candidate(n):
                        queue.append(n)
                        info["por_recomendadas"] = info.get("por_recomendadas", 0) + 1
            queue.sort(key=lambda i: -i["orden"])
    info.update(descartes=dict(why), validas=len(deals), leidas=read, sin_leer=len(queue), ejemplos=info["ejemplos"][:12])
    return deals, info


# ---------- Selección ----------
def model_keys(d):
    """Claves del modelo: referencia del fabricante y primeras palabras del nombre."""
    words = [w for w in norm(d["nombre"]).split() if w not in FILLER]
    keys = {(d["marca"], " ".join(words[:2]), bool(re.search(r"3 ?en ?1|interchange|triclimate", norm(d["nombre"]))))}
    return keys | ({(d["marca"], "ref", d["ref"])} if d.get("ref") else set())


def key_of(d):
    """Mismo modelo aunque cambie de color o de tienda."""
    return norm(d["marca"]) + " " + " ".join([w for w in norm(d["nombre"]).split() if w not in FILLER][:2])


def models(deals):
    """Mejor oferta de cada modelo (antes la que tiene la talla confirmada), de más a menos puntos."""
    seen, out = set(), []
    for d in sorted(deals, key=lambda d: (d["talla_m"] != "sí", -d["puntos"], d["precio"])):
        keys = model_keys(d)
        if not keys & seen:
            out.append(d)
        seen |= keys
    return sorted(out, key=lambda d: (-d["puntos"], d["precio"]))


def sent(d, history):
    """Clave del historial si este modelo ya se envió alguna vez (por nombre o por referencia del fabricante)."""
    k = key_of(d)
    return k if k in history else next((h for h, v in history.items() if d.get("ref") and v.get("ref") == d["ref"]), None)


def choose(deals, history):
    """(nuevas, fijas, resto): lo mejor nunca enviado y lo mejor ya enviado, con tope por marca en el mensaje."""
    every, per_brand = models(deals), Counter()

    def take(pool, limit):
        out = []
        for d in pool:
            if len(out) < limit and per_brand[d["marca"]] < MAX_PER_BRAND:
                per_brand[d["marca"]] += 1
                out.append(d)
        return out

    fixed = take([d for d in every if sent(d, history)], FIXED)
    new = take([d for d in every if not sent(d, history)], NEW if history else NEW + FIXED)
    return new, fixed, [d for d in every if d not in new and d not in fixed]


def past(prev):
    """Historial guardado; la primera vez se arma con la última lista y lo enviado del 23 al 26 de diciembre."""
    if prev.get("historial"):
        return prev["historial"]
    refs = {d["url"]: d.get("ref") for d in prev.get("top") or []}
    history = {x["clave"]: {"precio": x["precio"], "url": x["url"], "ref": refs.get(x["url"])} for x in prev.get("lista") or []}
    if history:
        history.setdefault("helly hansen vancouver rain", {"precio": 103.48, "ref": "54484"})
        history.setdefault("adidas multi hybrid", {"precio": 76.99})
    return history


# ---------- Mensaje ----------
def euros(v):
    return f"{v:.2f}".replace(".", ",") + " €"


def title(d):
    """Nombre corto: marca + modelo, sin 'Chaqueta', 'para hombre' ni mayúsculas sostenidas."""
    t = re.sub(r"(?i)\b(chaqueta|parka|abrigo) de (esqu[ií] y snow|esqu[ií]|snow|monta[ñn]a|trekking|invierno|fibra sint[ée]tica|plumas)\b", " ", d["nombre"])
    t = re.sub(rf"(?i)\b(chaqueta|para hombre|hombre|men'?s|con capucha|aislante|jkt|{re.escape(d['marca'])})\b", " ", t)
    t = " ".join(w.capitalize() if w.isupper() and len(w) > 3 and w.isalpha() else w for w in t.split())
    return f"{d['marca']} {t.strip(' -–,')}"


def card(n, d, history):
    old = history.get(sent(d, history) or "")
    tags = ["NEW"] if not old else []
    if old and old["precio"] - d["precio"] >= .5:
        tags.append(f"Bajó {euros(old['precio'] - d['precio'])}")
    if d.get("min_30_dias") and d["precio"] <= d["min_30_dias"] + .005:     # solo si la tienda publica ese mínimo
        tags.append("Mínimo 30 días")
    tag = f" <b>{' · '.join(tags)}</b>" if tags else ""
    facts = [{1.0: "impermeable", .5: "semi impermeable"}.get(d["agua"], "sin dato de lluvia"),
             "plumón" if d["frio"] == 1 else "aislada" if d["frio"] >= .8 else "forro ligero" if d["frio"] >= .4 else "abrigo sin confirmar",
             "con capucha" if d["capucha"] else "sin capucha"]
    if d["talla_m"] != "sí":
        facts.append(f"confirmar talla {SIZE}")
    return ["", f"{n}. <a href=\"{html.escape(d['url'], quote=True)}\">{html.escape(title(d))}</a>{tag}",
            f"<b>{euros(d['precio'])}</b> (-{d['descuento']} %, antes {euros(d['antes'])})",
            f"{', '.join(facts)} · {html.escape(d['tienda'])}"]


def message(new, fixed, history, today, failed):
    lines = [f"<b>Parkas del {today:%d/%m}</b>", f"Talla {SIZE} · {MIN_PRICE}-{MAX_PRICE} € · desde -{MIN_DISCOUNT} %", "",
             f"<b>Nunca vistas ({len(new)})</b>" if new else "Hoy no hay modelos nuevos."]
    for n, d in enumerate(new, 1):
        lines += card(n, d, history)
    if fixed:
        lines += ["", f"<b>Siguen entre las mejores ({len(fixed)})</b>"]
    for n, d in enumerate(fixed, len(new) + 1):
        lines += card(n, d, history)
    if failed:
        lines += ["", "Sin respuesta hoy: " + ", ".join(failed)]
    return "\n".join(lines)


def telegram(text):
    data = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(f"{TG_API}/bot{TG_TOKEN}/sendMessage", data=data, timeout=30) as r:
            ok = json.load(r).get("ok")
    except urllib.error.HTTPError as e:         # sin la URL: contiene el token
        raise SystemExit(f"Telegram respondió {e.code}: {e.read(300).decode('utf-8', 'replace')}") from None
    except OSError as e:
        raise SystemExit(f"Telegram no responde: {type(e).__name__}") from None
    if not ok:
        raise SystemExit("Telegram no aceptó el mensaje")


# ---------- Principal ----------
def main():
    try:
        with open(STATE_FILE) as f:
            prev = json.load(f)
    except (FileNotFoundError, ValueError):
        prev = {}
    today = datetime.now(ZoneInfo("Europe/Madrid"))
    if prev.get("enviado") == f"{today:%Y-%m-%d}" and not FORCE:
        print("La lista de hoy ya se envió."); return
    deadline, deals, shops = time.time() + MAX_SECONDS, [], {}

    def safe(name):
        try:
            return read_shop(name, SHOPS[name], deadline)
        except Exception as e:  # noqa: una tienda caída no detiene el resto
            return [], {"error": f"{type(e).__name__}: {e}"[:200]}

    with ThreadPoolExecutor(len(SHOPS)) as pool:            # tiendas en paralelo; cada una, de a una página
        for name, (found, i) in zip(SHOPS, pool.map(safe, SHOPS)):
            deals += found
            shops[name] = i
            print(f"{name:16} fichas {i.get('fichas_unicas', 0)} | de mis marcas {i.get('de_mis_marcas', 0)} | candidatas "
                  f"{i.get('candidatas', 0)} | válidas {i.get('validas', 0)} | {i.get('descartes') or ''} {i.get('error', '')}")
    failed = [n for n, i in shops.items() if not i.get("fichas_unicas")]
    if len(failed) == len(SHOPS):
        raise SystemExit("Ninguna tienda respondió; no se envía la lista.")
    history = past(prev)
    new, fixed, rest = choose(deals, history)
    text = message(new, fixed, history, today, failed)
    print("\n" + html.unescape(re.sub(r"<[^>]+>", "", text)))
    print(f"\nModelos válidos: {len(new) + len(fixed) + len(rest)} | enviados alguna vez: {len(history) + len(new)} | "
          f"nuevos en espera: {sum(not sent(d, history) for d in rest)}")
    telegram(text)
    for d in new + fixed:
        k = sent(d, history) or key_of(d)
        first = history.get(k, {}).get("primera") or f"{today:%Y-%m-%d}"
        history[k] = {"precio": d["precio"], "url": d["url"], "ref": d.get("ref"), "primera": first, "ultima": f"{today:%Y-%m-%d}"}
    with open(STATE_FILE, "w") as f:
        json.dump({"enviado": f"{today:%Y-%m-%d}", "fecha": datetime.now(timezone.utc).isoformat(), "historial": history,
                   "nuevas": new, "fijas": fixed, "siguientes": rest[:30], "tiendas": shops}, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
