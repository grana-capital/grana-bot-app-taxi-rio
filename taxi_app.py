"""TAXI.RIO app: quote, cards, order and ride following, inside the user's machine.

The bot's tools only quote and post cards. What orders or cancels a taxi is the person's tap (the `card` service).
That holds on the normal path: the bot's terminal runs as the same system user and can reach these files.

An order is sent once and never repeated. ride.json is written before the POST, so whoever comes next (a restart, a
reload) knows an order may exist and asks the API instead of ordering again.
"""
from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
import time
from pathlib import Path

from . import geo
from .feed import Feed
from grana_kit import Store
from .taxi_api import FINDING, FINISHED, IN_RACE, NONE, WAITING, Api, SessionExpired, TaxiError, Unreachable, said

DISCOUNTS = {0: ("59c424f09c4b6aa933bbed93", "Tarifa Normal"), 10: ("59c424f09c4b6aa933bbed94", "10%"),
             20: ("59c424f09c4b6aa933bbed95", "20%"), 30: ("59c424f09c4b6aa933bbed96", "30%"),
             40: ("59c424f09c4b6aa933bbed97", "40%")}
# paid straight to the driver; the card saved in TAXI.RIO (5) and corporate (4, 6) stay out on purpose
PAYMENTS = {10: "Pix ao taxista", 1: "Dinheiro", 2: "Crédito na maquininha", 3: "Débito na maquininha"}
PAY_WORDS = {"pix": 10, "dinheiro": 1, "credito": 2, "debito": 3}
CARD_TTL = QUOTE_TTL = 600
SLACK = 100                 # cents: a rise accepted without a new tap; the caps still apply
DAY = 86_400
FOLLOW_MAX = 5 * 3600
HEARTBEAT = 20
NEAR_M = 250
BLIND = 120                 # seconds without reading the state: enough for a ride to have come and gone unseen
OTHER_STREET = "No mapa do TAXI.RIO, o destino cai em outra rua. Confira o desembarque."
STATUS = {FINDING: "Procurando taxista", WAITING: "Táxi a caminho", IN_RACE: "Em corrida", 113: "Finalizada", 114: "Finalizada"}


def brl(cents) -> str:
    if not isinstance(cents, int):
        return ""
    t = f"{cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return "R$ " + (t[:-3] if t.endswith(",00") else t)


def to_cents(v) -> int | None:
    """'35', '35.5', 'R$ 22,38', 'R$ 1.234,56' -> cents."""
    t = re.sub(r"[^\d.,]", "", str(v if v is not None else ""))
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        return round(float(t) * 100)
    except ValueError:
        return None


def discount_name(d: int) -> str:
    return f"{d}% de desconto" if d else "Tarifa normal"


def shape(v, depth: int = 0):
    """Keys and types of an answer, never the values."""
    if isinstance(v, dict) and depth < 6:
        return {(k if re.fullmatch(r"[A-Za-z_][A-Za-z_]{0,39}", str(k)) else "*"): shape(x, depth + 1) for k, x in list(v.items())[:60]}
    if isinstance(v, list):
        return [shape(v[0], depth + 1)] if v else []
    return type(v).__name__


def active(status: int) -> bool:
    return status != NONE and status not in FINISHED


