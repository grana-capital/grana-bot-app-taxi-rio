"""End to end, no network: the real router <-> the real plugin, with the fake TAXI.RIO.
The bot prepares the card, it lands in the chat, and only the tap in the logged-in app orders the taxi."""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

AQUI = os.path.dirname(os.path.abspath(__file__))
BOT = os.environ.get("GRANA_BOT", "")   # pasta do código do Grana Bot: este teste usa o roteador de verdade
if not os.path.isfile(os.path.join(BOT, "router", "router.py")):
    sys.exit("defina GRANA_BOT=<pasta do grana-bot> para rodar este teste")
sys.path[:0] = [AQUI, os.path.join(BOT, "router")]
CASA = tempfile.mkdtemp(prefix="taxi-rotas-")
os.environ["HERMES_HOME"] = CASA
import fake as FK  # noqa: E402

F = FK.Fake()
os.environ["TAXI_RIO_API"], os.environ["TAXI_RIO_WSS"] = F.api, F.wss
import router as R  # noqa: E402

os.mkdir(CASA + "/catalog")                          # the catalog of this test is this repository, not the published commit
os.symlink(os.path.dirname(AQUI), CASA + "/catalog/taxi-rio")
with open(CASA + "/catalog.json", "w") as f:
    json.dump({"apps": [{"id": "taxi-rio", "repo": "grana-capital/grana-bot-app-taxi-rio", "commit": "0" * 40}]}, f)
R.APPS.pasta, R.APPS.lista = CASA + "/catalog", CASA + "/catalog.json"
import load  # noqa: E402

P = load.plugin()


class Ctx:
    rpc = {}
    t = {}

    def register_tool(self, name, handler, **k):
        self.t[name] = handler

    def register_skill(self, *a):
        pass

    def register_rpc(self, name, fn):
        self.rpc[name] = fn


P.register(Ctx())

BOM, FALHAS = 0, []


def ok(nome, cond, extra=""):
    global BOM
    BOM += bool(cond)
    if not cond:
        FALHAS.append(nome)
    print(("  ok   " if cond else "  FALHA ") + nome + (f"   ({extra})" if extra and not cond else ""))


EST = {"pessoa": {"apps": {"taxi-rio": {"versao": "0.1.0", "em": 1}}}}
R._llm_segredo = lambda: b"segredo-teste"
R.maq_token = lambda u: "maq-" + u + "-tok"
R.maq_user_do_token = lambda t: t[4:-4] if t.startswith("maq-") and t.endswith("-tok") else None
R._apps_ler = R.APPS._ler = lambda u: EST.get(u) or {}
R.conv_ler = lambda u, c: R.CONV.get((u, c))
R.conv_salvar = lambda u, c: None
R.conv_indice = lambda u: {"conv1": {"atualizada": 1}}
WA = []
R.wa_do_user = lambda u: "wa"
R.wa_proxy_enviar = lambda u, c: WA.append(c["text"]["body"]) or (200, b'{"messages": [{"id": "wamid.1"}]}')
R.avisos_canal = lambda u: "whatsapp"
R.CONV[("pessoa", "conv1")] = {"sid": None, "msgs": []}
R.na_fly = lambda u: True
R.fly_get = lambda *a, **k: 200
R.pag_indice = lambda u: {"outra0000001": {}}
R._bucket_json = lambda *a, **k: {}
LOGADO = {"v": "pessoa"}
R.H._app_user = lambda self: LOGADO["v"]


class Maquina(BaseHTTPRequestHandler):
    """O que o canal grana-web faz com POST /servico."""

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        fn = Ctx.rpc.get(d["nome"]) if d["app"] == "taxi-rio" else None
        b = json.dumps(fn(d["params"], session_id=None) if fn else {}).encode()
        self.send_response(200 if fn else 404)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def sobe(h):
    s = R.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}"


B, M = sobe(R.H), sobe(Maquina)
R._conv_req = lambda u, rota, d: urllib.request.Request(f"{M}/{rota}", method="POST", data=json.dumps(d).encode())
P.grana_kit.ROUTER, P.grana_kit.TOKEN_FILE = B, CASA + "/token"
open(CASA + "/token", "w").write(R.maq_token("pessoa"))
P.DATA.mkdir(parents=True, exist_ok=True)


(P.DATA / "config.json").write_text(json.dumps({"ride_cap": 100, "daily_cap": 200}))


