"""TAXI.RIO passenger API: login, session and calls. Never logs, prints or returns the code or the token.

The token practically does not expire, so it is kept like a password: encrypted, in app-data/taxi-rio/account/, a folder
Grana Bot always deletes when the app is removed.
"""
from __future__ import annotations

import http.client
import json
import re
import secrets
import shutil
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from grana_kit import Store, write_private

API = "https://api-passenger.app.taxi.rio"
WSS = "wss://wss-passenger.app.taxi.rio"
VERSION = "4.1.23"
NONE, FINDING, WAITING, IN_RACE, FINISHED = 99, 110, 111, 112, (113, 114)
LOGIN_TTL, RESEND_S, TRIES = 600, 30, 5


class TaxiError(Exception):
    """code for the log and the bot; message for the person; extra for the bot."""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(code)
        self.code, self.message, self.extra = code, message, extra

    def view(self) -> dict:
        return {"error": self.code, "message": self.message, **self.extra}


class Unreachable(TaxiError):
    """No usable answer: the call may or may not have taken effect."""

    def __init__(self):
        super().__init__("unreachable", "O TAXI.RIO não respondeu agora. Tente de novo em instantes.")


class SessionExpired(TaxiError):
    def __init__(self):
        super().__init__("not_connected", "A conta do TAXI.RIO não está conectada. Abra Apps → TAXI.RIO e entre de novo.")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):      # the token must not follow a redirect to another host
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Api:
    def __init__(self, base: Path, api: str = API, wss: str = WSS):
        self.base, self.api, self.wss = Path(base), api, wss
        self.account = self.base / "account"
        self.login = Store(self.account / "login.json")
        self._cache: tuple | None = None

    # -- session --------------------------------------------------------------------------------------
    def _save(self, token: str, name: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
        write_private(self.account / "key", key)
        write_private(self.account / "session", nonce + AESGCM(key).encrypt(nonce, json.dumps({"t": token, "n": name}).encode(), b"taxi-rio"))

    def session(self) -> dict | None:
        """{t: token, n: name} or None. Reads the disk every time: another copy of the plugin may have disconnected."""
        try:
            raw, key = (self.account / "session").read_bytes(), (self.account / "key").read_bytes()
        except OSError:
            return None
        if self._cache and self._cache[0] == raw:
            return self._cache[1]
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            d = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], b"taxi-rio"))
        except (InvalidTag, ValueError):
            return None
        self._cache = (raw, d)
        return d

    def forget(self) -> None:
        self._cache = None
        shutil.rmtree(self.account, ignore_errors=True)

    def _device(self) -> dict:
        d = Store(self.base / "device.json").update(lambda d: d.setdefault("id", str(uuid.uuid4())))
        return {"deviceId": d, "appVersion": VERSION, "osName": "Android", "osVersion": "15",
                "phoneManufacturer": "GranaSmart", "phoneModel": "GranaSmart"}

    # -- calls ----------------------------------------------------------------------------------------
    def call(self, method: str, route: str, body=None, *, auth: bool = True, timeout: float = 30) -> tuple[int, object]:
        """(status, json). Never repeats a POST. A 401 ends the session."""
        headers = {"PassengerInfo": json.dumps({**self._device(), "timestamp": int(time.time() * 1000)}),
                   "User-Agent": "okhttp/4.12.0", "Accept": "application/json"}
        token = None
        if auth:
            token = (self.session() or {}).get("t")
            if not token:
                raise SessionExpired()
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        elif method == "POST":
            data = b""
        for attempt in range(2):
            req = urllib.request.Request(self.api + route, data=data, headers=headers, method=method)
            try:
                with _OPENER.open(req, timeout=timeout) as r:
                    st, raw = r.status, r.read()
            except urllib.error.HTTPError as e:
                try:
                    st, raw = e.code, e.read()
                except (OSError, http.client.HTTPException):
                    raise Unreachable() from None
            except (OSError, http.client.HTTPException):
                raise Unreachable() from None
            if st == 401 and auth and method == "GET" and attempt == 0:   # one stray 401 must not end a ride being followed
                time.sleep(1)
                continue
            break
        if st == 401 and auth:
            if (self.session() or {}).get("t") == token:
                self.forget()
            raise SessionExpired()
        try:
            return st, json.loads(raw) if raw else {}
        except ValueError:
            return st, {}

    def ok(self, method: str, route: str, body=None, **k):
        st, j = self.call(method, route, body, **k)
        if st >= 500:
            raise Unreachable()
        if st >= 300:
            raise TaxiError("refused", "O TAXI.RIO não aceitou a consulta." + said(j), status=st)
        return j

    def me(self) -> dict:
        j = self.ok("GET", "/aboutme/aboutMePassenger")
        p = j.get("payload") if isinstance(j, dict) else None
        if not isinstance(p, dict):
            raise TaxiError("unreadable", "O TAXI.RIO respondeu de um jeito que eu não entendi. Confira a corrida no app dele.")
        return p

    def race(self) -> dict:
        """The current ride, with an int statusId. An unreadable answer never counts as "no ride"."""
        r = self.me().get("currentRace")
        try:
            return {**r, "statusId": int(r["statusId"])}
        except (TypeError, KeyError, ValueError):
            raise TaxiError("unreadable", "O TAXI.RIO respondeu de um jeito que eu não entendi. Confira a corrida no app dele.") from None

    # -- login ----------------------------------------------------------------------------------------
    def send_code(self, email: str, phone: str) -> None:
        email, digits = email.strip(), re.sub(r"\D", "", phone)
        if len(digits) == 13 and digits.startswith("55"):
            digits = digits[2:]
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise TaxiError("email", "Confira o e-mail.")
        if not re.fullmatch(r"[1-9]\d9\d{8}", digits):
            raise TaxiError("phone", "Confira o celular: DDD e os 9 números.")
        last = self.login.read()
        if last.get("phone") == digits and time.time() - last.get("sent", 0) < RESEND_S:
            raise TaxiError("wait", "O código acabou de ser enviado. Espere meio minuto para pedir outro.")
        st, _ = self.call("POST", "/auth/authPassenger", {"login": email, "phoneNumber": digits, "useWhatsApp": True}, auth=False, timeout=20)
        if st >= 500:
            raise Unreachable()
        if st in (201, 202):       # paths nobody has walked with this API
            raise TaxiError("other_flow", "O TAXI.RIO pediu um passo a mais para esse e-mail e celular. Entre uma vez no app do TAXI.RIO com eles e tente de novo aqui.")
        if st != 200:
            raise TaxiError("refused", "O TAXI.RIO não reconheceu esse e-mail e celular. Use os mesmos do app dele.")
        self.login.update(lambda d: (d.clear(), d.update(email=email, phone=digits, sent=time.time(), tries=0)))

    def pending_login(self) -> dict | None:
        d = self.login.read()
        return d if d.get("phone") and time.time() - d["sent"] < LOGIN_TTL else None

    def enter(self, code: str) -> None:
        code = re.sub(r"\s|-", "", code)
        if not re.fullmatch(r"\d{6}", code):
            raise TaxiError("code", "O código tem 6 números.")
        d = self.pending_login()
        if not d:
            self.login.clear()
            raise TaxiError("late", "O código venceu. Peça outro.")
        if self.login.update(lambda x: x.update(tries=x.get("tries", 0) + 1) or x["tries"]) > TRIES:
            self.login.clear()
            raise TaxiError("tries", "Foram muitas tentativas. Peça outro código.")
        dev = self._device()
        st, j = self.call("POST", "/auth/loginRecovery", {
            "login": d["email"], "phoneNumber": d["phone"], "smsCode": code, "cityId": "", "appVersion": VERSION,
            "phoneModel": dev["phoneModel"], "phoneManufacturer": dev["phoneManufacturer"], "osVersion": dev["osVersion"],
            "osName": "android"}, auth=False, timeout=20)
        if st >= 500:
            raise Unreachable()
        if st != 200 or not isinstance(j, dict) or not isinstance(j.get("token"), str) or not j["token"]:
            raise TaxiError("code", "O TAXI.RIO não aceitou esse código. Confira e tente de novo.")
        self._save(j["token"], str(j.get("displayName") or "")[:40])
        self.login.clear()


def said(j) -> str:
    """What the server said, short, to show the person."""
    m = j.get("message") if isinstance(j, dict) else None
    return f" Ele respondeu: “{' '.join(m.split())[:140]}”." if isinstance(m, str) and m.strip() else ""
