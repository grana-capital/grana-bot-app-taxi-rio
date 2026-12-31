"""Offline test of the TAXI.RIO app against a fake server on localhost. No real call, no real taxi.

Usage: python3 tests/test_taxi.py
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="taxi-home-")
os.environ["TAXI_RIO_API"] = "http://127.0.0.1:9"      # the plugin's own instance must never reach the real API
os.environ["TAXI_RIO_WSS"] = "ws://127.0.0.1:9"

import load  # noqa: E402

P = load.plugin()
TA, API, GEO = (sys.modules["app_taxi_rio." + m] for m in ("taxi_app", "taxi_api", "geo"))
import fake as FK  # noqa: E402

F = FK.Fake()
FAILED, PASSED = [], 0


def ok(name, cond, extra=""):
    global PASSED
    PASSED += bool(cond)
    if not cond:
        FAILED.append(name)
    print(("  ok    " if cond else "  FALHA ") + name + (f"   ({str(extra)[:300]})" if extra != "" and not cond else ""))


class Fast(TA.Taxi):
    FIND_EVERY, FOLLOW_EVERY, GRACE, ORDER_WAIT, FIND_MIN, SETTLE, RETRY = .05, .05, .4, 1.2, .3, .02, .1


HOME_P = {"name": "Rua do Teste, 10", "street": "Rua do Teste", "lat": -22.95, "lng": -43.18, "city": "Rio de Janeiro", "exact": True}
WORK_P = {"name": "Avenida Central, 20", "street": "Avenida Central", "lat": -22.90, "lng": -43.17, "city": "Rio de Janeiro", "exact": True}
PLACES = {"origem": [HOME_P], "destino": [WORK_P]}


def make(base=None, caps=(100, 200), search=None, **scene):
    """A taxi app over a data folder. With `base`, another copy over the same folder (a restart or a reload)."""
    if base is None:
        base = Path(tempfile.mkdtemp(prefix="taxi-"))
        if caps:
            (base / "config.json").write_text(json.dumps({"ride_cap": caps[0], "daily_cap": caps[1]}))
        F.reset(**scene)
        SAID.clear()
        LOG.clear()
    t = Fast(base, API.Api(base, F.api, F.wss), say=say, wake=lambda: WAKES.append(1), log=lambda **k: LOG.append(k),
             search=search or (lambda q: [dict(c) for c in PLACES.get(q, [])]))
    if not t.api.session():
        t.api._save(FK.TOKEN, "Fulano")
    return t


SAID, LOG, WAKES = [], [], []


LONG = []


def say(text, *, card=None, cid="", notify=False):
    if card:       # Grana Bot cuts each text of a card at 200
        LONG.extend(v for v in (*[card[k] for k in ("title", "highlight", "note", "notice", "result")], *[r[1] for r in card["rows"]]) if len(v) > 200)
    SAID.append({"text": text, "card": card, "cid": cid, "wa": notify})
    return {"id": "conv1"}


def wait(cond, s=6):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(.02)
    return False


def err(fn):
    try:
        fn()
    except TA.TaxiError as e:
        return e.code
    return ""


texts = lambda: [x["text"] for x in SAID if x["text"] and not x["card"]]  # noqa: E731
cards = lambda: [x["card"] for x in SAID if x["card"] and x["card"]["buttons"] and not x["card"]["result"]]  # noqa: E731
idle = lambda t: wait(lambda: not t.ride_file.read().get("phase"))  # noqa: E731


def card(t, discount=20):
    t.request(t.quote("origem", "destino")["quote_id"], discount)
    return cards()[-1]["id"]


print("1) login")
t = make()
t.api.forget()
a = t.api
ok("sem conta não cota", err(lambda: t.quote("origem", "destino")) == "not_connected")
ok("e-mail e celular conferidos", err(lambda: a.send_code("x", "21999999999")) == "email" and err(lambda: a.send_code("a@b.co", "123")) == "phone")
for http, code in ((201, "other_flow"), (404, "refused"), (503, "unreachable")):
    F.login_http = http
    ok(f"{http} no login não finge que mandou código", err(lambda: a.send_code("a@b.co", "21999999999")) == code and not a.pending_login())
F.login_http = 200
a.send_code("a@b.co", "+55 (21) 99999-9999")
ok("reenvio imediato espera", err(lambda: a.send_code("a@b.co", "21999999999")) == "wait")
ok("código errado não entra", err(lambda: a.enter("000000")) == "code" and not a.session())
a.enter("123 456")
ok("código certo entra", a.session()["n"] == "Fulano" and not a.pending_login())
everything = b"".join(p.read_bytes() for p in t.base.rglob("*") if p.is_file())
ok("token cifrado no disco e fora do log", FK.TOKEN.encode() not in everything and FK.TOKEN not in json.dumps(LOG))
ok("arquivos só do dono", all(p.stat().st_mode & 0o077 == 0 for p in t.base.rglob("*") if p.is_file() and p.suffix != ".lock" and p.name != "config.json"))
dev = a._device()["deviceId"]
a.forget()
a.send_code("a@b.co", "21999999999")
for _ in range(5):
    err(lambda: a.enter("000000"))
ok("tentativas têm limite", err(lambda: a.enter("123456")) == "tries" and err(lambda: a.enter("123456")) == "late")
ok("aparelho é sempre o mesmo", a._device()["deviceId"] == dev)

print("2) cotação")
t = make()
q = t.quote("origem", "destino")
ok("tarifa normal e quatro descontos", [o["discount"] for o in q["options"]] == [0, 10, 20, 30, 40] and q["options"][2]["estimate"] == "cerca de R$ 28", q)
ok("fora da área: não atende", (setattr(F, "city_http", 400), err(lambda: t.quote("origem", "destino")))[1] == "not_served")
F.city_http = 503
ok("servidor fora não vira 'não atende'", err(lambda: t.quote("origem", "destino")) == "unreachable")
F.city_http, F.street = 200, "Rua de Trás"
ok("rua diferente: para e pergunta", err(lambda: t.quote("origem", "destino")) == "pickup_elsewhere")
F.street, F.points = "Rua do Teste", [{"pickupPointId": "p1", "name": "Portão A", "lat": -22.951, "lng": -43.181}]
ok("aeroporto: pergunta o ponto", err(lambda: t.quote("origem", "destino")) == "pickup_point_needed")
ok("ponto escolhido entra", t.quote("origem", "destino", pickup_point="portao a")["pickup"].startswith("Portão A"))
F.points = []
F.default_payment = 5
ok("cartão do app como padrão: pergunta", err(lambda: t.quote("origem", "destino")) == "payment_undefined")
ok("corporativo recusado", err(lambda: t.quote("origem", "destino", "corporativo")) == "payment_undefined")
ok("maquininha aceita", t.quote("origem", "destino", "crédito")["payment"] == "Crédito na maquininha")
F.default_payment = 10
far = {**HOME_P, "lat": -22.80, "name": "Rua do Teste, 10, Outro Bairro"}
t2 = make(search=lambda q: [dict(HOME_P), dict(far)] if q == "origem" else [dict(WORK_P)])
ok("dois lugares: pergunta qual", err(lambda: t2.quote("origem", "destino")) == "place_ambiguous")
t2 = make(search=lambda q: [{**HOME_P, "exact": False}])
ok("ponto aproximado: pede o número", err(lambda: t2.quote("origem", "destino")) == "place_vague")
ok("casa sem salvar: não adivinha", err(lambda: t.quote("casa", "destino")) == "place_not_saved")
t.save_place("Casa", "origem")
ok("lugar salvo serve", t.quote("casa", "destino")["pickup"] == HOME_P["name"])
S = GEO.same_street
ok("compara ruas", S("R. Dr. Júlio Otoni", "Rua Doutor Julio Otoni, 10 - Santa Teresa") and S("Av. Atlântica 100", "Avenida Atlantica, 98")
   and not S("Rua Farani", "Rua Barão de Itambi, 5") and not S("Rua São Clemente", "Avenida São Clemente, 1"))

print("3) o bot prepara, só o toque chama")
t = make()
r = t.request(t.quote("origem", "destino")["quote_id"], "20%")
c = cards()[0]
ok("prévia sem id do cartão", "id" not in r and c["id"] not in json.dumps(r))
ok("cartão completo", [x[0] for x in c["rows"]] == ["De", "Para", "Desconto", "Pagamento"] and c["highlight"] == "cerca de R$ 28" and "taxímetro" in c["note"] and "tetos" in c["note"], c)
ok("nada pedido", F.creates == 0)
ok("desconto não oferecido", err(lambda: t.request(t.quote("origem", "destino")["quote_id"], "50")) == "discount")
ok("cotação inventada", err(lambda: t.request("abc", 20)) == "quote_expired")
ok("recusar não chama", t.tap(c["id"], "no")["result"] == "Nenhum táxi foi chamado." and t.tap(c["id"], "yes")["result"] == "Nenhum táxi foi chamado." and F.creates == 0)
ok("id inventado não chama", "venceu" in t.tap("inventado123", "yes")["result"] and F.creates == 0)
pid = card(t)
t.cards.update(lambda d: d[pid].update(created=time.time() - 700))
ok("cartão vencido não chama", "venceu" in t.tap(pid, "yes")["result"] and F.creates == 0)
for caps, why in ((None, "no_caps"), ((100, 50), "no_caps"), ((20, 200), "over_cap")):
    x = make(caps=caps)
    ok(f"tetos {caps}: {why}", err(lambda: x.request(x.quote("origem", "destino")["quote_id"], 20)) == why)

print("3b) destino: o cartão mostra a rua do mapa do TAXI.RIO")
t = make()
row = lambda k: next((v for n, v in cards()[-1]["rows"] if n == k), None)  # noqa: E731
F.streets["-22.8,-43.5"] = "Estrada de Longe"
r = t.quote("origem", "-22.8000,-43.5000|BarraShopping")
t.request(r["quote_id"], 20)
ok("nome escrito pelo bot: mostra onde o ponto cai", row("Para") == "BarraShopping" and row("Desembarque") == "Estrada de Longe, 10", cards()[-1]["rows"])
ok("o bot também recebe a rua", r.get("dropoff_street_on_taxi_rio_map") == "Estrada de Longe, 10", r)
t = make()
F.streets["-22.8,-43.5"] = "Estrada de Longe"
r = t.quote("origem", "-22.8000,-43.5000|Rua Certa, 5")
t.request(r["quote_id"], 20)
ok("rua escrita pelo bot, ponto em outra: mostra e avisa", row("Desembarque") == "Estrada de Longe, 10" and "outra rua" in cards()[-1]["notice"] and r.get("warning"), cards()[-1])
F.streets["-22.8,-43.5"] = ""
t.request(t.quote("origem", "-22.8000,-43.5000|BarraShopping")["quote_id"], 20)
ok("mapa não reconhece o ponto: diz isso", "não reconheceu" in (row("Desembarque") or ""), cards()[-1]["rows"])
t.request(t.quote("origem", "destino")["quote_id"], 20)
ok("rua confere: sem linha a mais", row("Desembarque") is None and not cards()[-1]["notice"])

print("4) pedido aceito, do toque ao valor final")
t = make(timeout_s="5")
pid = card(t)
t0 = time.time()
v = t.tap(pid, "yes")
ok("toque responde na hora", v["result"].startswith("Procurando taxista") and time.time() - t0 < 1, v)
ok("pediu uma vez", wait(lambda: F.creates == 1))
b = F.body
ok("corpo certo", b["raceDiscount"] == {"id": "59c424f09c4b6aa933bbed95", "fare": "20%"} and b["associatedPaymentMethod"] == {"pindex": 10, "paymentId": None}
   and b["routeOriginDestination"]["distance"]["value"] == 5220, b)
ok("outro pedido enquanto há corrida", err(lambda: t.request(t.quote("origem", "destino")["quote_id"], 0)) == "ride_active")
time.sleep(.2)
F.status = 111
ok("avisa taxista, carro, placa, telefone e previsão", wait(lambda: any(all(x in s for x in ("João", "Spin", "ABC1D23", "21900000000", "10 min")) for s in texts())), texts())
ok("cartão deixa de dizer procurando", t.tap(pid, "yes")["result"] == "Um taxista aceitou." and F.creates == 1)
F.eta = 100
ok("avisa que está chegando", wait(lambda: any("chegando" in s for s in texts())), texts())
F.status = 112
ok("avisa o início", wait(lambda: any("começou" in s for s in texts())))
F.status = 99
ok("avisa o valor final", wait(lambda: any("R$ 27,50" in s for s in texts())) and idle(t), texts())
ok("cada aviso uma vez só, na conversa e no WhatsApp", len(texts()) == 4 and all(x["wa"] and x["cid"] == "conv1" for x in SAID if not x["card"]), texts())
ok("máquina acordada durante a corrida", len(WAKES) > 0)
ok("teto de 24 h conta o pedido", t.spent() == 2800)
s = json.dumps(t.shapes.read())
ok("guardou o formato, sem valores", "race 111" in s and "carLicensePlate" in s and "ABC1D23" not in s and "João" not in s and "27,50" not in s, s)

print("5) toque duplo")
t = make(timeout_s="5", create_delay=.2)
pid = card(t)
out = []
other = make(base=t.base)          # the old and the new copy of the plugin at the same time
th = [threading.Thread(target=lambda x=x: out.append(x.tap(pid, "yes"))) for x in (t, t, other, other)]
[x.start() for x in th]
[x.join() for x in th]
time.sleep(.5)
ok("quatro toques, um pedido", F.creates == 1, F.creates)
ok("mesmo resultado ao repetir", t.tap(pid, "yes")["result"].startswith("Procurando"))
t.disconnect()

print("6) ninguém aceita")
t = make(timeout_s="1")
t.tap(card(t, 20), "yes")
wait(lambda: F.creates == 1)
ok("encerra a busca e prova que não sobrou corrida", wait(lambda: any("Nenhum taxista aceitou" in s for s in texts())) and F.cancels == 1 and F.status == 99, texts())
ok("oferece o desconto logo abaixo, em outro cartão", wait(lambda: len(cards()) == 2) and "10%" in cards()[1]["title"], [c["title"] for c in cards()])
time.sleep(.3)
ok("sem pedir sozinho", F.creates == 1)
ok("pedido que não virou corrida devolve o teto", t.spent() == 0)
t = make(timeout_s="1")
t.tap(card(t, 0), "yes")
ok("na tarifa normal não há o que oferecer", wait(lambda: texts()) and idle(t) and len(cards()) == 1)
t = make(timeout_s="3")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
F.status = 99
ok("o servidor encerra sozinho: não cancela nada", wait(lambda: any("Nenhum taxista" in s for s in texts())) and F.cancels == 0)
wait(lambda: len(cards()) == 2)      # the offer comes after the notice: do not let it fall into the next scene
t = make(timeout_s="1", cancel_works=False)
t.tap(card(t), "yes")
ok("busca presa: avisa que um táxi ainda pode vir", wait(lambda: any("NÃO consegui confirmar" in s for s in texts())), texts())
ok("e bloqueia outro pedido", err(lambda: t.request(t.quote("origem", "destino")["quote_id"], 0)) == "ride_active" and len(cards()) == 1, [c["title"] for c in cards()])
F.status = 111
ok("se alguém aceitar depois, avisa", wait(lambda: any("aceitou:" in s for s in texts())))
t.disconnect()

print("6b) conta que continua em 114 depois da corrida anterior")


def older(t, s=70):
    """As if the order had been sent `s` seconds earlier."""
    wait(lambda: t.ride_file.read().get("sent"))
    t.ride_file.update(lambda d: d.update(sent=d["sent"] - s, wait=d["wait"] + s) if d.get("sent") else None)


for name, scene in (("volta a 114 depois da busca", {}), ("nunca sai de 114", {"create_makes_ride": False})):
    t = make(status=114, no_ride=114, timeout_s="5", **scene)
    t.tap(card(t, 20), "yes")
    older(t)
    time.sleep(.2)
    F.status = 114
    ok(f"{name}: ninguém aceitou, e não 'terminou'", wait(lambda: any("Nenhum taxista aceitou" in s for s in texts())) and not any("terminou" in s for s in texts()), texts())
    ok(f"{name}: não conta no teto", idle(t) and t.spent() == 0, t.spent())
t = make(status=114, no_ride=114, timeout_s="1")
t.tap(card(t, 20), "yes")
ok("busca encerrada por nós com a conta em 114", wait(lambda: any("Nenhum taxista aceitou" in s for s in texts())) and F.cancels == 1 and t.spent() == 0, texts())
t = make(status=114, timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
F.status = 111
wait(lambda: any("aceitou:" in s for s in texts()))
F.status = 110
wait(lambda: any("desistiu" in s for s in texts()))
older(t)
F.status = 114
ok("taxista desistiu e ninguém mais aceitou: não é fim de corrida", wait(lambda: any("Nenhum taxista aceitou" in s for s in texts())) and not any("terminou" in s for s in texts()), texts())
for end in (99, 114):
    t = make(status=114, timeout_s="60")
    t.tap(card(t), "yes")
    wait(lambda: t.ride_file.read().get("seen"))
    F.down = True
    time.sleep(.2)
    t.ride_file.update(lambda d: d.update(checked=time.time() - 900))      # 15 min without reading: a ride may have happened
    time.sleep(.3)      # a look already under way read the file before the change above
    F.status = end
    F.down = False
    ok(f"sem acompanhar por 15 min e a conta em {end}: não inventa o desfecho", wait(lambda: any("Não sei se um taxista" in s for s in texts())) and idle(t)
       and not any("Nenhum taxista" in s or "terminou" in s for s in texts()) and t.spent() == 2800, texts())
t = make(status=114, timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
for st, word in ((111, "aceitou:"), (112, "começou"), (114, "R$ 27,50")):
    F.status = st
    ok(f"corrida de verdade ainda segue até o fim ({st})", wait(lambda: any(word in s for s in texts())), texts())
idle(t)
ok("e conta no teto", t.spent() == 2800)
t.ride()
F.status = 99
t.ride()
t.ride()
ok("guarda em que estado a conta fica depois do fim", [x[1] for x in t.after.read()["states"]] == [114, 99] if hasattr(t, "after") else False)

print("7) pedido sem resposta: nunca repete")
t = make(create_answers=False, timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
F.status = 111
ok("a corrida existia: acha e acompanha", wait(lambda: any("aceitou:" in s for s in texts())) and F.creates == 1, texts())
t.disconnect()


def short(t):
    """`wait` after an unanswered order is 60 s; the test does not wait that long."""
    wait(lambda: t.ride_file.read().get("doubt"))
    t.ride_file.update(lambda d: d.update(wait=.3))


for name, scene in (("resposta perdida", {"create_answers": False}), ("500", {"create_http": 500}), ("402", {"create_http": 402})):
    t = make(create_makes_ride=False, **scene)
    t.tap(card(t), "yes")
    short(t)
    ok(f"{name}, sem corrida: diz que não há táxi e não pede de novo", wait(lambda: any("Não pedi de novo" in s for s in texts())) and idle(t) and F.creates == 1 and len(cards()) == 1, texts())
t = make(create_makes_ride=False, create_http=400)
t.tap(card(t), "yes")
ok("recusado: avisa logo, com o motivo", wait(lambda: any("não aceitou o pedido" in s and "Procurando" in s for s in texts())) and idle(t) and F.creates == 1, texts())
t = make(create_http=402, timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
F.status = 111
ok("402 com corrida criada: acompanha", wait(lambda: any("aceitou:" in s for s in texts())))
t.disconnect()

print("8) reinício e recarga")
t = make(timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: t.ride_file.read().get("phase") == "finding")
n = make(base=t.base)
ok("retoma no meio da busca", n.resume())
F.status = 111
ok("um aviso só, de um dono só", wait(lambda: any("aceitou:" in s for s in texts())) and not time.sleep(.4) and len(texts()) == 1 and F.creates == 1, texts())
n2 = make(base=t.base)
n2.resume()
time.sleep(.3)
ok("recarga com o táxi a caminho não repete aviso", len(texts()) == 1)
F.status = 112
time.sleep(.3)
F.status = 99
ok("e segue até o fim", wait(lambda: any("terminou" in s for s in texts())) and idle(n2) and len(texts()) == 3, texts())
ok("sem corrida, nada a retomar", not make(base=t.base).resume())
t = make(create_delay=.6, timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
n = make(base=t.base)
n.resume()
F.status = 110
ok("recarga durante o envio: não envia outro", not time.sleep(1) and F.creates == 1 and n.ride_file.read()["phase"] == "finding", n.ride_file.read().get("phase"))
F.status = 111
ok("e acompanha", wait(lambda: any("aceitou:" in s for s in texts())) and len(texts()) == 1)
n.disconnect()
t = make(create_makes_ride=False)
pid = card(t)
item = t.cards.pop(pid)
t.ride_file.update(lambda d: d.update(id="x", owner="morto", phase="ordering", started=time.time() - 5, pid=pid, card=item, cid="conv1", outbox=[]))
n = make(base=t.base)
n.resume()
short(n)
ok("morreu antes de enviar: confere e não pede", wait(lambda: any("Não pedi de novo" in s for s in texts())) and F.creates == 0, texts())
t = make(timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: t.ride_file.read().get("phase") == "finding")
F.down = True
ok("servidor cai: avisa uma vez e continua", wait(lambda: any("parou de responder" in s for s in texts())))
F.down, F.status = False, 111
ok("volta e avisa o taxista", wait(lambda: any("aceitou:" in s for s in texts())) and sum("parou" in s for s in texts()) == 1)
F.expired = True
ok("sessão caiu: avisa e para", wait(lambda: any("Perdi o acesso" in s for s in texts()), 8) and idle(t), texts())

print("9) preço, corrida ativa e tetos no toque")
t = make(timeout_s="5")
pid = card(t)
F.prices[20] = 29
ok("sobe R$ 1: segue e diz o valor", "R$ 29" in t.tap(pid, "yes")["result"] and wait(lambda: F.creates == 1))
t.disconnect()
t = make()
pid = card(t)
F.prices[20] = 30
v = t.tap(pid, "yes")
ok("sobe mais: cartão novo, nada pedido", v["id"] != pid and v["highlight"] == "cerca de R$ 30" and "subiu" in v["notice"] and not v["result"] and F.creates == 0, v)
ok("o antigo morreu", "venceu" in t.tap(pid, "yes")["result"] and F.creates == 0)
t.tap(v["id"], "yes")
ok("o novo chama", wait(lambda: F.creates == 1))
t.disconnect()
t = make(caps=(28, 200))
pid = card(t)
F.prices[20] = 29
ok("folga de R$ 1 não fura o teto", "teto por corrida" in t.tap(pid, "yes")["result"] and F.creates == 0)
t = make()
pid = card(t)
F.status = 111
v = t.tap(pid, "yes")
ok("corrida ativa por fora: não pede", v["state"] == "error" and "Nenhum táxi foi chamado" in v["result"] and F.creates == 0)
t = make(caps=(100, 50), timeout_s="5")
(t.base / "config.json").write_text(json.dumps({"ride_cap": 40, "daily_cap": 50}))
t.ledger.put("antes", {"ts": time.time() - 3600, "cents": 2300})
ok("teto de 24 h soma os anteriores", err(lambda: card(t)) == "over_cap")
t.ledger.put("antes", {"ts": time.time() - 90000, "cents": 2300})
ok("e esquece depois de 24 h", err(lambda: card(t)) == "")

print("10) cancelar")
t = make(timeout_s="5")
ok("sem corrida não há o que cancelar", err(t.cancel) == "no_ride")
t.tap(card(t), "yes")
wait(lambda: t.ride_file.read().get("phase") == "finding")
t.cancel()
c = cards()[-1]
ok("cartão não promete que é grátis", "não informa se cobra taxa" in c["note"] and F.cancels == 0)
F.status = 111
v = t.tap(c["id"], "yes")
ok("taxista aceitou no meio: pergunta de novo", v["id"] != c["id"] and "aceitou" in v["notice"] and F.cancels == 0, v)
v2 = t.tap(v["id"], "yes")
ok("o toque cancela", v2["state"] == "ok" and F.cancels == 1 and F.status == 99, v2)
F.final = "Cancelada"
ok("acompanhamento encerra sem aviso repetido", idle(t) and not any("sem táxi" in s for s in texts()), texts())
ok("toque repetido não cancela de novo", t.tap(v["id"], "yes")["result"] == v2["result"] and F.cancels == 1)
t = make(cancel_works=False, status=111)
t.cancel()
v = t.tap(cards()[-1]["id"], "yes")
ok("falha diz que NÃO cancelou", v["state"] == "error" and "NÃO" in v["result"], v)
F.status = 112
ok("corrida começada não se cancela", err(t.cancel) == "started")
t = make(timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: F.creates == 1)
time.sleep(.2)
F.status = 111
wait(lambda: any("aceitou:" in s for s in texts()))
F.final, F.status = "Cancelada pelo taxista", 99
ok("taxista cancelou: avisa que está sem táxi", wait(lambda: any("sem táxi" in s for s in texts())) and idle(t) and t.spent() == 0, texts())

print("11) WebSocket, desconectar e serviços")
if F.ws:
    t = make(timeout_s="5", eta=0)
    t.tap(card(t), "yes")
    wait(lambda: F.creates == 1)
    time.sleep(.2)
    F.status, F.position = 111, {"lat": HOME_P["lat"], "lng": HOME_P["lng"]}
    ok("posição do táxi avisa a chegada", wait(lambda: any("chegando" in s for s in texts())), texts())
    ok("manda a posição do embarque", F.beats >= 1)
    t.disconnect()
t = make(timeout_s="5")
t.tap(card(t), "yes")
wait(lambda: t.ride_file.read().get("phase") == "finding")
t.disconnect()
ok("desconectar apaga a sessão e mantém o teto", not (t.base / "account").exists() and t.spent() == 2800)
P.TAXI = t = make(timeout_s="5")
warn = lambda: P.RPC["grana.leave_warning"]({})["text"]  # noqa: E731
ok("sem táxi, sair não tem aviso", not warn())
t.tap(card(t), "yes")
wait(lambda: t.ride_file.read().get("phase") == "finding")
ok("buscando: sair avisa", "procurando" in warn() and "não cancela" in warn(), warn())
F.status = 111
wait(lambda: any("aceitou:" in s for s in texts()))
F.down = True
ok("táxi a caminho: sair avisa, mesmo com o TAXI.RIO fora", "a caminho" in warn() and "para de acompanhar" in warn() and "não cancela" in warn(), warn())
F.down, F.status = False, 112
wait(lambda: any("começou" in s for s in texts()))
ok("em corrida: sair avisa", "em corrida" in warn(), warn())
F.status = 99
idle(t)
ok("acabou: sem aviso de novo", not warn())
P.TAXI = make()
P.TAXI.api.forget()
A = P.RPC
f = A["grana.account"]({})
ok("pede e-mail e celular", [x["key"] for x in f["fields"]] == ["email", "phone"])
ok("erro volta em texto", "error" in A["grana.account_connect"]({"fields": {"email": "x", "phone": "y"}}))
ok("manda o código", A["grana.account_connect"]({"fields": {"email": "a@b.co", "phone": "21999999999"}}) == {"ok": True})
f = A["grana.account"]({})
ok("pede o código", [x["key"] for x in f["fields"]] == ["code"] and "9999" in f["text"] and f["back"])
A["grana.account_connect"]({"back": True})
ok("volta para o e-mail", A["grana.account"]({})["fields"][0]["key"] == "email")
P.TAXI.api.send_code("a@b.co", "21999999999")
r = A["grana.account_connect"]({"fields": {"code": "123456"}})
ok("entra, e nada devolve o token", r == {"ok": True} and A["grana.account"]({})["connected"] and FK.TOKEN not in json.dumps([r, A["grana.account"]({}), A["summary"]({})]))
s = A["summary"]({})
ok("resumo da página", s["ride"] == {"active": False} and s["rides"][0]["price"] == "R$ 22,38" and s["per_ride"] == "R$ 100", s)


class Ctx:
    rpc = {}
    tools = {}

    def register_tool(self, name, handler, **k):
        self.tools[name] = handler

    def register_skill(self, *a):
        pass

    def register_rpc(self, name, fn):
        self.rpc[name] = fn


P.register(Ctx())
ok("nenhuma ferramenta confirma", not any("confirm" in n or "tap" in n for n in Ctx.tools) and len(Ctx.tools) == 7)
ok("estado traz as regras", "Quem escolhe o desconto" in json.loads(Ctx.tools["taxi_status"]({}, task_id="x"))["rules"])
ok("erro vira resposta", json.loads(Ctx.tools["taxi_request"]({"quote_id": "x", "discount": "20"}))["error"]["error"] == "quote_expired")
ok("nenhum texto do cartão será cortado", not LONG, LONG[:2])
ok("o token nunca foi para o log", FK.TOKEN not in json.dumps(LOG))

print(f"\n{PASSED} ok, {len(FAILED)} falhas", FAILED or "", flush=True)
os._exit(1 if FAILED else 0)