class Taxi:
    # seconds; the tests shorten them
    FIND_EVERY, FOLLOW_EVERY, GRACE, ORDER_WAIT, FIND_MIN, SETTLE, RETRY = 5, 9, 15, 50, 20, 2, 15

    def __init__(self, base: Path, api: Api, *, say, wake, log=lambda **k: None, search=geo.search, feed=Feed):
        """say(text, card=None, cid="", notify=False) -> {id}. wake() keeps the machine up for a minute."""
        self.base, self.api, self.say, self.wake, self.log, self.search, self.feed = Path(base), api, say, wake, log, search, feed
        f = lambda n: Store(self.base / n)  # noqa: E731
        self.quotes, self.cards, self.done = f("quotes.json"), f("cards.json"), f("done.json")
        self.ledger, self.ride_file, self.places, self.shapes = f("orders.json"), f("ride.json"), f("places.json"), f("shapes.json")
        self.after = f("after.json")
        self._tap, self._hist = threading.Lock(), (0.0, None)

    # -- state ----------------------------------------------------------------------------------------
    def caps(self) -> tuple[int, int] | None:
        """(per ride, per 24 h) in cents. Both, and the ride within the day; otherwise the app only quotes."""
        try:
            c = json.loads((self.base / "config.json").read_text("utf-8"))      # read at every order: a new cap is valid at once
            ride, day = int(c.get("ride_cap") or 0), int(c.get("daily_cap") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return (ride * 100, day * 100) if 0 < ride <= day else None

    def spent(self) -> int:
        return sum(o["cents"] for o in self.ledger.read().values() if time.time() - o["ts"] < DAY)

    def state(self) -> dict:
        s, caps = self.api.session(), self.caps()
        return {"connected": bool(s), "name": (s or {}).get("n") or "", "per_ride": brl(caps[0]) if caps else "",
                "per_day": brl(caps[1]) if caps else "", "used_24h": brl(self.spent()), "can_request": bool(s and caps)}

    def learn(self, name: str, answer) -> None:
        """Keeps the format of what nobody had seen from this API, without the values, to fix the code later."""
        try:
            s = shape(answer)
            t = json.dumps(s, sort_keys=True)

            def fn(d):
                L = d.setdefault(name, [])
                if len(d) <= 40 and len(L) < 6 and t not in [json.dumps(x, sort_keys=True) for x in L]:
                    L.append(s)
            self.shapes.update(fn)
        except (OSError, ValueError, TypeError) as e:
            self.log(event="taxi_shape_error", reason=type(e).__name__)

    def _after(self, st: int, start: bool = False) -> None:
        """What state the account shows once a ride ends, and when it changes. Nobody had seen it; no personal data."""
        try:
            L = self.after.read().get("states") or []
            if start or L and L[-1][1] != st and len(L) < 12:
                self.after.put("states", [*([] if start else L), [int(time.time()), st]])
        except (OSError, ValueError, TypeError) as e:
            self.log(event="taxi_after_error", reason=type(e).__name__)

    def leave_warning(self) -> str:
        """What the person must know before disconnecting or removing the app. From disk: it works with TAXI.RIO down."""
        now = {"ordering": "Um táxi está sendo pedido agora.", "finding": "O TAXI.RIO está procurando um táxi para você.",
               "waiting": "Há um táxi a caminho.", "in_race": "Você está em corrida."}.get(self.ride_file.read().get("phase"))
        return f"{now} Se você desconectar ou remover, o Grana Smart para de acompanhar e de avisar. Isso não cancela o táxi: siga ou cancele pelo app do TAXI.RIO." if now else ""

    def disconnect(self) -> dict:
        """Deletes the session. The order log stays: otherwise reconnecting would reset the 24 h cap."""
        self.api.forget()
        for f in (self.ride_file, self.cards, self.quotes):
            f.clear()
        self._hist = (0.0, None)
        return {"connected": False}

    # -- quote ----------------------------------------------------------------------------------------
    def _place(self, text: str, what: str) -> dict:
        """{name, street, lat, lng}. Saved place, "lat,lng", "lat,lng|Name" or an address. In doubt, asks."""
        text = " ".join(str(text or "").split())
        if not text:
            raise TaxiError("missing", f"Falta {what}.")
        saved = self.places.read().get(geo.plain(text))
        if saved:
            return dict(saved)
        if geo.plain(text) in ("casa", "minha casa", "trabalho", "meu trabalho"):
            raise TaxiError("place_not_saved", f"“{text}” ainda não está salvo neste app. Peça o endereço completo.")
        if m := re.fullmatch(r"(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*(?:\|(.*))?", text):
            name = (m[3] or "").strip()
            first = name.split(",")[0]
            return {"name": name, "lat": float(m[1]), "lng": float(m[2]), "street": first if geo._street(first)[0] else ""}
        try:
            found = self.search(text)
        except OSError:
            raise TaxiError("search_failed", "A busca de endereços não respondeu agora. Tente de novo em instantes.") from None
        exact = [c for c in found if c["exact"]]
        if not exact:
            raise TaxiError("place_vague", f"Não achei o ponto exato de “{text}”. Peça rua, número e bairro, ou a localização.",
                            similar=[c["name"] for c in found[:3]])
        places = []
        for c in exact:
            if all(geo.meters(c, p) > geo.SAME_M for p in places):
                places.append(c)
        if len(places) > 1:
            raise TaxiError("place_ambiguous", f"Há mais de um lugar para “{text}”. Pergunte qual é e repita com o point dele.",
                            choices=[{"name": p["name"], "point": f"{p['lat']:.6f},{p['lng']:.6f}|{p['name']}"} for p in places[:4]])
        near = [c for c in exact if c["street"] and geo.meters(c, exact[0]) <= geo.SAME_M]
        best = near[0] if near else exact[0]
        return {**{k: best[k] for k in ("name", "street", "lat", "lng")},
                "others": [{k: c[k] for k in ("name", "street", "lat", "lng")} for c in near[1:4]]}

    def _seen(self, p: dict) -> str:
        j = self.api.ok("GET", f"/maps/geocode/reverse?lat={p['lat']}&lng={p['lng']}", timeout=10)
        s = str(j.get("formattedAddress") or "") if isinstance(j, dict) else ""
        n = str(j.get("number") or "") if s else ""
        return f"{s}, {n}" if n and n not in s else s

    def _check_pickup(self, p: dict) -> dict:
        """The street TAXI.RIO sees at the point must be the street asked. Tries the other source's point before asking."""
        first = ""
        for c in [p, *p.pop("others", [])]:
            seen = self._seen(c)
            first = first or seen
            if not c["name"]:
                c["name"] = seen
            if seen and (not c["street"] or geo.same_street(c["street"], seen)):
                return {**c, "seen": seen}
        if not first:
            raise TaxiError("pickup_unknown", "O TAXI.RIO não reconheceu o ponto de embarque. Peça outra referência ou a localização.")
        raise TaxiError("pickup_elsewhere", f"O ponto de “{p['name']}” cai em {first} no mapa do TAXI.RIO. Pergunte onde a pessoa vai embarcar.",
                        seen=first, point=f"{p['lat']:.6f},{p['lng']:.6f}")

    def _check_dropoff(self, p: dict) -> dict:
        """The street TAXI.RIO sees at the destination goes to the card: the name may be the bot's words, the point is what counts."""
        first, state = "", "ok"
        for c in [p, *p.pop("others", [])]:
            try:
                seen = self._seen(c)
            except SessionExpired:
                raise
            except TaxiError:
                state = "unread"
                break
            first = first or seen
            if seen and c["street"] and geo.same_street(c["street"], seen):
                return {**c, "seen": seen}
        if not first:
            return {**p, "name": p["name"] or "Ponto no mapa",
                    "seen": "Não consegui conferir a rua no mapa do TAXI.RIO" if state == "unread" else "O mapa do TAXI.RIO não reconheceu este ponto"}
        return {**p, "name": p["name"] or first, "seen": first, "other_street": bool(p["street"])}

    def _pickup_points(self, p: dict, chosen: str) -> dict:
        """Airports have official pickup points: the person says which."""
        try:
            st, j = self.api.call("GET", f"/pickupPoints/byPosition?lat={p['lat']}&lng={p['lng']}", timeout=10)
        except Unreachable:
            st, j = 0, {}
        raw = j.get("pickupPoints") if isinstance(j, dict) and st == 200 else None
        points = []
        for i, x in enumerate(raw if isinstance(raw, list) else []):
            try:
                name = next((str(x[k]) for k in ("name", "title", "description", "formattedAddress", "address") if x.get(k)), f"Ponto {i + 1}")
                q = x.get("position") if isinstance(x.get("position"), dict) else x
                points.append({"id": str(x.get("pickupPointId") or x["_id"]), "name": name, "lat": float(q["lat"]), "lng": float(q["lng"])})
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        if raw:
            self.learn("pickupPoints", j)
        if st == 0 or st >= 500 or raw and not points:
            return {**p, "warning": "Não consegui conferir se há ponto de embarque oficial neste lugar."}
        if not points:
            return p
        one = next((x for x in points if chosen and geo.plain(chosen) in (geo.plain(x["id"]), geo.plain(x["name"]))), None)
        if not one:
            raise TaxiError("pickup_point_needed", "Este lugar tem pontos de embarque oficiais. Pergunte em qual e repita com pickup_point.",
                            points=[{"id": x["id"], "name": x["name"]} for x in points[:12]])
        return {**p, "name": f"{one['name']}, {p['name']}", "lat": one["lat"], "lng": one["lng"], "point_id": one["id"], "street": ""}

    def _payment(self, asked: str) -> int:
        me = self.api.me()
        listed = [x.get("pindex") for x in me.get("listEligiblePaymentMethods") or [] if isinstance(x, dict)]
        allowed = [k for k in PAYMENTS if not listed or k in listed]
        names = [PAYMENTS[k] for k in allowed]
        if asked:
            words = geo.plain(asked)
            hits = [k for w, k in PAY_WORDS.items() if w in words and k in allowed]
            if len(hits) == 1:
                return hits[0]
            raise TaxiError("payment_undefined", "Escolha uma destas formas, pagas direto ao taxista: " + ", ".join(names) + ".", methods=names)
        default = (me.get("associatedPaymentMethod") or {}).get("pindex")
        if default in allowed:
            return default
        raise TaxiError("payment_undefined", "A conta não tem uma forma de pagamento ao taxista escolhida. Pergunte qual: " + ", ".join(names) + ".",
                        methods=names)

    def _fares(self, q: dict) -> dict:
        """{discount: {cents, drivers, cars}}"""
        o = {"formattedAddress": q["pickup"]["name"], "position": {k: q["pickup"][k] for k in ("lat", "lng")}}
        if q["pickup"].get("point_id"):
            o["pickupPointId"] = q["pickup"]["point_id"]
        r = self.api.ok("POST", "/races/fares", {"origin": o, "destination": self._point(q["dropoff"]), "cityId": q["city"]["id"],
                                                 "associatedPaymentMethod": {"pindex": q["payment"], "paymentId": None}})
        ids, out = {v[0]: k for k, v in DISCOUNTS.items()}, {}
        for t in r if isinstance(r, list) else []:
            c = to_cents(t.get("estimatedPrice"))
            if t.get("id") in ids and c:
                out[ids[t["id"]]] = {"cents": c, "drivers": t.get("amountOfDrivers"), "cars": t.get("numberOfCars")}
        return dict(sorted(out.items()))

    @staticmethod
    def _point(p: dict) -> dict:
        return {"formattedAddress": p["name"], "position": {"lat": p["lat"], "lng": p["lng"]}}

    def quote(self, pickup: str, dropoff: str, payment: str = "", pickup_point: str = "") -> dict:
        if not self.api.session():
            raise SessionExpired()
        o, d = self._place(pickup, "a origem"), self._place(dropoff, "o destino")
        st, city = self.api.call("POST", "/aboutme/getMyOriginCity", {"lat": o["lat"], "lng": o["lng"]}, timeout=10)
        if st >= 500:
            raise Unreachable()
        if st >= 300 or not isinstance(city, dict) or not city.get("cityId"):
            raise TaxiError("not_served", "O TAXI.RIO não atende nesse ponto de partida.")
        with_point = self._pickup_points(o, pickup_point)
        o = {**self._check_pickup(with_point)}
        d = self._check_dropoff(d)
        if geo.meters(o, d) < 100:
            raise TaxiError("same_place", "A origem e o destino são o mesmo lugar.")
        q = {"created": time.time(), "pickup": o, "dropoff": d, "city": {"id": city["cityId"], "name": city.get("name") or ""},
             "payment": self._payment(payment)}
        fares = self._fares(q)
        if not fares:
            raise TaxiError("no_fares", "O TAXI.RIO não mostrou preço para esse trajeto. Ele pode não atender o destino.")
        q["fares"] = {str(k): v["cents"] for k, v in fares.items()}
        try:
            r = self.api.ok("GET", f"/races/getRouteDetails?origin={o['lat']},{o['lng']}&destination={d['lat']},{d['lng']}")
            if isinstance(r, dict) and r.get("polyline"):
                q["route"] = {"polyline": str(r["polyline"]), "km": float(r["distance"]), "s": float(r["duration"])}
        except SessionExpired:
            raise
        except (TaxiError, KeyError, TypeError, ValueError):
            pass                      # optional in the order
        qid = secrets.token_hex(3)

        def fn(x):
            for k in [k for k, v in x.items() if time.time() - v["created"] > QUOTE_TTL]:
                del x[k]
            x[qid] = q
        self.quotes.update(fn)
        return {"quote_id": qid, "pickup": o["name"], "pickup_street_on_taxi_rio_map": o["seen"], "dropoff": d["name"],
                "dropoff_street_on_taxi_rio_map": d["seen"], "payment": PAYMENTS[q["payment"]],
                **({"warning": w} if (w := " ".join(x for x in (o.get("warning"), OTHER_STREET if d.get("other_street") else "") if x)) else {}),
                **({"route": f"{q['route']['km']:.1f} km, {round(q['route']['s'] / 60)} min".replace(".", ",", 1)} if q.get("route") else {}),
                "options": [{"discount": k, "name": discount_name(k), "estimate": "cerca de " + brl(v["cents"]),
                             "taxis_accepting": v["drivers"], "cars_near": v["cars"]} for k, v in fares.items()],
                "notice": "Estimativa: o valor final é o do taxímetro. Desconto maior tem menos taxistas. Quem escolhe é a pessoa."}

    def save_place(self, name: str, address: str) -> dict:
        key = geo.plain(" ".join(name.split()))[:40]
        if not key:
            raise TaxiError("missing", "Falta o nome do lugar.")
        if not address.strip():
            return {"removed": bool(self.places.pop(key))}
        p = self._check_pickup(self._place(address, "o endereço"))
        self.places.put(key, {k: p[k] for k in ("name", "street", "lat", "lng")})
        return {"saved": key, "address": p["name"], "street_on_taxi_rio_map": p["seen"]}

    # -- cards ----------------------------------------------------------------------------------------
    def card(self, pid: str, c: dict, state: str = "", result: str = "", notice: str = "") -> dict:
        """The summary the person decides on. It comes from what was stored, never from the model's words."""
        if c["kind"] == "cancel":
            rows = [["Táxi", c["taxi"]]] if c.get("taxi") else []
            note = "O TAXI.RIO não informa se cobra taxa ou aplica alguma punição por cancelar" + (
                " depois que um taxista aceitou." if c.get("taxi") else ".")
            title, high, buttons = "Cancelar o táxi?", "", (("yes", "Cancelar táxi"), ("no", "Manter táxi"))
        else:
            q = c["quote"]
            rows = [["De", q["pickup"]["name"]], ["Para", q["dropoff"]["name"]], ["Desconto", f"{c['discount']}%" if c["discount"] else "Nenhum"],
                    ["Pagamento", PAYMENTS[q["payment"]]]]
            if q["pickup"].get("seen") and not q["pickup"].get("street") and q["pickup"]["seen"] != q["pickup"]["name"]:
                rows.insert(1, ["Embarque", q["pickup"]["seen"]])
            to = q["dropoff"]
            if to.get("seen") and (to.get("other_street") or not to.get("street")) and to["seen"] != to["name"]:
                rows.insert([r[0] for r in rows].index("Para") + 1, ["Desembarque", to["seen"]])
            if to.get("other_street") and not result:
                notice = " ".join(x for x in (notice, OTHER_STREET) if x)
            note = ("O valor final é o do taxímetro e pode passar da estimativa e dos seus tetos, que valem só sobre ela. "
                    "Você paga direto ao taxista. Se a estimativa subir até R$ 1 no toque, o táxi é chamado mesmo assim.")
            title, high, buttons = "Táxi, " + discount_name(c["discount"]).lower(), "cerca de " + brl(c["cents"]), (
                ("yes", "Chamar o táxi"), ("no", "Não chamar"))
        return {"id": pid, "title": title, "highlight": high, "rows": rows, "note": note, "notice": notice,
                "buttons": [{"action": a, "label": t, "primary": a == "yes"} for a, t in buttons],
                "expires": int(c["created"]) + CARD_TTL, "state": state, "result": result}

    def _new_card(self, c: dict, cid: str = "", notice: str = "") -> tuple[str, dict]:
        pid, c = secrets.token_urlsafe(12), {**c, "created": time.time(), "cid": cid}

        def fn(d):
            for k in [k for k, v in d.items() if time.time() - v["created"] > CARD_TTL]:
                del d[k]
            d[pid] = c
        self.cards.update(fn)
        return pid, self.card(pid, c, notice=notice)

    def _post_card(self, c: dict, text: str, cid: str = "", notice: str = "") -> None:
        pid, view = self._new_card(c, cid, notice)
        got = str(self.say(text, card=view, cid=cid).get("id") or "")
        self.cards.update(lambda d: d[pid].update(cid=got) if pid in d and got else None)

    def _within_caps(self, cents: int, reserve: str = "") -> None:
        """Raises when over a cap. With `reserve`, takes the amount from the 24 h in the same step."""
        caps = self.caps()
        if not caps:
            raise TaxiError("no_caps", "Para chamar táxi preciso dos dois tetos, por corrida e por 24 horas. Defina em Apps → TAXI.RIO.")

        def fn(d):
            for k in [k for k, o in d.items() if time.time() - o["ts"] > 2 * DAY]:
                del d[k]
            used = sum(o["cents"] for o in d.values() if time.time() - o["ts"] < DAY)
            if cents > caps[0]:
                return f"A estimativa de {brl(cents)} passa do seu teto por corrida, de {brl(caps[0])}."
            if used + cents > caps[1]:
                return f"Com esta estimativa de {brl(cents)}, os pedidos das últimas 24 horas passam do seu teto de {brl(caps[1])}."
            if reserve:
                d[reserve] = {"ts": time.time(), "cents": cents}
            return ""
        if why := self.ledger.update(fn):
            raise TaxiError("over_cap", why)

    def _no_ride_on(self) -> None:
        job = self.ride_file.read()
        if job.get("phase") and job["phase"] != "closing" or active(self.api.race()["statusId"]):
            raise TaxiError("ride_active", "Já existe um táxi pedido ou uma corrida em andamento nesta conta. Não peço outro.")

    def request(self, quote_id: str, discount) -> dict:
        """Posts the card. Never orders: there is no confirm here."""
        q = self.quotes.read().get(str(quote_id).strip())
        if not q or time.time() - q["created"] > QUOTE_TTL:
            raise TaxiError("quote_expired", "Essa cotação venceu. Cote de novo.")
        m = re.fullmatch(r"\s*(\d{1,2})\s*%?\s*", str(discount))
        k = int(m[1]) if m else -1
        if str(k) not in q["fares"]:
            raise TaxiError("discount", "Escolha um dos descontos que a cotação mostrou.", discounts=[int(x) for x in q["fares"]])
        self._within_caps(q["fares"][str(k)])
        self._no_ride_on()
        self._post_card({"kind": "order", "quote": q, "discount": k, "cents": q["fares"][str(k)]}, "Confira o táxi e decida no cartão.")
        return {"preview": True, "expires_s": CARD_TTL,
                "notice": "Nenhum táxi foi chamado. O cartão está na conversa do app: só o toque da pessoa chama o táxi."}

    def cancel(self) -> dict:
        """Posts the cancellation card. Never cancels."""
        if self.ride_file.read().get("phase") == "ordering":
            raise TaxiError("ordering", "O pedido está sendo enviado agora. Espere alguns segundos e peça de novo.")
        r = self.api.race()
        self._can_cancel(r)
        self._post_card({"kind": "cancel", "taxi": self._taxi(r), "status": r["statusId"]}, "Decida no cartão se quer cancelar o táxi.")
        return {"preview": True, "expires_s": CARD_TTL, "notice": "Nada foi cancelado. O cartão está na conversa do app: só o toque da pessoa cancela."}

    @staticmethod
    def _can_cancel(r: dict) -> None:
        if not active(r["statusId"]):
            raise TaxiError("no_ride", "Não há táxi pedido nem corrida em andamento.")
        if r["statusId"] == IN_RACE:
            raise TaxiError("started", "A corrida já começou. Combine a parada com o taxista.")

    def _taxi(self, r: dict) -> str:
        v = self.view(r)
        return ", ".join(x for x in (v["driver"], v["vehicle"], v["plate"]) if x)

    # -- the tap --------------------------------------------------------------------------------------
    def tap(self, pid: str, action: str) -> dict:
        """The ONLY door that orders or cancels. Called by the person's tap on the card, never by the model."""
        with self._tap:
            if old := self.done.read().get(pid):          # tapped again: same result, no second action
                return old["card"]
            c = self.cards.pop(pid) if pid else None        # atomic: one tap gets through, also between two copies of the plugin
            if not c or time.time() - c["created"] > CARD_TTL:
                return self.card(pid, c or {"kind": "cancel", "created": 0}, result="Este cartão venceu ou já foi usado. "
                                 "Se você já tinha tocado nele, confira a corrida antes de pedir outra.") | ({} if c else {"title": "Cartão vencido", "note": ""})
            if action != "yes":
                state, text = "", "Nenhum táxi foi chamado." if c["kind"] == "order" else "O táxi continua."
            else:
                try:
                    new, state, text = (self._order if c["kind"] == "order" else self._do_cancel)(pid, c)
                    if new:
                        return new
                except TaxiError as e:
                    state, text = "error", e.message
                    if c["kind"] == "order":
                        text += " Nenhum táxi foi chamado."
                    self.log(event="taxi_tap_refused", kind=c["kind"], reason=e.code)
            return self._finish_card(pid, c, state, text)

    def _finish_card(self, pid: str, c: dict, state: str, text: str) -> dict:
        view = self.card(pid, c, state, text)

        def fn(d):
            for k in [k for k, v in d.items() if time.time() - v["created"] > DAY]:
                del d[k]
            d[pid] = {"created": time.time(), "card": view}
        self.done.update(fn)
        return view

    def _order(self, pid: str, c: dict) -> tuple[dict | None, str, str]:
        q, k = c["quote"], c["discount"]
        self._no_ride_on()
        now = self._fares(q).get(k)
        if not now:
            raise TaxiError("discount", "O TAXI.RIO não oferece mais esse desconto agora. Peça outra cotação.")
        if now["cents"] > c["cents"] + SLACK:
            self._within_caps(now["cents"])
            _, new = self._new_card({**c, "cents": now["cents"]}, c["cid"], "A estimativa subiu. Confira o valor novo.")
            return new, "", ""
        oid = secrets.token_hex(6)
        self._within_caps(now["cents"], reserve=oid)
        rose = f"A estimativa ficou em {brl(now['cents'])}. " if now["cents"] > c["cents"] else ""
        c = {**c, "cents": now["cents"]}
        job = {"id": oid, "owner": secrets.token_hex(6), "phase": "ordering", "started": time.time(), "pid": pid, "card": c, "cid": c["cid"], "outbox": []}

        def claim(d):
            if d.get("phase") and d["phase"] != "closing":
                return False
            d.clear()
            d.update(job)
            return True
        if not self.ride_file.update(claim):
            self.ledger.pop(oid)
            raise TaxiError("ride_active", "Já existe um táxi sendo pedido.")
        self.log(event="taxi_order", order=oid, discount=k, cents=now["cents"])
        threading.Thread(target=self._send_and_follow, args=(job,), daemon=True, name="taxi-ride").start()
        return None, "ok", rose + "Procurando taxista. Leva cerca de um minuto, e eu aviso aqui."

    def _body(self, c: dict) -> dict:
        q = c["quote"]
        did, fare = DISCOUNTS[c["discount"]]
        b = {"geoLocationData": {"origin": self._point(q["pickup"]), "destination": self._point(q["dropoff"])},
             "associatedPaymentMethod": {"pindex": q["payment"], "paymentId": None}, "raceDiscount": {"id": did, "fare": fare},
             "city": {"cityId": q["city"]["id"], "cityName": q["city"]["name"]}}
        if r := q.get("route"):
            b["routeOriginDestination"] = {"polyline": r["polyline"], "distance": {"text": f"{r['km']:.1f} km", "value": round(r["km"] * 1000)},
                                           "duration": {"text": f"{round(r['s'] / 60)} minutos", "value": round(r["s"])}}
        return b

    def _send_and_follow(self, job: dict) -> None:
        with self._awake():
            r = {"phase": "finding", "sent": time.time(), "wait": 60}
            try:
                try:
                    r["last"] = self._history(8)[0]["id"]      # tells this ride apart if the order comes back without an id
                except (TaxiError, IndexError):
                    pass
                st, j = self.api.call("POST", "/races/create", self._body(job["card"]))     # once. Never in a loop, never again
                self.learn(f"create {st}", j)
                self.log(event="taxi_create", order=job["id"], http=st)
                j = j if isinstance(j, dict) else {}
                if j.get("raceId"):
                    r["race"] = str(j["raceId"])
                if st in (200, 202):
                    r["wait"] = min(180, max(1, int(to_cents(j.get("timeOut")) or 6000) // 100))
                elif 400 <= st < 500 and st != 402:           # refused, but only the API's state proves it
                    r.update(doubt="short", said=said(j))
                else:
                    r["doubt"] = "long"
            except SessionExpired:
                r.update(doubt="session")
            except TaxiError:
                r["doubt"] = "long"
            except Exception as e:       # whatever it was, the order may be out there
                r["doubt"] = "long"
                self.log(event="taxi_create_error", reason=type(e).__name__)
            # by order, not by owner: a new copy of the plugin may already be following this
            self.ride_file.update(lambda d: d.update(r) if d.get("id") == job["id"] and d.get("phase") == "ordering" else None)
            self._follow(job["owner"])

    # -- cancellation ---------------------------------------------------------------------------------
    def _do_cancel(self, pid: str, c: dict) -> tuple[dict | None, str, str]:
        r = self.api.race()
        self._can_cancel(r)
        if r["statusId"] == WAITING and c["status"] != WAITING:
            _, new = self._new_card({**c, "taxi": self._taxi(r), "status": WAITING}, c["cid"], "Um taxista aceitou enquanto isso. Quer mesmo cancelar?")
            return new, "", ""
        self.ride_file.update(lambda d: d.update(cancelled=True) if d.get("phase") else None)     # the follower stays quiet
        ok, text = self._stop()
        if ok:
            return None, "ok", "Táxi cancelado. Não ficou corrida ativa."
        self.ride_file.update(lambda d: d.pop("cancelled", None) if d.get("phase") else None)
        return None, "error", f"NÃO consegui confirmar o cancelamento.{text} Confira e cancele no app do TAXI.RIO."

    def _stop(self) -> tuple[bool, str]:
        """POST cancel once and prove by the state that no ride was left."""
        text = ""
        try:
            st, j = self.api.call("POST", "/races/cancel")
            self.learn(f"cancel {st}", j)
            text = said(j) if st >= 300 else ""
        except Unreachable:
            pass
        for i in range(5):
            try:
                if not active(self.api.race()["statusId"]):
                    return True, ""
            except SessionExpired:
                break
            except TaxiError:
                pass
            time.sleep(self.SETTLE)
        return False, text

    # -- ride -----------------------------------------------------------------------------------------
    @staticmethod
    def view(r: dict) -> dict:
        """The ride as the person reads it. Field names of an accepted ride come from the contract: none is taken for granted."""
        st, d = r["statusId"], r.get("driver") if isinstance(r.get("driver"), dict) else {}
        route = r.get("routeDriverPassenger") if st == WAITING else r.get("routeOriginDestination")
        dur = route.get("duration") if isinstance(route, dict) else None
        dur = dur.get("value") if isinstance(dur, dict) else dur
        mins = max(1, round(dur / 60)) if isinstance(dur, (int, float)) and dur > 0 else None
        t = lambda *ks: next((str(d[k])[:60] for k in ks if isinstance(d.get(k), (str, int, float)) and d[k]), "")  # noqa: E731
        price = to_cents(r.get("priceToPay"))
        return {"status": STATUS.get(st, "Em andamento"), "driver": t("displayName", "fullName", "name"), "phone": t("phoneNumber", "phone"),
                "vehicle": t("carModel", "vehicle"), "plate": t("carLicensePlate", "licensePlate", "plate"), "rating": t("rating"),
                "min": mins, "eta": "" if mins is None else f"chega em cerca de {mins} min" if st == WAITING else f"cerca de {mins} min até o destino",
                "price": brl(price) if price else ""}

    def ride(self) -> dict:
        """{active, ride?}. Reads the API; an order still being sent counts as active."""
        job = self.ride_file.read()
        if job.get("phase") == "ordering":
            return {"active": True, "ride": {"status": "Enviando o pedido"}}
        r = self.api.race()
        self._after(r["statusId"])
        if not active(r["statusId"]):
            return {"active": False}
        if not job.get("phase"):
            return {"active": True, "ride": self.view(r), "notice": "Este táxi não foi pedido por aqui, então não acompanho."}
        return {"active": True, "ride": self.view(r)}

    def _history(self, timeout: float = 30) -> list:
        L = self.api.ok("GET", "/races/raceHistory?currentPage=1&paymentInApp=false", timeout=timeout)
        out = []
        for x in L if isinstance(L, list) else []:
            if isinstance(x, dict) and x.get("raceId"):
                g = x.get("geolocationData") or {}
                out.append({"id": str(x["raceId"]), "when": str(x.get("createdAt") or ""), "status": str(x.get("status") or ""),
                            "price": str(x.get("priceToPay") or ""), "from": str((g.get("origin") or {}).get("formattedAddress") or ""),
                            "to": str((g.get("destination") or {}).get("formattedAddress") or "")})
        return out

    def history(self) -> list:
        at, rides = self._hist
        if rides is None or time.time() - at > 300:
            rides = self._history()
            self._hist = (time.time(), rides)
        return rides

    # -- following ------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def _awake(self):
        """Beats ~/.keep-awake while the block runs, up to FOLLOW_MAX."""
        end, until = threading.Event(), time.time() + FOLLOW_MAX

        def beat():
            while time.time() < until:
                with contextlib.suppress(Exception):
                    self.wake()
                if end.wait(HEARTBEAT):
                    return
        threading.Thread(target=beat, daemon=True, name="taxi-awake").start()
        try:
            yield
        finally:
            end.set()

    def resume(self) -> bool:
        """After a restart or a reload: takes over the order or the ride where it stopped. Never orders."""
        owner = secrets.token_hex(6)
        if not self.ride_file.update(lambda d: d.update(owner=owner) or True if d.get("phase") else False):
            return False

        def run():
            with self._awake():
                self._follow(owner)
        threading.Thread(target=run, daemon=True, name="taxi-ride").start()
        return True

    def _set(self, owner: str, *texts: str, **fields) -> bool:
        """Changes the job and queues notices in one step, if this thread still owns it."""
        def fn(d):
            if d.get("owner") != owner:
                return False
            d.update(fields)
            d["outbox"] = [*d.get("outbox", []), *texts]
            return True
        return self.ride_file.update(fn)

    def _flush(self, owner: str) -> bool:
        """Sends the queued notices, in order. What fails stays queued."""
        while True:
            m = self.ride_file.read()
            if m.get("owner") != owner or not m.get("outbox"):
                return True
            try:
                self.say(m["outbox"][0], cid=m.get("cid") or "", notify=True)
            except Exception as e:
                self.log(event="taxi_notice_error", reason=type(e).__name__)
                return False
            self.ride_file.update(lambda d: d["outbox"].pop(0) if d.get("owner") == owner and d.get("outbox") else None)

    def _follow(self, owner: str) -> None:
        feed = None
        try:
            while True:
                m = self.ride_file.read()
                if m.get("owner") != owner:        # another copy took over, or the account was disconnected
                    return
                if feed is None and m["phase"] != "ordering":
                    p = m["card"]["quote"]["pickup"]
                    feed = self.feed(self.api, {"lat": p["lat"], "lng": p["lng"], "cityId": m["card"]["quote"]["city"]["id"]}, self.learn)
                try:
                    pause = self._step(owner, m, feed)
                except SessionExpired:
                    self._close(owner, "Perdi o acesso à sua conta do TAXI.RIO e parei de acompanhar. O táxi pode estar a caminho: "
                                "siga pelo app do TAXI.RIO antes de pedir outro.")
                    continue
                except TaxiError as e:
                    self.log(event="taxi_follow_error", reason=e.code)
                    bad = m.get("bad", 0) + 1
                    self._set(owner, *(["O TAXI.RIO parou de responder. Confira o táxi no app dele; eu continuo tentando."] if bad == 4 else []), bad=bad)
                    pause = self.FOLLOW_EVERY
                self._flush(owner)
                if pause is None:
                    return
                feed.wait(pause) if feed else time.sleep(pause)
        except Exception as e:      # stays on disk: the next start resumes it
            self.log(event="taxi_follow_crashed", reason=type(e).__name__)
        finally:
            if feed:
                feed.close()

    def _close(self, owner: str, *texts: str, release: bool = False, offer: bool = False) -> None:
        """Last notices; the next step sends them and clears the job."""
        def fn(d):
            if d.get("owner") != owner:
                return None
            d.update(phase="closing", closed=time.time(), offer=offer)
            d["outbox"] = [*d.get("outbox", []), *texts]
            return d["id"]
        oid = self.ride_file.update(fn)
        if oid and release:
            self.ledger.pop(oid)
        self._hist = (0.0, None)

    def _step(self, owner: str, m: dict, feed) -> float | None:
        now = time.time()
        if m["phase"] == "closing":
            if not self._flush(owner) and now - m["closed"] < 600:
                return self.RETRY
            if self.ride_file.update(lambda d: d.clear() or True if d.get("owner") == owner else False) and m.get("offer"):
                self._offer_less(m)
            return None
        if m["phase"] == "ordering":       # someone else is sending, or died sending: the order may exist
            if now - m["started"] > self.ORDER_WAIT or active(self.api.race()["statusId"]):
                self._set(owner, phase="finding", sent=m["started"], wait=60, doubt="long")
                return 0
            return self.FIND_EVERY
        if now - m["started"] > FOLLOW_MAX:
            self._close(owner, "Parei de acompanhar o táxi, que já passa de 5 horas.")
            return 0
        r = self.api.race()
        st = r["statusId"]
        if m.get("bad"):
            self._set(owner, bad=0)
        if st in (WAITING, IN_RACE, *FINISHED):
            self.learn(f"race {st}", r)
        if m["phase"] == "finding" and st not in (WAITING, IN_RACE):
            return self._finding(owner, m, st, now)      # "finished" here is the previous ride: this one was never seen accepted
        return self._riding(owner, m, r, feed)

    def _finding(self, owner: str, m: dict, st: int, now: float) -> float:
        over = not active(st)
        since, none = now - m["sent"], m.get("none", 0) + 1 if over else 0
        blind = over and (m.get("blind") or now - m.get("checked", m["sent"]) > BLIND)
        self._set(owner, none=none, checked=now, blind=blind, **({"seen": True} if st == FINDING else {}))
        doubt = "" if m.get("seen") or st == FINDING else m.get("doubt") or ""
        deadline = m["wait"] + self.GRACE
        if over:
            if blind and not m.get("cancelled"):
                if none < 3:
                    return self.FIND_EVERY
                self._redraw(m, "error", "Não sei como este pedido terminou. Confira no app do TAXI.RIO.")
                self._close(owner, "Fiquei alguns minutos sem conseguir acompanhar o pedido, e agora não há táxi ativo na sua conta. "
                            "Não sei se um taxista chegou a aceitar: confira no app do TAXI.RIO.")      # unknown: stays in the 24 h cap
                return 0
            if m.get("cancelled"):
                self._redraw(m, "", "Você cancelou a busca.")
                self._close(owner, release=True)
                return 0
            if doubt in ("short", "session") and none >= 2:
                text = f"O TAXI.RIO não aceitou o pedido, e nenhum táxi foi chamado.{m.get('said') or ''}"
                self._redraw(m, "error", text)
                self._close(owner, text, release=True)
                return 0
            if doubt == "long" and since > deadline and none >= 3:
                text = "O TAXI.RIO não confirmou o pedido, e conferi que não há táxi chamado na sua conta. Não pedi de novo."
                self._redraw(m, "error", text)
                self._close(owner, text, release=True)
                return 0
            if not doubt and none >= 3 and (m.get("seen") or st == NONE and since > self.FIND_MIN):
                return self._nobody(owner, m)
            if not doubt and none >= 3 and since > deadline:      # still the old "finished": the search never showed, so end it too
                self._stop()
                return self._nobody(owner, m)
            return self.FIND_EVERY
        if since > deadline and not m.get("cancelled"):
            ok, text = self._stop()
            if ok:
                return self._nobody(owner, m)
            if self.api.race()["statusId"] not in (WAITING, IN_RACE) and not m.get("warned"):
                self._set(owner, "Ninguém aceitou ainda, e NÃO consegui confirmar que a busca parou. Um táxi ainda pode vir: "
                          "confira no app do TAXI.RIO.", warned=True)
            return self.RETRY
        return self.FIND_EVERY

    def _nobody(self, owner: str, m: dict) -> float:
        d = m["card"]["discount"]
        text = f"Nenhum taxista aceitou com {discount_name(d).lower()}. A busca foi encerrada e não ficou corrida ativa."
        self._redraw(m, "error", "Nenhum taxista aceitou. A busca foi encerrada.")
        self._close(owner, text + ("" if d else " Dá para tentar de novo daqui a alguns minutos."), release=True, offer=bool(d))
        return 0

    def _offer_less(self, m: dict) -> None:
        """Another card, with the next smaller discount. The person decides; nothing is ordered here."""
        c = m["card"]
        try:
            fares = self._fares(c["quote"])
            k = max(x for x in fares if x < c["discount"])
            self._within_caps(fares[k]["cents"])
            q = {**c["quote"], "created": time.time()}
            self._post_card({"kind": "order", "quote": q, "discount": k, "cents": fares[k]["cents"]},
                            f"Quer tentar com {discount_name(k).lower()}? Mais taxistas aceitam.", m.get("cid") or "")
        except (TaxiError, ValueError) as e:
            self.log(event="taxi_no_offer", reason=getattr(e, "code", "none"))
        except Exception as e:
            self.log(event="taxi_no_offer", reason=type(e).__name__)

    def _redraw(self, m: dict, state: str, text: str) -> None:
        """The tapped card stops saying "looking for a taxi"."""
        view = self._finish_card(m["pid"], m["card"], state, text)
        if m.get("cid"):
            try:
                self.say("", card=view, cid=m["cid"])
            except Exception as e:
                self.log(event="taxi_card_error", reason=type(e).__name__)

    def _riding(self, owner: str, m: dict, r: dict, feed) -> float:
        st, v, news, up = r["statusId"], self.view(r), [], {}
        race = r.get("raceId") or r.get("_id")
        if race and not m.get("race"):
            up["race"] = str(race)
        if st in (NONE, *FINISHED):
            none = m.get("none", 0) + 1
            if st == NONE and none < 2:         # one empty reading does not prove it ended
                self._set(owner, none=none)
                return self.FIND_EVERY
            self._after(st, start=True)
            return self._ended(owner, {**m, **up}, v)
        up["none"] = 0
        who = f"{v['driver']}|{v['plate']}"
        plate = f" Placa {v['plate']}." if v["plate"] else ""
        if st == WAITING:
            up["phase"] = "waiting"
            if m["phase"] != "waiting" or who != m.get("who"):
                details = " · ".join(x for x in (v["driver"], v["vehicle"], "placa " + v["plate"] if v["plate"] else "",
                                                 "tel. " + v["phone"] if v["phone"] else "", v["eta"]) if x)
                news.append(("Mudou o taxista: " if m["phase"] == "waiting" else "Um taxista aceitou: ") + (details or "veja os dados no app do TAXI.RIO") + ".")
                up.update(who=who, near=False, eta0=v["min"])
                if m["phase"] == "finding":
                    self._redraw(m, "ok", "Um taxista aceitou.")
            elif not m.get("near"):
                at, o = getattr(feed, "driver", None), m["card"]["quote"]["pickup"]
                if at and geo.meters(at, o) < NEAR_M or v["min"] and v["min"] <= 2 and v["min"] < (m.get("eta0") or 0):
                    news.append(f"O táxi está chegando.{plate}")
                    up["near"] = True
        elif st == IN_RACE:
            up["phase"] = "in_race"
            if m["phase"] != "in_race":
                if m["phase"] == "finding":
                    self._redraw(m, "ok", "Um taxista aceitou.")
                news.append("A corrida começou" + (f", {v['eta']}" if v["eta"] else "") + ".")
        elif st == FINDING and m["phase"] == "waiting":
            up.update(phase="finding", sent=time.time(), wait=60, who="", seen=True)
            news.append("O taxista desistiu, e o TAXI.RIO está procurando outro. Não precisa pedir de novo.")
        self._set(owner, *news, **up)
        return self.FIND_EVERY if up.get("phase") == "finding" else self.FOLLOW_EVERY

    def _ended(self, owner: str, m: dict, v: dict) -> float:
        """Finished or cancelled: the history says which, and how much."""
        d, race = {}, m.get("race")
        for i in range(4):                       # the history may take a while
            try:
                if not race and "last" in m:
                    race = next((x["id"] for x in self._history()[:1] if x["id"] != m["last"]), None)
                if race:
                    j = self.api.ok("GET", f"/races/raceHistoryById?raceId={race}")
                    d = j if isinstance(j, dict) else {}
                    if d.get("status"):
                        self.learn("raceHistoryById", d)
                        break
            except SessionExpired:
                break
            except TaxiError:
                pass
            if i < 3:
                time.sleep(self.SETTLE)
        status = geo.plain(d.get("status") or "")
        if m.get("cancelled") and "finaliz" not in status:
            self._close(owner, release=True)
            return 0
        if "cancel" in status or "finaliz" not in status and m["phase"] == "waiting":
            self._close(owner, "A corrida foi cancelada antes do embarque. Você está sem táxi.", release=True)
            return 0
        cents = to_cents(d.get("priceToPay"))
        value = brl(cents) if cents else v["price"]
        pay = PAYMENTS[m["card"]["quote"]["payment"]]
        self._close(owner, "A corrida terminou. " + (f"Valor final: {value}, pago direto ao taxista ({pay})." if value
                                                    else "O valor final ainda não apareceu; ele fica na página do app."))
        return 0
