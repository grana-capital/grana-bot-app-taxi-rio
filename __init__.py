"""TAXI.RIO app: the bot's tools, and RPC, which Grana Bot calls for the page, the card and the account.
No tool orders or cancels a taxi: only `grana.card` does, and it is called by the person's tap."""
import json
import logging
import os
from typing import Annotated

import grana_kit
from hermes_sdk import Plugin
from pydantic import Field

from .taxi_api import API, WSS, Api, TaxiError
from .taxi_app import Taxi

logger = logging.getLogger(__name__)
plugin = Plugin()
APP = grana_kit.app(__file__, plugin)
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
for _name, _fn in RPC.items():
    APP.service(_name)(lambda _fn=_fn, **p: _fn(p))
APP.on_start(TAXI.resume)      # an order or a ride was under way when the engine restarted or reloaded the plugin


# -- the bot's tools ---------------------------------------------------------------------------------
@plugin.tool(toolset="taxi-rio", emoji="🔌")
@APP.answers(rules=True)
def taxi_status() -> dict:
    """Se a conta do TAXI.RIO está conectada, os tetos, os lugares salvos e a corrida atual. Chame primeiro. Traz as regras do app: siga-as. A conta se conecta em Apps → TAXI.RIO, não em Conexões."""
    return {**TAXI.state(), "saved_places": {k: v["name"] for k, v in TAXI.places.read().items()}, "ride": _safe(_ride)}


@plugin.tool(toolset="taxi-rio", emoji="🚕")
@APP.answers
def taxi_quote(
        pickup: Annotated[str, Field(description="de onde sai: endereço completo, lugar salvo ou lat,lng", min_length=1)],
        dropoff: Annotated[str, Field(description="para onde vai: o mesmo", min_length=1)],
        payment: Annotated[str | None, Field(description="pix, dinheiro, credito ou debito; só se a pessoa escolheu")] = None,
        pickup_point: Annotated[str | None, Field(description="ponto de embarque que a pessoa escolheu")] = None,
) -> dict:
    """Cotar um táxi do TAXI.RIO: tarifa normal e descontos, com estimativa e táxis perto. Não chama táxi."""
    return TAXI.quote(pickup, dropoff, payment or "", pickup_point or "")


@plugin.tool(toolset="taxi-rio", emoji="🎫")
@APP.answers
def taxi_request(
        quote_id: Annotated[str, Field(description="o que taxi_quote devolveu", min_length=1)],
        discount: Annotated[int, Field(description="0, 10, 20, 30 ou 40, escolhido pela pessoa")],
) -> dict:
    """Mandar o cartão do táxi com o botão Chamar o táxi. Não chama táxi sozinho: ele só sai com o toque da pessoa."""
    return TAXI.request(quote_id, discount)


@plugin.tool(toolset="taxi-rio", emoji="🛑")
@APP.answers
def taxi_cancel() -> dict:
    """Mandar o cartão de cancelamento do táxi atual. Só quando a pessoa pedir. Não cancela sozinho: quem cancela é o toque dela."""
    return TAXI.cancel()


@plugin.tool(toolset="taxi-rio", emoji="📍")
@APP.answers
def taxi_ride() -> dict:
    """Ler a corrida atual do TAXI.RIO: taxista, carro, placa, telefone e previsão."""
    return _ride()


@plugin.tool(toolset="taxi-rio", emoji="💸")
@APP.answers
def taxi_history() -> dict:
    """Últimas corridas no TAXI.RIO, com o valor pago."""
    return {"rides": TAXI.history()}


@plugin.tool(toolset="taxi-rio", emoji="📌")
@APP.answers
def taxi_save_place(
        name: Annotated[str, Field(description="ex.: casa", min_length=1)],
        address: Annotated[str | None, Field(description="endereço completo ou lat,lng")] = None,
) -> dict:
    """Salvar um lugar que a pessoa pediu para guardar, como casa ou trabalho. Com address vazio, apaga."""
    return TAXI.save_place(name, address or "")
