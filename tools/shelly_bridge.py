#!/usr/bin/env python3
"""Shelly-Bridge: liest das Shelly-Universum per E1.31 (sACN) von QLC+ und setzt Helligkeit
und Farbe der Shelly-Bulbs per RPC (Gen2 und neuer).

QLC+ gibt das Universum per E1.31-Unicast an 127.0.0.1:5568 aus (steht so im erzeugten
Workspace). Geräte, Adressen und IPs kommen aus dem Patch-Plan (Typ „shelly“, Feld host).

Je Bulb läuft ein eigener Thread: er schickt nur Änderungen und höchstens alle --interval
Sekunden einen Befehl (WLAN schonen); dazwischen liegende Werte werden übersprungen.
Ist eine Bulb nicht erreichbar, wird es weiter versucht und beim Wiederkommen der aktuelle
Stand gesendet.

Kanäle der virtuellen Fixture: Dimmer, Rot, Grün, Blau, Weiß. Die Farbe wird auf ihren
hellsten Anteil normiert, die Helligkeit ergibt sich aus Dimmer × Farbintensität.

Beispiele:
  tools/shelly_bridge.py                     # show/patch.yaml, alle Bulbs mit host
  tools/shelly_bridge.py --probe 10.0.0.42   # Bulb prüfen: Modell, API, Farbtest
  tools/shelly_bridge.py --find              # alle Shellys im Netz der eingetragenen Bulbs suchen
"""

import argparse
import http.client
import json
import logging
import os
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
log = logging.getLogger("shelly")

E131_ID = b"ASC-E1.17\x00\x00\x00"
# Komponenten der Gen2+-RPC-API, in dieser Reihenfolge gesucht, mit ihrer Set-Methode
METHODS = {"rgbcct": "RGBCCT.Set", "rgbw": "RGBW.Set", "rgb": "RGB.Set", "light": "Light.Set"}
COMPONENTS = tuple(METHODS)
CT_WARM, CT_COLD = 2700, 6500                     # Bereich der RGBCCT-Bulb (Gen3)


# ---------------------------------------------------------------- Umrechnung

def to_shelly(dimmer, r, g, b, w, component):
    """DMX-Werte -> RPC-Parameter (ohne id)."""
    peak = max(r, g, b, w) if component != "light" else 255
    level = dimmer * peak / (255 * 255)
    if level <= 0:
        return {"on": False}
    params = {"on": True, "brightness": max(1, round(level * 100))}
    if component == "light":
        return params
    scale = 255 / peak
    if component == "rgbcct":
        if w >= max(r, g, b):
            # Weiß überwiegt: Weißmodus, Rotanteil (z. B. aus Amber) macht es wärmer
            warmth = max(0.0, min(1.0, (r - b) / w))
            params.update(mode="cct", ct=round(CT_COLD - warmth * (CT_COLD - CT_WARM)))
            return params
        r, g, b = min(255, r + w), min(255, g + w), min(255, b + w)
        scale = 255 / max(r, g, b)
        params.update(mode="rgb", rgb=[round(r * scale), round(g * scale), round(b * scale)])
        return params
    if component == "rgb":                       # kein Weißkanal: Weiß in RGB mischen
        r, g, b = min(255, r + w), min(255, g + w), min(255, b + w)
        scale = 255 / max(r, g, b)
        w = 0
    params["rgb"] = [round(r * scale), round(g * scale), round(b * scale)]
    if component == "rgbw":
        params["white"] = round(w * scale)
    return params


# ---------------------------------------------------------------- RPC

class Rpc:
    def __init__(self, host, timeout=2.0):
        self.host = host
        self.timeout = timeout
        self.conn = None
        self.msg_id = 0

    def call(self, method, params=None):
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, timeout=self.timeout)
        self.msg_id += 1
        body = json.dumps({"id": self.msg_id, "method": method, "params": params or {}})
        try:
            self.conn.request("POST", "/rpc", body, {"Content-Type": "application/json"})
            resp = self.conn.getresponse()
            data = json.loads(resp.read() or b"{}")
        except Exception:
            self.close()
            raise
        if "error" in data:
            raise RuntimeError(f"{method}: {data['error']}")
        return data.get("result", data)

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


def detect(rpc):
    """Komponente (rgbw/rgb/light) und id der ersten passenden Lampe."""
    status = rpc.call("Shelly.GetStatus")
    for comp in COMPONENTS:
        ids = sorted(int(k.split(":")[1]) for k in status if k.startswith(comp + ":"))
        if ids:
            return comp, ids[0]
    raise RuntimeError(f"keine Lampen-Komponente gefunden (vorhanden: {', '.join(status)})")


