"""TAXI.RIO's WebSocket. It only wakes the polling up sooner: what counts is always the answer of the API."""
from __future__ import annotations

import json
import threading
import time


class Feed:
    def __init__(self, api, position: dict | None = None, learn=None, retry: float = 5):
        """position: {lat, lng, cityId} sent every 10 s while there is a ride, as the phone app does."""
        self.api, self.position, self.learn, self.retry = api, position, learn, retry
        self.driver: dict | None = None      # last known position of the taxi
        self._news, self._stop = threading.Event(), threading.Event()
        try:
            from websockets.sync.client import connect
        except ImportError:                 # not in this image: polling alone is enough
            return
        threading.Thread(target=self._run, args=(connect,), daemon=True, name="taxi-feed").start()

    def wait(self, seconds: float) -> None:
        self._news.wait(max(0, seconds))
        self._news.clear()

    def close(self) -> None:
        self._stop.set()
        self._news.set()

    def _run(self, connect) -> None:
        while not self._stop.is_set():
            token = (self.api.session() or {}).get("t")
            if not token:
                return
            try:
                with connect(self.api.wss, additional_headers={"Authorization": f"Bearer {token}"}, open_timeout=10) as ws:
                    beat = 0.0
                    while not self._stop.is_set():
                        if self.position and time.time() >= beat:
                            ws.send(json.dumps({"statusId": 199, "payload": self.position}))
                            beat = time.time() + 10
                        try:
                            self._read(ws.recv(timeout=2))
                        except TimeoutError:
                            continue
            except Exception:       # refused, dropped or changed format: the polling goes on
                pass
            self._stop.wait(self.retry)

    def _read(self, raw) -> None:
        m = json.loads(raw)
        kind, p = m.get("statusId"), m.get("payload")
        if self.learn:
            self.learn(f"ws {kind}", p)
        if kind == 102 and isinstance(p, dict):       # the taxi moved: no need to ask the API
            q = p.get("position") if isinstance(p.get("position"), dict) else p
            try:
                self.driver = {"lat": float(q["lat"]), "lng": float(q["lng"])}
            except (KeyError, TypeError, ValueError):
                pass
        elif kind != 101:                              # 101: taxis around, comes all the time
            self._news.set()
