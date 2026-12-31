"""TAXI.RIO app: the bot's tools, and RPC, which Grana Bot calls for the page, the card and the account.
No tool orders or cancels a taxi: only `grana.card` does, and it is called by the person's tap."""
import json
import logging
import os
from pathlib import Path

import grana_kit
from .taxi_api import API, WSS, Api, TaxiError
from .taxi_app import Taxi

logger = logging.getLogger(__name__)
HERE = Path(__file__).parent
APP = grana_kit.app(__file__)
DATA = APP.data
TAXI = Taxi(DATA, Api(DATA, os.environ.get("TAXI_RIO_API", API), os.environ.get("TAXI_RIO_WSS", WSS)), say=APP.say,
            wake=grana_kit.keep_awake, log=lambda **k: logger.info("%s", json.dumps(k, ensure_ascii=False, default=str)))


def _safe(fn):
    """TaxiError becomes an answer that says what to do."""
    try:
        return fn()
    except TaxiError as e:
        return {"error": e.view()}


# -- account: Grana Bot draws the fields and sends them straight here; the chat never sees them ------------
def _account(p: dict) -> dict:
    s = TAXI.state()
    if s["connected"]:
        return {"connected": True, "text": f"Conectada{' como ' + s['name'] if s['name'] else ''}. " + (
            "Já dá para pedir táxi no chat." if s["can_request"]
            else "Sem os dois tetos (o da corrida até o de 24 horas), o app só mostra preços.")}
    if w := TAXI.api.pending_login():
        return {"connected": False, "text": f"Mandei um código para o WhatsApp do celular com final {w['phone'][-4:]}.",
                "fields": [{"key": "code", "label": "Código de 6 números", "type": "code", "max": 6}],
                "button": "Entrar", "back": "Usar outro e-mail ou celular"}
    return {"connected": False, "text": "Use o e-mail e o celular da sua conta do TAXI.RIO. Um código chega no seu WhatsApp.",
            "fields": [{"key": "email", "label": "E-mail", "type": "email", "example": "nome@exemplo.com"},
                       {"key": "phone", "label": "Celular com DDD", "type": "tel", "example": "21 99999-9999"}],
            "button": "Receber o código"}


def _connect(p: dict) -> dict:
    f = p.get("fields") if isinstance(p.get("fields"), dict) else {}
    try:
        if p.get("back"):
            TAXI.api.login.clear()
        elif TAXI.api.session():
            pass
        elif "code" in f:
            TAXI.api.enter(str(f["code"]))
        else:
            TAXI.api.send_code(str(f.get("email") or ""), str(f.get("phone") or ""))
    except TaxiError as e:
        logger.info("taxi_login_refused %s", e.code)
        return {"error": e.message, **({"field": e.code} if e.code in ("email", "phone", "code") else {})}
    return {"ok": True}


def _ride() -> dict:
    return TAXI.ride() if TAXI.api.session() else {"active": False}


def _summary(p: dict) -> dict:
    s = TAXI.state()
    if not s["connected"]:
        return {**s, "ride": {"active": False}, "rides": []}
    return {**s, "ride": _safe(_ride), "rides": _safe(TAXI.history)}


RPC = {
    "summary": _summary,
    "grana.card": lambda p: {"card": TAXI.tap(str(p.get("id") or ""), str(p.get("action") or ""))},
    "grana.leave_warning": lambda p: {"text": TAXI.leave_warning()},
    "grana.account": _account,
    "grana.account_connect": _connect,
    "grana.account_disconnect": lambda p: TAXI.disconnect(),
}


# -- the bot's tools ---------------------------------------------------------------------------------
def _status(a):
    rules = (HERE / "skills" / "taxi-rio" / "SKILL.md").read_text("utf-8").split("---", 2)[-1].strip()
    return {**TAXI.state(), "saved_places": {k: v["name"] for k, v in TAXI.places.read().items()}, "ride": _safe(_ride), "rules": rules}


def _params(required=(), **props):
    return {"type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
            **({"required": list(required)} if required else {})}


_TOOLS = [
    ("taxi_status", "Se a conta do TAXI.RIO está conectada, os tetos, os lugares salvos e a corrida atual. Chame primeiro. Traz as "
     "regras do app: siga-as. A conta se conecta em Apps → TAXI.RIO, não em Conexões.", _params(), _status, "🔌"),
    ("taxi_quote", "Cotar um táxi do TAXI.RIO: tarifa normal e descontos, com estimativa e táxis perto. Não chama táxi.",
     _params(("pickup", "dropoff"), pickup="de onde sai: endereço completo, lugar salvo ou lat,lng", dropoff="para onde vai: o mesmo",
             payment="pix, dinheiro, credito ou debito; só se a pessoa escolheu", pickup_point="ponto de embarque que a pessoa escolheu"),
     lambda a: TAXI.quote(a.get("pickup", ""), a.get("dropoff", ""), a.get("payment") or "", a.get("pickup_point") or ""), "🚕"),
    ("taxi_request", "Mandar o cartão do táxi com o botão Chamar o táxi. Não chama táxi sozinho: ele só sai com o toque da pessoa.",
     _params(("quote_id", "discount"), quote_id="o que taxi_quote devolveu", discount="0, 10, 20, 30 ou 40, escolhido pela pessoa"),
     lambda a: TAXI.request(a.get("quote_id", ""), a.get("discount", "")), "🎫"),
    ("taxi_cancel", "Mandar o cartão de cancelamento do táxi atual. Só quando a pessoa pedir. Não cancela sozinho: quem cancela é o toque dela.",
     _params(), lambda a: TAXI.cancel(), "🛑"),
    ("taxi_ride", "Ler a corrida atual do TAXI.RIO: taxista, carro, placa, telefone e previsão.", _params(), lambda a: _ride(), "📍"),
    ("taxi_history", "Últimas corridas no TAXI.RIO, com o valor pago.", _params(), lambda a: {"rides": TAXI.history()}, "💸"),
    ("taxi_save_place", "Salvar um lugar que a pessoa pediu para guardar, como casa ou trabalho. Com address vazio, apaga.",
     _params(("name",), name="ex.: casa", address="endereço completo ou lat,lng"),
     lambda a: TAXI.save_place(a.get("name", ""), a.get("address") or ""), "📌"),
]


def register(ctx):
    for name, fn in RPC.items():
        ctx.register_rpc(name, lambda p, _fn=fn, **kw: _fn(p))
    ctx.register_skill("taxi-rio", HERE / "skills" / "taxi-rio" / "SKILL.md",
                       "Use quando o usuário fala de táxi, TAXI.RIO, taxista ou desconto no táxi no Rio.")
    for name, desc, params, fn, emoji in _TOOLS:
        ctx.register_tool(name=name, toolset="taxi-rio", schema={"name": name, "description": desc, "parameters": params},
                          handler=lambda args, _fn=fn, **kw: json.dumps(_safe(lambda: _fn(args or {})), ensure_ascii=False), emoji=emoji)
    if grana_kit.in_gateway():   # other processes load plugins too, and exit soon
        TAXI.resume()      # an order or a ride was under way when the engine restarted or reloaded the plugin