# ---------------------------------------------------------------- Bulb-Thread

class Bulb(threading.Thread):
    def __init__(self, name, host, address, interval, transition):
        super().__init__(daemon=True, name=name)
        self.host, self.address = host, address          # address 0-basiert
        self.interval, self.transition = interval, transition
        self.rpc = Rpc(host)
        self.wanted = None
        self.sent = None
        self.changed = threading.Event()
        self.comp = None
        self.online = None
        self.use_transition = transition > 0

    def update(self, dmx):
        vals = tuple(dmx[self.address:self.address + 5])
        if len(vals) == 5 and vals != self.wanted:
            self.wanted = vals
            self.changed.set()

    def run(self):
        while True:
            self.changed.wait(timeout=5)
            self.changed.clear()
            if self.wanted is None:
                continue
            try:
                if self.comp is None:
                    self.comp, self.comp_id = detect(self.rpc)
                    log.info("%s (%s): %s:%d erkannt", self.name, self.host, self.comp, self.comp_id)
                params = to_shelly(*self.wanted, self.comp)
                if params != self.sent:
                    self.send(params)
                if not self.online:
                    log.info("%s (%s) erreichbar", self.name, self.host)
                self.online = True
            except Exception as e:
                if self.online is not False:
                    log.warning("%s (%s) nicht erreichbar: %s", self.name, self.host, e)
                self.online = False
                self.sent = None                 # beim Wiederkommen aktuellen Stand senden
                self.changed.set()
                time.sleep(2)
                continue
            time.sleep(self.interval)

    def send(self, params):
        method = METHODS[self.comp]
        full = {"id": self.comp_id, **params}
        if self.use_transition and params.get("on"):
            full["transition_duration"] = self.transition
        try:
            self.rpc.call(method, full)
        except RuntimeError:
            if "transition_duration" not in full:
                raise
            # ältere Firmware kennt transition_duration nicht -> ohne weiter
            log.info("%s: ohne transition_duration", self.name)
            self.use_transition = False
            full.pop("transition_duration")
            self.rpc.call(method, full)
        self.sent = params
        log.debug("%s -> %s %s", self.name, method, full)


# ---------------------------------------------------------------- E1.31

def parse_e131(pkt):
    """(universe, dmx-bytes) oder None"""
    if len(pkt) < 126 or pkt[4:16] != E131_ID or pkt[125] != 0:   # Start-Code 0 = DMX
        return None
    universe = int.from_bytes(pkt[113:115], "big")
    count = int.from_bytes(pkt[123:125], "big") - 1
    return universe, pkt[126:126 + count]


def serve(bulbs, universe, listen):
    """Empfängt Unicast an listen und Multicast (239.255.x.y, QLC+-Standard) auf dessen Schnittstelle."""
    host, port = listen.rsplit(":", 1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", int(port)))
    group = f"239.255.{universe >> 8}.{universe & 0xff}"
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                    socket.inet_aton(group) + socket.inet_aton(host))
    log.info("warte auf E1.31-Universum %d (Unicast %s, Multicast %s)", universe, listen, group)
    for b in bulbs:
        b.start()
    # Nur einer Quelle folgen (CID im Paket): laufen zwei QLC+ gleichzeitig, würden sich die
    # Werte sonst ständig abwechseln. Schweigt die Quelle 3 s, wird die nächste übernommen.
    source, last_seen, warned = None, 0.0, set()
    while True:
        pkt, addr = sock.recvfrom(1024)
        res = parse_e131(pkt)
        if res is None or res[0] != universe:
            continue
        cid, now = (pkt[22:38], addr), time.monotonic()   # gleiche CID bei jeder QLC+-Instanz möglich
        if cid != source:
            if source is not None and now - last_seen < 3:
                if cid not in warned:
                    log.warning("zweite E1.31-Quelle für Universum %d (%s) wird ignoriert – läuft QLC+ doppelt?",
                                universe, addr[0])
                    warned.add(cid)
                continue
            log.info("E1.31 von QLC+ empfangen (%s)", addr[0])
            source = cid
        last_seen = now
        for b in bulbs:
            b.update(res[1])


# ---------------------------------------------------------------- Probe

