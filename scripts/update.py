#!/usr/bin/env python3
"""Lee canales.json y genera data.json, que es lo que reproduce la tele."""
import json, random, re, sys, time, urllib.parse, urllib.request
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Language": "es", "Cookie": "SOCS=CAI"}

def fetch(url):
    req = urllib.request.Request(url, headers=HEADERS)
    return urllib.request.urlopen(req, timeout=30).read().decode("utf8")

def page_with_data(url):
    """YouTube a veces devuelve una página sin datos: se reintenta."""
    for attempt in range(4):
        html = fetch(url)
        m = re.search(r"ytInitialData\s*=\s*", html)
        if m:
            return html, json.JSONDecoder().raw_decode(html[m.end():])[0]
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"sin datos en {url}")

def walk(o, key):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                yield v
            yield from walk(v, key)
    elif isinstance(o, list):
        for x in o:
            yield from walk(x, key)

def clean(t):
    t = re.sub(r"\s*\|\s*(Hey Arnold!?|Nicktoons|NickRewind|Nick)\b!?", "", t)
    return re.sub(r"\s+", " ", re.sub(r"[\U0001F300-\U0001FAFF⁉️]", "", t)).strip()

def resolve(url):
    """Acepta un canal, una lista o un vídeo. Devuelve qué es y de dónde leerlo."""
    url = url.strip()
    if url.startswith("@"):
        url = "https://www.youtube.com/" + url
    if not url.startswith("http"):
        url = "https://" + url
    q = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(q.query)
    if "list" in params:
        pid = params["list"][0]
        return {"type": "playlist", "id": pid, "page": f"https://www.youtube.com/playlist?list={pid}"}
    m = re.search(r"/channel/(UC[\w-]+)", q.path)
    if m:
        cid = m.group(1)
    elif "/@" in q.path:
        handle = re.search(r"/(@[^/]+)", q.path).group(1)
        html, _ = page_with_data(f"https://www.youtube.com/{handle}")
        cid = re.search(r'"externalId":"(UC[\w-]+)"', html).group(1)
    else:
        vid = params["v"][0] if "v" in params else q.path.rstrip("/").split("/")[-1]
        html = fetch(f"https://www.youtube.com/watch?v={vid}")
        cid = re.search(r'"channelId":"(UC[\w-]+)"', html).group(1)
    html, _ = page_with_data(f"https://www.youtube.com/channel/{cid}")
    title = re.search(r'<meta property="og:title" content="([^"]*)"', html)
    # La lista de subidas sin Shorts da hasta 100 vídeos, del más nuevo al más antiguo.
    return {"type": "channel", "id": cid, "name": title.group(1).strip() if title else "",
            "page": f"https://www.youtube.com/playlist?list=UULF{cid[2:]}"}

UNITS = [("seg", 1), ("s", 1), ("min", 60), ("h", 3600), ("hora", 3600), ("d", 86400), ("día", 86400), ("dia", 86400),
         ("sem", 604800), ("mes", 2592000), ("año", 31536000), ("ano", 31536000),
         ("second", 1), ("minute", 60), ("hour", 3600), ("day", 86400), ("week", 604800), ("month", 2592000), ("year", 31536000)]

def ago_to_time(text):
    """'hace 6 h', 'hace 2 días', '3 weeks ago' → instante aproximado (segundos). None si no se entiende."""
    m = re.search(r"(\d+)\s*([a-zA-Zñí]+)", text)
    if not m or not re.search(r"hace|ago", text):
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    for pre, secs in sorted(UNITS, key=lambda u: -len(u[0])):
        if unit.startswith(pre):
            return int(time.time()) - n * secs
    return None

