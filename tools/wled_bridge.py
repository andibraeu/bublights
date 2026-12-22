#!/usr/bin/env python3
"""WLED-Bridge: liest das WLED-Universum per E1.31 (sACN) von QLC+ und schaltet das WLED-Gerät
per HTTP-API an/aus und auf Presets.

Verwendete Aufrufe: /win&T=0 (aus), /win&T=1 (an), /win&PL=<n> (Preset oder Playlist).
Gerät, Adresse und IP kommen aus dem Patch-Plan (Abschnitt „wled“, Feld host).

Kanäle der virtuellen Fixture: Aktiv (ab 128), Preset (Wert = Preset-Nummer 1–250, 0 = keins: nur
einschalten, ab 251 = aus). Ist nichts aktiv, läuft das Preset aus wled.default im Patch-Plan; ohne
diese Angabe ist das Gerät dann aus.

Dazu Live-Kanäle für Effekte im Takt: „Effekt läuft“, „Lauflicht läuft“, Rot, Grün, Blau (ganzes
Schild) und 12 Abschnitte. Solange ein Effekt läuft, schickt die Bridge die Farben per UDP (WLED-
Realtime, Protokoll DRGB, Port 21324); danach gibt sie das Schild frei und WLED macht mit seinem
Preset weiter. Vorrang: Aus > Effekt > gewähltes Preset > Lauflicht > Standard-Preset.

Per HTTP gesendet werden nur Änderungen. Ist das Gerät nicht erreichbar, wird es weiter
versucht und beim Wiederkommen der aktuelle Stand gesendet.

Beispiele:
  tools/wled_bridge.py -v                        # show/patch.yaml, zeigt jeden Befehl
  tools/wled_bridge.py --presets                 # Presets des Geräts, passend für den Patch-Plan
  tools/wled_bridge.py --presets 192.168.178.56  # dito, andere IP
  tools/wled_bridge.py --send 1                  # Preset 1 schalten (0 = aus)
  tools/wled_bridge.py --demo                    # Live-Test: Herzschlag und Lauflicht, ~6 s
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

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shelly_bridge import serve                    # noqa: E402  (E1.31-Empfang)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
log = logging.getLogger("wled")

SETTLE = 0.1            # beim Umschalten kurz warten, bis QLC+ alte und neue Szene gewechselt hat


UDP_PORT = 21324
FRAME = 1 / 30          # höchstens 30 Bilder/s (WLED zeigt ~35)
KEEPALIVE = 0.3         # unverändertes Bild wiederholen (UDP kann verloren gehen)
RELEASE = 0.15          # so lange muss ein Effekt weg sein, bis er als beendet gilt
CHANNELS = 19           # Aktiv, Preset, Effekt läuft, Lauflicht läuft, R, G, B, 12 Abschnitte


def pixels(vals, leds, colour):
    """Live-Kanäle -> RGB-Bytes: Abschnitte in der Lauflicht-Farbe, darüber die Farbe fürs ganze Schild"""
    rgb, segs = vals[4:7], vals[7:19]
    out = bytearray()
    for i in range(leds):
        level = segs[i * len(segs) // leds]
        out += bytes(max(c, k * level // 255) for c, k in zip(rgb, colour))
    return bytes(out)


def http_get(host, path, timeout=3.0):
    conn = http.client.HTTPConnection(host, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"{path}: HTTP {resp.status}")
        return body
    finally:
        conn.close()


def commands(old, new):
    """Aufrufe für den Wechsel old -> new; Zustand = None (unbekannt), 0 (aus) oder (Preset,)"""
    if new == 0:
        return ["/win&T=0"]
    out = [] if old else ["/win&T=1"]
    # Preset zuletzt: es bringt eigene Helligkeit mit
    if new[0]:
        out.append(f"/win&PL={new[0]}")
    return out


class Wled(threading.Thread):
    def __init__(self, name, host, address, default=None, leds=78, colour=(255, 130, 40), port=UDP_PORT):
        super().__init__(daemon=True, name=name)
        self.host, self.address = host, address          # address 0-basiert
        self.idle = (default,) if default else 0         # Zustand, wenn in QLC+ nichts aktiv ist
        self.wanted = None
        self.sent = None
        self.online = None
        self.changed = threading.Event()
        self.leds, self.colour = leds, colour
        self.udp = (host.split(":")[0], port)
        self.frame = None                        # aktuelles Live-Bild, None = kein Effekt
        self.last_live = 0.0
        self.live = threading.Event()

    def start(self):
        super().start()
        threading.Thread(target=self.stream, daemon=True, name=self.name + "-live").start()

    def update(self, dmx):
        vals = dmx[self.address:self.address + CHANNELS]
        if len(vals) < 2:
            return
        vals = vals.ljust(CHANNELS, b"\0")
        if vals[0] < 128:
            state = self.idle
        else:
            state = 0 if vals[1] > 250 else (vals[1],)
        if state != self.wanted:
            self.wanted = state
            self.changed.set()
        off = vals[0] >= 128 and state == 0
        effect = vals[2] or any(vals[4:7])
        chase = vals[3] and vals[0] < 128
        if not off and (effect or chase):
            self.frame, self.last_live = pixels(vals, self.leds, self.colour), time.monotonic()
            self.live.set()
        elif off or time.monotonic() - self.last_live > RELEASE:
            self.frame = None

    def stream(self):
        """Live-Bilder senden, solange ein Effekt läuft; danach das Schild freigeben"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        shown, sent_at, active = None, 0.0, False
        while True:
            frame, now = self.frame, time.monotonic()
            # Schweigt QLC+ (beendet), nicht ewig das letzte Bild halten
            if frame is not None and now - self.last_live > 2:
                frame = self.frame = None
            try:
                if frame is not None:
                    if not active:
                        log.debug("%s: Effekt live", self.name)
                    active = True
                    if frame != shown or now - sent_at > KEEPALIVE:
                        # DRGB: Protokoll 2, Rückkehr zum Preset nach 2 s ohne Daten, dann die Farben
                        sock.sendto(b"\x02\x02" + frame, self.udp)
                        shown, sent_at = frame, now
                elif active:
                    active, shown = False, None
                    log.debug("%s: Effekt fertig", self.name)
                    for _ in range(2):           # Timeout 0 = sofort freigeben
                        sock.sendto(b"\x02\x00", self.udp)
            except OSError:
                pass                             # WLAN weg: Fehler meldet schon die HTTP-Seite
            if active:
                time.sleep(FRAME)
            else:
                self.live.wait()
                self.live.clear()

    def run(self):
        while True:
            self.changed.wait()
            time.sleep(SETTLE)
            self.changed.clear()
            state = self.wanted
            if state == self.sent:
                continue
            try:
                for path in commands(self.sent, state):
                    http_get(self.host, path)
                    log.debug("%s -> http://%s%s", self.name, self.host, path)
                self.sent = state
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