def probe(host):
    rpc = Rpc(host, timeout=4)
    info = rpc.call("Shelly.GetDeviceInfo")
    print(f"Gerät: {info.get('app') or info.get('model')}  Modell {info.get('model')}  "
          f"Gen {info.get('gen')}  Firmware {info.get('ver')}  Name {info.get('name')}")
    comp, cid = detect(rpc)
    print(f"Lampen-Komponente: {comp}:{cid}")
    method = METHODS[comp]
    tests = [("Rot", (255, 255, 0, 0, 0)), ("Grün", (255, 0, 255, 0, 0)), ("Blau", (255, 0, 0, 255, 0)),
             ("Weiß kalt", (255, 0, 0, 0, 255)),
             ("Warmweiß (Talk)", (255, 180, 81, 0, 200)), ("Kerze, halbe Helligkeit", (128, 255, 160, 0, 0)),
             ("Aus", (0, 0, 0, 0, 0))]
    for label, dmx in tests:
        params = {"id": cid, **to_shelly(*dmx, comp)}
        print(f"  {label}: {method} {params}")
        rpc.call(method, params)
        time.sleep(1.5)
    print("Fertig. Wenn die Bulb die Farben gezeigt hat, passt alles.")


def shelly_info(host, timeout=3):
    """Geräte-Info (GET /shelly, ohne Anmeldung) oder None"""
    conn = http.client.HTTPConnection(host, timeout=timeout)
    try:
        conn.request("GET", "/shelly")
        info = json.loads(conn.getresponse().read())
        return info if "mac" in info else None
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return None
    finally:
        conn.close()


def find(hosts, known):
    """Shellys unter hosts auflisten; known: {host: id im Patch-Plan}"""
    with ThreadPoolExecutor(64) as pool:
        found = [(h, i) for h, i in zip(hosts, pool.map(shelly_info, hosts)) if i]
    for host, i in found:
        print(f"  {host:15} {i.get('name') or 'ohne Namen':24} {i.get('app') or i.get('type') or '?':16} "
              f"Gen {i.get('gen', 1)}  {i['mac']}  {known.get(host, 'noch nicht im Patch-Plan')}")
    print(f"{len(found)} Shellys gefunden")


# ---------------------------------------------------------------- main

def load_bulbs(plan_path, interval, transition):
    with open(plan_path, encoding="utf-8") as fh:
        plan = yaml.safe_load(fh)
    universes = plan["universes"]
    bulbs, uni = [], None
    for zone in plan["zones"].values():
        for f in zone.get("fixtures") or []:
            if f["type"] != "shelly":
                continue
            u = universes[f["universe"]]
            uni = u.get("e131_universe", u["number"])
            host = str(f.get("host") or "")
            if not host or host == "TODO":
                log.warning("%s: kein host im Patch-Plan, übersprungen", f["id"])
                continue
            bulbs.append(Bulb(f["id"], host, f["address"] - 1, interval, transition))
    return bulbs, uni


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan", nargs="?", default=os.path.join(ROOT, "show", "patch.yaml"))
    ap.add_argument("--probe", metavar="HOST", help="eine Bulb prüfen (Modell, API, kurzer Farbtest)")
    ap.add_argument("--find", metavar="NETZ", nargs="?", const="",
                    help="Shellys suchen, z. B. 192.168.1 (Standard: Netz der Bulbs im Patch-Plan)")
    ap.add_argument("--listen", default="127.0.0.1:5568", help="E1.31-Empfang (Standard: %(default)s)")
    ap.add_argument("--interval", type=float, default=0.2, help="Mindestabstand zwischen Befehlen je Bulb in s")
    ap.add_argument("--transition", type=float, default=0.5,
                    help="Überblendzeit der Bulb in s (0 = aus; ältere Firmware ignoriert es)")
    ap.add_argument("-v", "--verbose", action="store_true", help="jeden gesendeten Befehl anzeigen")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if args.probe:
        probe(args.probe)
        return
    if args.find is not None:
        with open(args.plan, encoding="utf-8") as fh:
            zones = yaml.safe_load(fh)["zones"].values()
        known = {str(f["host"]): f["id"] for z in zones for f in z.get("fixtures") or []
                 if f["type"] == "shelly" and f.get("host") not in (None, "TODO")}
        net = args.find or next((h.rsplit(".", 1)[0] for h in known), None)
        if not net:
            sys.exit("Kein Netz bekannt, bitte angeben: --find 192.168.1")
        find([f"{net}.{i}" for i in range(1, 255)], known)
        return
    bulbs, universe = load_bulbs(args.plan, args.interval, args.transition)
    if not bulbs:
        sys.exit("Keine Shelly-Bulbs mit host im Patch-Plan.")
    try:
        serve(bulbs, universe, args.listen)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