def rss_dates(cid):
    """Fecha exacta de los ~15 vídeos más nuevos de un canal (feed RSS de YouTube)."""
    try:
        xml = fetch(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
    except Exception:
        return {}
    out = {}
    for vid, pub in re.findall(r"<yt:videoId>([\w-]{11})</yt:videoId>.*?<published>([^<]+)</published>", xml, re.S):
        try:
            out[vid] = int(time.mktime(time.strptime(pub[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone)
        except ValueError:
            pass
    return out

def videos(page):
    html, data = page_with_data(page)
    title = re.search(r'<meta property="og:title" content="([^"]*)"', html)
    out = []
    for r in walk(data, "lockupViewModel"):
        vid = r.get("contentId")
        t = re.search(r'"text": "(\d{1,2}(?::\d{2}){1,2})"', json.dumps(r, ensure_ascii=False))
        if not vid or not t:
            continue
        secs = 0
        for part in t.group(1).split(":"):
            secs = secs * 60 + int(part)
        item = {"id": vid, "t": r["metadata"]["lockupMetadataViewModel"]["title"]["content"], "s": secs}
        for txt in re.findall(r'"content": "([^"]*(?:hace|ago)[^"]*)"', json.dumps(r["metadata"], ensure_ascii=False)):
            when = ago_to_time(txt)
            if when:
                item["p"] = when
                break
        out.append(item)
    # Formato antiguo que YouTube aún sirve a veces (según desde dónde se pida).
    for r in walk(data, "playlistVideoRenderer"):
        vid, secs = r.get("videoId"), int(r.get("lengthSeconds") or 0)
        runs = r.get("title", {}).get("runs") or [{}]
        if vid and secs and not any(v["id"] == vid for v in out):
            out.append({"id": vid, "t": runs[0].get("text", ""), "s": secs})
    return (title.group(1).strip() if title else ""), out

def has_any(title, terms):
    return any(x.strip().lower() in title.lower() for x in terms.split("|") if x.strip())

def read_source(src):
    info = resolve(src["url"])
    name, vids = videos(info["page"])
    if not vids and info["type"] == "channel":
        # Si la lista sin Shorts llega vacía, se prueba la pestaña de vídeos y luego todas las subidas.
        for page in (f"https://www.youtube.com/channel/{info['id']}/videos",
                     f"https://www.youtube.com/playlist?list=UU{info['id'][2:]}"):
            name, vids = videos(page)
            if vids:
                break
    fresh = bool(vids)
    if vids and info["type"] == "channel":
        exact = rss_dates(info["id"])
        vids = [{**v, "p": exact[v["id"]]} if v["id"] in exact else v for v in vids]
    if not vids and src["url"] in CACHE:
        # YouTube no siempre enseña un canal desde los servidores de GitHub (p. ej. por país): se usa lo último leído.
        name, vids = CACHE[src["url"]]["name"], CACHE[src["url"]]["vids"]
        print(f"aviso, uso lo leído el {CACHE[src['url']].get('at', '?')}: {src['url']}", file=sys.stderr)
    if vids and fresh:
        CACHE[src["url"]] = {"name": name, "vids": vids, "at": time.strftime("%Y-%m-%d")}
    if src.get("min"):
        vids = [v for v in vids if v["s"] >= float(src["min"]) * 60]
    if src.get("max"):
        vids = [v for v in vids if v["s"] <= float(src["max"]) * 60]
    if src.get("contiene"):
        vids = [v for v in vids if has_any(v["t"], src["contiene"])]
    if src.get("excluir"):
        vids = [v for v in vids if not has_any(v["t"], src["excluir"])]
    if not vids:
        raise RuntimeError(f"ningún vídeo pasa los filtros de {src['url']}")
    vids = [{**v, "t": clean(v["t"])} for v in vids]
    info.update(name=info.get("name") or name, vids=vids, plain=not (src.get("min") or src.get("max") or src.get("contiene") or src.get("excluir")))
    return info

def mix(lists):
    out = []
    for i in range(max(map(len, lists))):
        out += [l[i] for l in lists if i < len(l)]
    return out

def names(sources):
    got = [unescape(s["name"]) for s in sources if s["name"]]
    return ", ".join(got[:-1]) + " y " + got[-1] if len(got) > 1 else "".join(got)

def build(ch):
    # Una fuente que falla hoy no tumba el canal: se usan las demás y se avisa.
    src, errors = [], []
    for s in ch["fuentes"]:
        try:
            info = read_source(s)
            # De qué fuente sale cada vídeo, para poder quitarla desde la tele.
            info["vids"] = [{**v, "f": len(src)} for v in info["vids"]]
            src.append({**info, "url": s["url"]})
        except Exception as e:
            errors.append(f"{s['url']}: {e}")
    for e in errors:
        print(f"{ch['num']}: aviso, se omite una fuente hoy: {e}", file=sys.stderr)
    if not src:
        raise RuntimeError("ninguna fuente ha respondido")
    who = names(src)
    out = {"num": ch["num"], "name": ch["name"], "hours": ch.get("hours", []), "sourceName": who, "tagline": who,
           "src": [{"u": s["url"], "n": unescape(s["name"])} for s in src]}
    if ch.get("serie"):
        out["serie"] = ch["serie"]
    if ch.get("noche"):
        out["night"] = True
    lists = [s["vids"] for s in src]
    if ch.get("maxHoras"):
        # Canal de actualidad: solo lo publicado en las últimas N horas, del más nuevo al más antiguo.
        limit = time.time() - float(ch["maxHoras"]) * 3600
        seen, items = set(), []
        for v in sorted((v for l in lists for v in l if v.get("p", 0) >= limit), key=lambda v: -v["p"]):
            if v["id"] not in seen:
                seen.add(v["id"]); items.append(v)
        if not items:
            raise RuntimeError(f"nada publicado en las últimas {ch['maxHoras']} horas")
        return {**out, "kind": "episodes", "maxHoras": float(ch["maxHoras"]), "items": items}
    if ch["modo"] == "tele":
        items = mix(lists)
        if ch.get("barajar"):
            random.Random(7).shuffle(items)
        return {**out, "kind": "linear", "items": items}
    live = [s for s in src if s["plain"] and s["type"] == "channel"]
    rest = [s for s in src if s not in live]
    if live and not rest:
        return {**out, "kind": "latest", "ids": [s["id"] for s in live]}
    filtered = [f for f in ch["fuentes"] if f.get("min") or f.get("max") or f.get("contiene") or f.get("excluir")]
    if live and all(f.get("contiene") and not f.get("min") and not f.get("max") for f in filtered):
        return {**out, "kind": "latest", "ids": [s["id"] for s in live], "recap": [v["id"] for v in mix([s["vids"] for s in rest])[:3]]}
    return {**out, "kind": "episodes", "items": mix(lists)}

CACHE_PATH = ROOT / "fuentes-cache.json"
CACHE = json.loads(CACHE_PATH.read_text("utf8")) if CACHE_PATH.exists() else {}

def main():
    config = json.loads((ROOT / "canales.json").read_text("utf8"))
    path = ROOT / "data.json"
    old = json.loads(path.read_text("utf8")) if path.exists() else {}
    # Lo anterior se busca por nombre: al reordenar canales en Ajustes cambian los números.
    previous = {c["name"]: c for c in old.get("channels", [])}
    from concurrent.futures import ThreadPoolExecutor
    ordered = sorted(config, key=lambda c: c["num"])
    def safe(ch):
        try:
            return build(ch), None
        except Exception as e:
            return None, e
    # Varios canales a la vez: con muchas fuentes, de uno en uno tardaba más de diez minutos.
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(safe, ordered))
    channels, failed = [], 0
    for ch, (built, err) in zip(ordered, results):
        if built:
            channels.append(built)
            print(ch["num"], ch["name"], built["kind"], len(built.get("items", built.get("ids", []))))
        else:
            failed += 1
            print(f"{ch['num']}: error, conservo lo anterior: {err}", file=sys.stderr)
            if ch["name"] in previous:
                channels.append({**previous[ch["name"]], "num": ch["num"], "name": ch["name"], "hours": ch.get("hours", [])})
    # Cada vídeo, en un solo canal: el de número más bajo donde aparece.
    taken = set()
    for c in channels:
        if c.get("items"):
            own = [v for v in c["items"] if v["id"] not in taken]
            if own:
                c["items"] = own
            taken.update(v["id"] for v in c["items"])
    keep = {f["url"] for ch in config for f in ch["fuentes"]}
    CACHE_PATH.write_text(json.dumps({k: v for k, v in CACHE.items() if k in keep}, ensure_ascii=False) + "\n", "utf8")
    if channels:
        path.write_text(json.dumps({"channels": channels}, ensure_ascii=False, indent=0) + "\n", "utf8")
    return 1 if failed == len(config) else 0

if __name__ == "__main__":
    sys.exit(main())
