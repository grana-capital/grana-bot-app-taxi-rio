"""What the app needs from Grana Bot: chat messages, cards and keeping the machine awake.
The route names and payload keys are the ones the Grana Bot router speaks."""
import json
import os
import time
import urllib.error
import urllib.request

HOME = os.environ.get("HERMES_HOME", "/data/home")
ROUTER = os.environ.get("ROUTER_PUB", "https://in.bot.grana.capital").rstrip("/")
TOKEN_FILE = os.environ.get("GRANA_MAQUINA_TOKEN_FILE", "/grana/maquina_token")


def post(route: str, body: dict, timeout: int = 60) -> tuple[int, dict]:
    with open(TOKEN_FILE) as f:
        tok = f.read().strip()
    req = urllib.request.Request(f"{ROUTER}/m/{route}", method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def say(text: str, *, card: dict | None = None, cid: str = "", whatsapp: bool = False) -> dict:
    """Post a message to the chat, with an optional card."""
    body = {"texto": text, "cid": cid, "whatsapp": whatsapp, **({"card": card} if card else {})}
    for _ in range(4):
        st, r = post("conversa", body)
        if st == 200:
            return r
        if st != 409:            # 409: the chat is busy answering
            break
        time.sleep(5)
    raise RuntimeError(f"conversa {st}")


def keep_awake() -> None:
    """One heartbeat: keeps the machine up for 1 min. Repeat it for longer."""
    with open(f"{HOME}/.keep-awake", "a"):
        pass
    os.utime(f"{HOME}/.keep-awake")
