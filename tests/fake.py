"""A fake TAXI.RIO on localhost: HTTP and, with `websockets`, the WebSocket. The scenario is set by the test, in memory."""
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN, CODE = "fake-token-abcdefghijklmnopqrstuvwxyz", "123456"
IDS = {0: "93", 10: "94", 20: "95", 30: "96", 40: "97"}
DRIVER = {"displayName": "João", "phoneNumber": "21900000000", "carModel": "Spin", "carLicensePlate": "ABC1D23"}


class Fake:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.handle(self, None)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                fake.handle(self, json.loads(self.rfile.read(n) or b"{}"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.api = f"http://127.0.0.1:{self.srv.server_port}"
        self.wss = "ws://127.0.0.1:9"
        try:
            from websockets.sync.server import serve
            self.ws = serve(self._ws, "127.0.0.1", 0)
            self.wss = f"ws://127.0.0.1:{self.ws.socket.getsockname()[1]}"
            threading.Thread(target=self.ws.serve_forever, daemon=True).start()
        except ImportError:
            self.ws = None

    def reset(self, **k):
        """status: the current ride. on_create: what POST create does. cancel: does it work?"""
        with self.lock:
            self.status, self.creates, self.cancels, self.calls = 99, 0, 0, []
            self.create_http, self.create_answers, self.create_makes_ride, self.create_delay = 202, True, True, 0
            self.timeout_s, self.cancel_works, self.down, self.expired = "1", True, False, False
            self.prices = {0: 35, 10: 32, 20: 28, 30: 25, 40: 21}
            self.street, self.points, self.city_http = "Rua do Teste", [], 200
            self.streets = {"-22.9,-43.17": "Avenida Central"}      # other points of the map, by "lat,lng"
            self.no_ride = 99                # the state once a search is cancelled
            self.default_payment, self.driver, self.final = 10, dict(DRIVER), "Finalizada"
            self.eta, self.position, self.race_id, self.body, self.login_http, self.beats = 600, None, "r1", None, 200, 0
            self.history = [{"raceId": "old", "createdAt": "20/12", "status": "Finalizada", "priceToPay": "R$ 22,38",
                             "geolocationData": {"origin": {"formattedAddress": "Rua A, 1"}, "destination": {"formattedAddress": "Rua B, 2"}}}]
            for a, v in k.items():
                assert hasattr(self, a), a
                setattr(self, a, v)

    def race(self):
        r = {"statusId": self.status}
        if self.status in (111, 112):
            r.update(raceId=self.race_id, driver=self.driver, routeDriverPassenger={"duration": {"value": self.eta}},
                     routeOriginDestination={"duration": {"value": 900}})
        return r

    def handle(self, h, body):
        path, get = h.path.split("?")[0], body is None

        def out(st, j):
            b = json.dumps(j).encode()
            h.send_response(st)
            h.send_header("Content-Length", str(len(b)))
            h.end_headers()
            h.wfile.write(b)
        with self.lock:
            self.calls.append(path)
        if self.down:
            return out(503, {})
        if path == "/auth/authPassenger":
            return out(self.login_http, {"message": "x"})
        if path == "/auth/loginRecovery":
            return out(200, {"token": TOKEN, "displayName": "Fulano"}) if body["smsCode"] == CODE else out(400, {"message": "código inválido"})
        if self.expired or h.headers.get("Authorization") != f"Bearer {TOKEN}":
            return out(401, {"message": "Token de autenticação inválido"})
        if path == "/aboutme/aboutMePassenger":
            return out(200, {"payload": {"user": {"displayName": "Fulano"}, "associatedPaymentMethod": {"pindex": self.default_payment},
                                         "listEligiblePaymentMethods": [{"pindex": x} for x in (1, 3, 2, 10, 5, 4)], "currentRace": self.race()}})
        if path == "/aboutme/getMyOriginCity":
            return out(self.city_http, {"cityId": "c1", "name": "Rio de Janeiro"} if self.city_http == 200 else {"message": "fora"})
        if path == "/maps/geocode/reverse":
            q = urllib.parse.parse_qs(h.path.partition("?")[2])
            street = self.streets.get(f"{q['lat'][0]},{q['lng'][0]}", self.street)
            return out(200, {"formattedAddress": street, "number": "10"} if street else {})
        if path == "/pickupPoints/byPosition":
            return out(200, {"pickupPoints": self.points}) if self.points else out(404, {})
        if path == "/races/getRouteDetails":
            return out(200, {"polyline": "abc", "distance": 5.22, "duration": 815})
        if path == "/races/fares":
            return out(200, [{"id": "59c424f09c4b6aa933bbed" + IDS[k], "fare": "x", "estimatedPrice": str(v), "amountOfDrivers": 9, "numberOfCars": 2}
                             for k, v in self.prices.items()])
        if path == "/races/raceHistory":
            return out(200, self.history)
        if path == "/races/raceHistoryById":
            return out(200, {"status": self.final, "priceToPay": "R$ 27,50", "raceDiscount": {"fare": "20%"}})
        if path == "/races/create":
            with self.lock:
                self.creates += 1
                self.body = body
                if self.create_makes_ride:
                    self.status = 110
            time.sleep(self.create_delay)
            if not self.create_answers:
                h.close_connection = True
                return h.connection.close()
            return out(self.create_http, {"message": "Procurando taxistas...", "raceId": self.race_id, "timeOut": self.timeout_s})
        if path == "/races/cancel":
            with self.lock:
                self.cancels += 1
                if self.cancel_works:
                    self.status = self.no_ride
            return out(200 if self.cancel_works else 500, {"message": "ok"})
        out(404 if get else 400, {"message": "nf"})

    def _ws(self, c):
        def read():
            for m in c:
                self.beats += json.loads(m)["statusId"] == 199
        threading.Thread(target=read, daemon=True).start()
        try:
            while True:
                time.sleep(.05)
                if self.position:
                    c.send(json.dumps({"statusId": 102, "payload": self.position}))
        except Exception:
            pass
