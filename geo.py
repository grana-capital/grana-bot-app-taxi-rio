"""Address search (ArcGIS and OpenStreetMap: TAXI.RIO's own search only exists inside its phone app) and street comparison."""
from __future__ import annotations

import http.client
import json
import math
import re
import unicodedata
import urllib.parse
import urllib.request

CENTER = (-22.93, -43.3)      # Rio: only a preference, whoever says where TAXI.RIO works is TAXI.RIO
REGION_M = 90_000
SAME_M = 400
AGENT = "grana-bot-app-taxi-rio (+https://github.com/grana-capital/grana-bot-app-taxi-rio)"
TYPES = {"r": "rua", "av": "avenida", "tv": "travessa", "trav": "travessa", "pc": "praca", "pca": "praca", "estr": "estrada",
         "est": "estrada", "rod": "rodovia", "al": "alameda", "lad": "ladeira", "lgo": "largo", "bc": "beco"}
KINDS = {*TYPES.values(), "beco", "via", "viela", "praia", "parque"}
SHORT = {"dr": "doutor", "dra": "doutora", "prof": "professor", "profa": "professora", "gen": "general", "gal": "general",
         "sen": "senador", "pres": "presidente", "eng": "engenheiro", "alm": "almirante", "mal": "marechal", "cel": "coronel",
         "cap": "capitao", "ten": "tenente", "dep": "deputado", "min": "ministro", "gov": "governador", "s": "sao",
         "sto": "santo", "sta": "santa", "n": "nossa", "sra": "senhora", "vis": "visconde", "br": "barao", "cons": "conselheiro"}


def meters(a: dict, b: dict) -> float:
    dy = (a["lat"] - b["lat"]) * 111_320
    dx = (a["lng"] - b["lng"]) * 111_320 * math.cos(math.radians(a["lat"]))
    return math.hypot(dx, dy)


def plain(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(t).lower()) if not unicodedata.combining(c))


def _street(segment: str) -> tuple[str, frozenset]:
    words = [w for w in re.findall(r"[a-z]+|\d+", plain(segment))]
    kind = ""
    if words and TYPES.get(words[0], words[0]) in KINDS and len(words) > 1:
        kind = TYPES.get(words[0], words[0])
        words = words[1:]
    while len(words) > 1 and words[-1].isdigit():      # house number; "rua 7" keeps its name
        words.pop()
    return kind, frozenset(SHORT.get(w, w) for w in words if w not in ("de", "da", "do", "das", "dos", "e"))


def same_street(asked: str, seen: str) -> bool:
    """True when some part of `seen` is the street in `asked`. In doubt, False: the person is asked."""
    kind, name = _street(asked)
    for part in re.split(r",| - ", seen):
        k, n = _street(part)
        if name and n and (not kind or not k or kind == k) and (
                n == name or min(len(n), len(name)) >= 2 and (n <= name or name <= n)):
            return True
    return False


def _get(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=12) as r:
        return json.loads(r.read())


def _arcgis(q: str) -> list:
    d = _get("https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates?" + urllib.parse.urlencode(
        {"f": "json", "SingleLine": q, "countryCode": "BRA", "maxLocations": 5, "location": f"{CENTER[1]},{CENTER[0]}",
         "outFields": "Addr_type,LongLabel,StAddr,City"}))
    out = []
    for c in d.get("candidates") or []:
        a = c["attributes"]
        kind = a.get("Addr_type")
        name = re.sub(r"(, \d{5}(-\d{3})?)?(, BRA)?$", "", a.get("LongLabel") or c["address"]).replace("Rio De Janeiro", "Rio de Janeiro")
        out.append({"name": name, "lat": c["location"]["y"], "lng": c["location"]["x"], "city": a.get("City") or "",
                    "street": a.get("StAddr") or "" if kind != "POI" else "",
                    "exact": kind in ("PointAddress", "StreetAddress", "Subaddress", "POI") and c["score"] >= 90})
    return out


def _osm(q: str) -> list:
    out = []
    asked = re.findall(r"\b\d{1,5}\b", re.split(r"\d{5}-?\d{3}", q)[0])
    for c in _get("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
            {"q": q, "format": "jsonv2", "limit": 4, "countrycodes": "br", "addressdetails": 1})):
        a = c.get("address") or {}
        road, number, city = a.get("road") or "", a.get("house_number") or "", a.get("city") or a.get("town") or a.get("municipality") or ""
        area = c.get("category") in ("highway", "boundary", "place", "landuse") and not number
        line = ", ".join(x for x in (road, number) if x)
        parts = [c.get("name") or "", line, a.get("suburb") or "", city]
        out.append({"name": ", ".join(dict.fromkeys(p for p in parts if p)) or c.get("display_name", ""), "lat": float(c["lat"]),
                    "lng": float(c["lon"]), "city": city, "street": road if number else "",
                    "exact": not area and (number in asked if asked else True)})
    return out


def _all(q: str) -> list:
    out, failed = [], 0
    for source in (_arcgis, _osm):
        try:
            out += source(q)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            failed += 1
    if failed == 2:
        raise OSError("address search")
    return out


def search(text: str) -> list:
    """Candidates [{name, street, lat, lng, city, exact}], best first. Prefers Rio unless the text names another city."""
    here = lambda c: meters(c, {"lat": CENTER[0], "lng": CENTER[1]}) < REGION_M  # noqa: E731
    found = _all(text)
    near = [c for c in found if here(c)]
    if any(c["exact"] for c in near):
        return near
    away = [c for c in found if not here(c) and c["exact"] and c["city"] and plain(c["city"]) in plain(text)]
    if away:
        return away
    if not re.search(r"rio de janeiro|niteroi", plain(text)):
        near = [c for c in _all(text + ", Rio de Janeiro, RJ") if here(c)] or near
    return near