def list_presets(host):
    """Presets als YAML-Zeilen für wled.presets im Patch-Plan"""
    presets = json.loads(http_get(host, "/presets.json", timeout=10))
    print("  presets:")
    for num, p in sorted(presets.items(), key=lambda kv: int(kv[0])):
        if num == "0" or not p:
            continue
        kind = "      # Playlist" if "playlist" in p else ""
        print(f"    {num}: {json.dumps(p.get('n') or f'Preset {num}', ensure_ascii=False)}{kind}")


def demo(wled):
    """Herzschlag und Lauflicht ohne QLC+"""
    threading.Thread(target=wled.stream, daemon=True).start()

    def show(seconds, rgb=(0, 0, 0), segs=()):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            lit = bytes(255 if s in segs else 0 for s in range(12))
            wled.frame, wled.last_live = pixels(bytes(4) + bytes(rgb) + lit, wled.leds, wled.colour), time.monotonic()
            wled.live.set()
            time.sleep(FRAME)

    print("Herzschlag")
    for _ in range(3):
        for level in (255, 140):
            for step in (1, .7, .4, .1, 0):
                show(.06, (round(level * step), 0, 0))
        show(.3)
    print("Lauflicht")
    for s in [*range(12), *range(10, -1, -1)]:
        show(.12, segs=(s,))
    wled.frame = None
    time.sleep(.3)
    print("Fertig, das Schild zeigt wieder sein Preset.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan", nargs="?", default=os.path.join(ROOT, "show", "patch.yaml"))
    ap.add_argument("--presets", metavar="HOST", nargs="?", const="", help="Presets des Geräts auflisten")
    ap.add_argument("--send", metavar="N", type=int, help="Preset N schalten (0 = aus) und beenden")
    ap.add_argument("--demo", action="store_true", help="Live-Test ohne QLC+ (Herzschlag, Lauflicht)")
    ap.add_argument("-v", "--verbose", action="store_true", help="jeden gesendeten Befehl anzeigen")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if args.presets:
        list_presets(args.presets)
        return
    with open(args.plan, encoding="utf-8") as fh:
        plan = yaml.safe_load(fh)
    spec = plan.get("wled") or {}
    host = str(spec.get("host") or "")
    if not host or host == "TODO":
        sys.exit("Kein WLED-Gerät mit host im Patch-Plan.")
    if args.presets is not None:
        list_presets(host)
        return
    if args.send is not None:
        for path in commands(None, (args.send,) if args.send else 0):
            print(f"http://{host}{path}")
            http_get(host, path)
        return
    wled = Wled(spec["id"], host, spec["address"] - 1, spec.get("default"), spec.get("leds", 78),
                spec.get("chase_color", (255, 130, 40)))
    if args.demo:
        demo(wled)
        return
    uni = plan["universes"][spec["universe"]]
    try:
        serve([wled], uni.get("e131_universe", uni["number"]),
              f"127.0.0.1:{uni.get('e131_port', 5568)}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