def req(p, body, h=None):
    r = urllib.request.Request(B + p, method="POST", headers={"Content-Type": "application/json", **(h or {})},
                               data=json.dumps(body).encode())
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            return x.status, json.loads(x.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def cartoes():
    return [c for m in R.CONV[("pessoa", "conv1")]["msgs"] for c in m.get("cartoes") or []]


def wait(cond, s=8):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(.05)
    return False


T = P.TAXI
for k, v in dict(FIND_EVERY=.05, FOLLOW_EVERY=.05, GRACE=.4, FIND_MIN=.3, SETTLE=.02, RETRY=.1).items():
    setattr(T, k, v)
SPOT = {"street": "", "city": "Rio de Janeiro", "exact": True}
T.search = lambda q: [{"name": "Rua do Teste, 10", "lat": -22.95, "lng": -43.18, **SPOT} if "Teste" in q else {"name": "Galeão", "lat": -22.81, "lng": -43.25, **SPOT}]
A = "/app/api/apps/taxi-rio/"
SEEN = []
_log = R.log
R.log = lambda **k: SEEN.append(k)
msgs = lambda: [m["t"] for m in R.CONV[("pessoa", "conv1")]["msgs"] if m.get("t")]  # noqa: E731

print("1) conta pelo formulário da tela")
s, d = req(A + "conta", {})
ok("pede e-mail e celular", [c["chave"] for c in d.get("campos", [])] == ["email", "phone"] and d["conectada"] is False, str(d))
ok("erro chega em texto", "Confira o e-mail" in req(A + "conta_entrar", {"campos": {"email": "x", "phone": "1"}})[1]["erro"])
req(A + "conta_entrar", {"campos": {"email": "a@b.co", "phone": "21 99999-9999"}})
d = req(A + "conta", {})[1]
ok("depois pede o código", [c["chave"] for c in d["campos"]] == ["code"] and d["campos"][0]["max"] == 6)
req(A + "conta_entrar", {"campos": {"code": FK.CODE}})
ok("conectada", req(A + "conta", {})[1]["conectada"] is True)


tool = lambda n, **a: json.loads(Ctx.t[n](a, task_id="x"))  # noqa: E731

print("2) cartão e toque")
F.timeout_s = "20"
q = tool("taxi_quote", pickup="Rua do Teste 10", dropoff="Galeão")
ok("cota", len(q.get("options") or []) == 5, str(q)[:300])
r = tool("taxi_request", quote_id=q["quote_id"], discount="20")
c = (cartoes() or [{}])[0]
ok("cartão na conversa, sem id para o bot", r.get("preview") and c["id"] not in json.dumps(r) and [x[0] for x in c["linhas"]] == ["De", "Para", "Desembarque", "Desconto", "Pagamento"], str(c)[:400])
ok("a nota não foi cortada", c["nota"].endswith("mesmo assim."), c["nota"])
toque = {"id": c["id"], "acao": "yes", "cid": "conv1"}
LOGADO["v"] = None
ok("sem login: 401", req(A + "cartao", toque)[0] == 401)
LOGADO["v"] = "outro"
ok("outra conta: 404", req(A + "cartao", toque)[0] == 404)
LOGADO["v"] = "pessoa"
antes, R._em_curso = R._em_curso, lambda u: {"conv1": 1}
ok("bot no meio de um turno: espera", req(A + "cartao", toque)[0] == 409)
R._em_curso = antes
ok("ainda nenhum táxi", F.creates == 0)
out = []
th = [threading.Thread(target=lambda: out.append(req(A + "cartao", toque))) for _ in range(3)]
[x.start() for x in th]
[x.join() for x in th]
ok("três toques juntos, um táxi", wait(lambda: F.creates == 1) and not time.sleep(.3) and F.creates == 1 and all(x[1]["cartao"]["fim"].startswith("Procurando") for x in out), str(out)[:300])
F.status = 111
ok("aviso na conversa e no WhatsApp", wait(lambda: any("aceitou:" in t for t in msgs())) and any("ABC1D23" in t for t in WA))
ok("cartão atualizado no lugar", wait(lambda: cartoes()[0]["fim"] == "Um taxista aceitou.") and len(cartoes()) == 1)
s, d = R.pag_dados("pessoa", "app.taxi-rio", "servico", {"nome": "summary"})
ok("a página lê a corrida", s == 200 and d["dados"]["ride"]["ride"]["plate"] == "ABC1D23", str(d)[:200])
for n in ("card", "account_connect"):
    ok(f"a página não alcança {n}", R.pag_dados("pessoa", "app.taxi-rio", "servico", {"nome": n})[0] == 404)
F.status = 99
ok("valor final", wait(lambda: any("R$ 27,50" in t for t in msgs())))

print("3) segredo e remoção")
ok("código e token fora do log e da conversa", not any(x in json.dumps([SEEN, msgs(), WA], default=str) for x in (FK.CODE, FK.TOKEN)))
R.APPS.remover = lambda u, a, d: (200, {"ok": True})
s, d = R.app_apps_acao("pessoa", "taxi-rio", "remover", {})
ok("remover apaga a sessão", s == 200 and not (P.DATA / "account").exists())

print(f"\n{BOM} ok, {len(FALHAS)} falhas", flush=True)
os._exit(1 if FALHAS else 0)
