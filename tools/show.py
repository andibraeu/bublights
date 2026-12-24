#!/usr/bin/env python3
"""Erzeugt den Show-Workspace (QLC+ 5) aus dem Patch-Plan show/patch.yaml.

Inhalt des erzeugten Workspaces:

  * alle Geräte aus dem Patch-Plan, je Zone eine Fixture-Gruppe
  * je Zone Stimmungen (aus / statische Farbe / wandernde Palette), einen Tempo-Regler
    für die Paletten und einen Helligkeitsregler, der direkt auf die Dimmer-Kanäle wirkt
    (unabhängig davon, wer die Stimmung gestartet hat). Beim Retro Wash färben die Stimmungen
    nur die Ringe, Paletten laufen durch die 6 Segmente.
  * Zonen mit Retro Wash zusätzlich eine COB-Ebene (aus / glimmen / voll / Lauflichter) mit
    eigenem Tempo
  * Gesamt-Szenen: Scripts, die in jeder Zone die passende Stimmung starten und die
    übrigen Stimmungen der Zone stoppen
  * übergreifende Taster-Aktionen (Herzschlag, Welle durch den Raum) per OSC
  * Seite „Aktionen“: Taster-Aktionen für den Raum und die Retro-Wash-Aktionen der Bühne

Die Datei wird jedes Mal komplett neu erzeugt. Erhalten bleiben aus einer vorhandenen
Ziel-Datei nur die Ein-/Ausgabe-Konfiguration (Universen, Plugins) und von Hand gebundene
Eingänge/Tasten an Widgets (anhand des Pfads aus Beschriftungen).

Beispiel:
  tools/show.py                       # show/patch.yaml -> show/show.qxw
  tools/show.py plan.yaml -o test.qxw
"""

import argparse
import copy
import math
import os
import sys
import urllib.parse
import xml.etree.ElementTree as ET

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import retro_wash as rw                                         # noqa: E402
from retro_wash import INVALID_ID, Functions, Widgets, el, q   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Kanalbelegung je Gerätetyp (Schlüssel wie in fixture_types, Kanäle 0-basiert)
PROFILES = {
    "cameo":      {"dimmer": [0], "rgbwa": (3, 4, 5, 6, 7), "heads": 1},
    "uking-par":  {"dimmer": [0], "rgbw": (1, 2, 3, 4), "heads": 1},
    "party-spot": {"dimmer": [4], "rgbw": (0, 1, 2, 3), "heads": 1},
    "shelly":     {"dimmer": [0], "rgbw": (1, 2, 3, 4), "heads": 1},
    "strip":      {"dimmer": [], "rgb": (0, 1, 2), "heads": 1},
    "retro-wash": {"dimmer": [rw.DIMMER], "retro": True, "heads": 6},
    "relay-8":    {"dimmer": [], "relay": True, "heads": 1},
    "wled":       {"dimmer": [], "rgb": (4, 5, 6), "wled": True, "heads": 1},
}

# 7-Segment-Anzeige: Segmente je Ziffer (a = oben, im Uhrzeigersinn, g = Mitte)
DIGITS = {0: "abcdef", 1: "bc", 2: "abdeg", 3: "abcdg", 4: "bcfg",
          5: "acdfg", 6: "acdefg", 7: "abc", 8: "abcdefg", 9: "abcdfg"}
DISPLAY_COLOUR = 0x4E342E
WLED_COLOUR = 0x4A148C
# Live-Kanäle des WLED-Schilds (siehe tools/wled_bridge.py): „Effekt läuft“, „Lauflicht läuft“,
# Farbe über alles (rgb im Profil) und 12 Abschnitte = COBs der ersten beiden Retro Washes
WLED_HOLD, WLED_CHASE, WLED_SEG = 2, 3, range(7, 19)
WLED_EFFECTS = ("herzschlag", "welle", "lichtpunkt", "buehne", "lauflicht")
GLOBAL_ACTIONS = ("herzschlag", "welle", "lichtpunkt", "niete", "niete_kurz")

# Layout der Seite „Licht“ (Pixel)
PAGE_W, PAGE_H = 1920, 1080
BTN_W, BTN_H = 120, 75
ZONE_COLS = 3
MOOD_COLOURS = {"aus": 0x303030}
COB_COLOUR = 0x8D6E00

# COB-Ebene (nur Zonen mit Retro Wash): Schlüssel im Patch-Plan, Beschriftung, Lauflicht-Variante
# aus tools/retro_wash.py (None = eigene Szene)
COB_OPTIONS = {
    "aus":          ("Aus", None),
    "glimmen":      ("Glimmen", None),
    "voll":         ("Voll", None),
    "synchron":     ("Lauf synchron", "synchron"),
    "gegenlaeufig": ("Lauf gegenläufig", "gegenläufig"),
    "fortlaufend":  ("Lauf fortlaufend", "fortlaufend"),
    "schlange":     ("Schlange", "Schlange"),
    "oben-unten":   ("oben+unten", "oben+unten"),
}
SCENE_COLOUR, ACTION_COLOUR = 0x1B5E20, 0x8B1A1A


def clamp(v):
    return max(0, min(255, round(v)))


def rgb_mix(c):
    """Farbe {r,g,b,w,a} für reine RGB-Geräte: Amber aus Rot/Grün, Weiß (warm) aus allen dreien."""
    r, g, b, w, a = (c.get(k, 0) for k in "rgbwa")
    return tuple(map(clamp, (r + a + w, g + a * 0.45 + w * 0.85, b + w * 0.6)))


class Fixture:
    def __init__(self, fid, spec, ftype, zone, universe):
        self.id = fid
        self.key = spec["id"]
        self.type = spec["type"]
        self.spec = spec
        self.ftype = ftype
        self.zone = zone
        self.universe = universe          # 0-basiert
        self.address = spec["address"] - 1
        self.pos = spec.get("pos", [0, 0])
        self.profile = PROFILES[spec["type"]]
        self.slow = ftype.get("slow", False)

    def colour(self, c, cob=None):
        """Kanalwerte für eine Farbe {r,g,b,w,a}. Beim Retro Wash nur die Ringe; die COBs gehören der
        COB-Ebene – außer cob ist angegeben (Taster-Aktionen)."""
        if self.profile.get("retro"):
            return self.ring([c] * 6, cob)
        r, g, b, w, a = (c.get(k, 0) for k in "rgbwa")
        p = self.profile
        if "rgbwa" in p:
            return dict(zip(p["rgbwa"], map(clamp, (r, g, b, w, a))))
        r2, g2 = r + a, g + a * 0.45            # Amber aus Rot und Grün mischen
        if "rgbw" in p:
            return dict(zip(p["rgbw"], map(clamp, (r2, g2, b, w))))
        return dict(zip(p["rgb"], rgb_mix(c)))

    def ring(self, colours, cob=None):
        """Retro Wash: je Ringsegment eine Farbe (6 Stück); gleiche Farben setzen auch den Gesamt-RGB."""
        vals = {} if cob is None else {ch: cob for ch in rw.COB}
        mixed = [rgb_mix(c) for c in colours]
        if all(m == mixed[0] for m in mixed):
            vals.update(zip(rw.RGB, mixed[0]))
        for px, m in zip(rw.PIXEL, mixed):
            vals.update(zip(px, m))
        return vals

    def dimmer(self, value):
        return {ch: value for ch in self.profile["dimmer"]}


# ---------------------------------------------------------------- Plan laden

class Plan:
    def __init__(self, path):
        with open(path, encoding="utf-8") as fh:
            self.data = d = yaml.safe_load(fh)
        self.universes = {k: v["number"] - 1 for k, v in d["universes"].items()}
        self.zones = d["zones"]
        self.colors = d["colors"]
        self.palettes = d["palettes"]
        self.moods = d["moods"]
        self.fixtures = []
        for zkey, z in self.zones.items():
            for spec in z.get("fixtures") or []:
                ftype = d["fixture_types"][spec["type"]]
                self.fixtures.append(Fixture(len(self.fixtures), spec, ftype, zkey, self.universes[spec["universe"]]))
        # Anzeige: Gerät ohne Zone (keine Stimmungen, keine Raum-Aktionen)
        self.display = None
        if d.get("display"):
            spec = d["display"]
            self.display = Fixture(len(self.fixtures), spec, d["fixture_types"][spec["type"]], None,
                                   self.universes[spec["universe"]])
            self.fixtures.append(self.display)
        # WLED: ebenfalls ohne Zone
        self.wled = None
        if d.get("wled"):
            spec = d["wled"]
            self.wled = Fixture(len(self.fixtures), spec, d["fixture_types"][spec["type"]], None,
                                self.universes[spec["universe"]])
            self.fixtures.append(self.wled)
        self.check()

    def zone_fixtures(self, zkey):
        return [f for f in self.fixtures if f.zone == zkey]

    def check(self):
        errors, used = [], {}
        for f in self.fixtures:
            if f.type not in PROFILES:
                errors.append(f"{f.key}: unbekannter Typ {f.type}")
            n = f.ftype["channels"]
            for ch in range(f.address, f.address + n):
                other = used.get((f.universe, ch))
                if other:
                    errors.append(f"{f.key}: Kanal {ch + 1} in Universum {f.universe + 1} schon von {other} belegt")
                    break
                used[(f.universe, ch)] = f.key
        keys = [f.key for f in self.fixtures]
        errors += [f"ID {k} mehrfach vergeben" for k in set(keys) if keys.count(k) > 1]
        if self.display:
            spec, n = self.display.spec, self.display.ftype["channels"]
            outs = dict(spec.get("segments") or {})
            if sorted(outs) != list("abcdefg"):
                errors.append("display: segments braucht genau die Segmente a–g")
            if spec.get("frame"):
                outs["Rahmen"] = spec["frame"]
            for seg, out in outs.items():
                if not isinstance(out, int) or not 1 <= out <= n:
                    errors.append(f"display: Ausgang {out} für {seg} gibt es nicht (1–{n})")
            if len(set(outs.values())) != len(outs):
                errors.append("display: ein Relais-Ausgang ist mehrfach vergeben")
            if not 1 <= spec.get("countdown_from", 9) <= 9:
                errors.append("display: countdown_from muss zwischen 1 und 9 liegen")
            if not 0 <= spec.get("countdown_actions", 0) <= 9:
                errors.append("display: countdown_actions muss zwischen 0 und 9 liegen")
            for k, seq in (spec.get("sequences") or {}).items():
                if ("digits" in seq) == ("segments" in seq):
                    errors.append(f"display: Sequenz {k} braucht entweder digits oder segments")
                elif any(c not in "0123456789 " for c in str(seq.get("digits", ""))):
                    errors.append(f"display: Sequenz {k}: digits nur aus Ziffern und Leerzeichen (Pause)")
                elif any(c not in "abcdefg-" for st in seq.get("segments", []) for c in st):
                    errors.append(f"display: Sequenz {k}: segments nur aus a–g, - = Pause")
        oscs = [a["osc"] for a in self.data["global_actions"].values()] + \
            [s["osc"] for s in ((self.display.spec.get("sequences") or {}) if self.display else {}).values()]
        errors += [f"OSC-Nummer {n} mehrfach vergeben" for n in set(oscs) if oscs.count(n) > 1]
        errors += [f"OSC-Nummer {n} gehört den Retro-Wash-Aktionen (1–9)" for n in set(oscs) if 1 <= n <= 9]
        for a, spec in self.data["global_actions"].items():
            if a not in GLOBAL_ACTIONS:
                errors.append(f"global_actions: unbekannte Aktion {a} (möglich: {', '.join(GLOBAL_ACTIONS)})")
            elif a == "lichtpunkt" and spec.get("color", "eisblau") not in self.colors:
                errors.append(f"global_actions: lichtpunkt hat unbekannte Farbe {spec.get('color')}")
        wled_presets = (self.wled.spec.get("presets") or {}) if self.wled else {}
        for n in wled_presets:
            if not isinstance(n, int) or not 1 <= n <= 250:
                errors.append(f"wled: Preset-Nummer {n} gibt es nicht (1–250)")
        if self.wled:
            errors += [f"wled: unbekannter Effekt {e} (möglich: {', '.join(WLED_EFFECTS)})"
                       for e in self.wled.spec.get("effects") or [] if e not in WLED_EFFECTS]
        if self.wled and "default" in self.wled.spec and self.wled.spec["default"] not in wled_presets:
            errors.append(f"wled: default {self.wled.spec['default']} steht nicht unter wled.presets")
        for zkey, z in self.zones.items():
            for m in z["moods"]:
                mood = self.moods.get(m)
                if mood is None:
                    errors.append(f"Zone {zkey}: unbekannte Stimmung {m}")
                elif "color" in mood and mood["color"] not in self.colors:
                    errors.append(f"Stimmung {m}: unbekannte Farbe {mood['color']}")
                elif "palette" in mood:
                    pal = self.palettes.get(mood["palette"])
                    if pal is None:
                        errors.append(f"Stimmung {m}: unbekannte Palette {mood['palette']}")
                    else:
                        errors += [f"Palette {mood['palette']}: unbekannte Farbe {c}" for c in pal if c not in self.colors]
            for c in z.get("cobs") or []:
                if c not in COB_OPTIONS:
                    errors.append(f"Zone {zkey}: unbekannte COB-Option {c} (möglich: {', '.join(COB_OPTIONS)})")
            if z.get("cobs") and not any(f.type == "retro-wash" for f in self.zone_fixtures(zkey)):
                errors.append(f"Zone {zkey}: COB-Ebene ohne Retro Wash")
            for a in z.get("global_actions") or []:
                if a not in self.data["global_actions"]:
                    errors.append(f"Zone {zkey}: unbekannte Aktion {a}")
        for skey, s in self.data["scenes"].items():
            for zkey, m in s["zones"].items():
                if zkey not in self.zones:
                    errors.append(f"Szene {skey}: unbekannte Zone {zkey}")
                elif m not in self.zones[zkey]["moods"]:
                    errors.append(f"Szene {skey}: Zone {zkey} hat keine Stimmung {m}")
            for zkey, c in (s.get("cobs") or {}).items():
                if c not in (self.zones.get(zkey, {}).get("cobs") or []):
                    errors.append(f"Szene {skey}: Zone {zkey} hat keine COB-Option {c}")
            if "wled" in s and not (self.wled and (s["wled"] == "aus" or s["wled"] in wled_presets)):
                errors.append(f"Szene {skey}: WLED-Preset {s['wled']} steht nicht unter wled.presets")
        if errors:
            sys.exit("Fehler im Patch-Plan:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------- Engine

def build_iomap(plan, old):
    if old is not None:
        iomap = copy.deepcopy(old)
    else:
        iomap = el("InputOutputMap", children=[el("BeatGenerator", {"BeatType": "Internal", "BPM": 120})])
        names = {v: k for k, v in plan.universes.items()}
        for u in range(max(plan.universes.values()) + 1):
            iomap.append(el("Universe", {"Name": names.get(u, f"Universe {u + 1}").capitalize(), "ID": u}))
    universes = {u.get("ID"): u for u in iomap.findall(q("Universe"))}

    def universe_el(key):
        uid = str(plan.universes[key])
        if uid not in universes:
            universes[uid] = el("Universe", {"Name": key.capitalize(), "ID": uid})
            iomap.append(universes[uid])
        return universes[uid]

    # DMX-USB-Adapter fest zuordnen (Name mit Seriennummer); Eingänge (OSC) bleiben unberührt
    for key, spec in plan.data["universes"].items():
        name = spec.get("dmx_usb")
        if not name:
            continue
        uni = universe_el(key)
        outs = uni.findall(q("Output"))
        if any(o.get("Plugin") == "DMX USB" and o.get("Name") == name for o in outs):
            continue
        for o in outs:
            uni.remove(o)
        uni.append(el("Output", {"Plugin": "DMX USB", "Name": name, "UID": "", "Line": 0}, children=[
            el("PluginParameters", {"UniverseChannels": spec.get("channels", 512)})]))

    # OSC-Eingang für den Taster (Name = IP der Netzwerkschnittstelle, auf der QLC+ lauscht). Steht
    # im Patch-Plan, damit jede erzeugte Datei ihn hat – auch per „Load project“ geladen.
    osc = plan.data.get("osc") or {}
    if osc.get("interface"):
        uni = universe_el(osc["universe"])
        ins = uni.findall(q("Input"))
        if not any(i.get("Plugin") == "OSC" and i.get("Name") == osc["interface"] for i in ins):
            for i in ins:
                uni.remove(i)
            uni.insert(0, el("Input", {"Plugin": "OSC", "Name": osc["interface"], "UID": "", "Line": 0}))

    # Internes Universum mit Loopback: Gesamt-Szenen drücken darüber die COB-Buttons (siehe
    # build_scenes); Ausgang und Eingang derselben Loopback-Leitung
    for key, spec in plan.data["universes"].items():
        if not spec.get("loopback"):
            continue
        uni = universe_el(key)
        for tag in ("Input", "Output"):
            if uni.find(q(tag)) is None:
                uni.append(el(tag, {"Plugin": "Loopback", "Name": "Loopback 1", "UID": "", "Line": 0}))

    # Universen für Shelly- und WLED-Bridge: E1.31-Unicast an localhost (gefunden wird der Ausgang über
    # den Namen 127.0.0.1, den gibt es auf jedem Rechner). Ein von Hand gesetzter Ausgang bleibt.
    for key, spec in plan.data["universes"].items():
        if not spec.get("e131_local"):
            continue
        uid = plan.universes[key]
        uni = next((u for u in iomap.findall(q("Universe")) if u.get("ID") == str(uid)), None)
        if uni is None:
            uni = el("Universe", {"Name": key.capitalize(), "ID": uid})
            iomap.append(uni)
        if uni.find(q("Output")) is None:
            uni.append(el("Output", {"Plugin": "E1.31", "Name": "127.0.0.1", "UID": "127.0.0.1", "Line": 0}, children=[
                el("PluginParameters", {"multicast": 0, "ucastIP": "127.0.0.1", "ucastPort": spec.get("e131_port", 5568),
                                        "universe": spec.get("e131_universe", spec["number"])})]))
    return iomap


def build_fixtures(plan, helpers):
    out = []
    for f in plan.fixtures:
        t = f.ftype
        out.append(el("Fixture", children=[
            el("Manufacturer", text=t["manufacturer"]), el("Model", text=t["model"]), el("Mode", text=t["mode"]),
            el("ID", text=f.id), el("Name", text=f.key), el("Universe", text=f.universe),
            el("Address", text=f.address), el("Channels", text=t["channels"]),
            # Relais und WLED nie überblenden (sonst schalten sie mitten in der Blende bzw. die
            # Preset-Nummer läuft durch alle Werte dazwischen)
            *([el("ExcludeFade", text=",".join(map(str, range(4 if f.profile.get("wled") else t["channels"]))))]
              if f.profile.get("relay") or f.profile.get("wled") else [])]))
    for zkey, (fid, uni, addr, chans) in helpers.items():
        n = len(chans)
        out.append(el("Fixture", children=[
            el("Manufacturer", text="Generic"), el("Model", text="Generic"), el("Mode", text=f"{n} Channel"),
            el("ID", text=fid), el("Name", text=f"{zkey}-cob-tasten"), el("Universe", text=uni),
            el("Address", text=addr), el("Channels", text=n)]))
    for gid, (zkey, z) in enumerate(plan.zones.items()):
        fxs = plan.zone_fixtures(zkey)
        heads = [(f, h) for f in fxs for h in range(f.profile["heads"])]
        g = el("FixtureGroup", {"ID": gid}, children=[el("Name", text=z["name"]),
                                                       el("Size", {"X": max(len(heads), 1), "Y": 1})])
        for x, (f, h) in enumerate(heads):
            g.append(el("Head", {"X": x, "Y": 0, "Fixture": f.id}, h))
        out.append(g)
    return out


def scene_speed(func, fade_in, fade_out):
    func.find(q("Speed")).attrib.update({"FadeIn": str(fade_in), "FadeOut": str(fade_out)})


def script(F, name, folder, lines):
    fid, f = F._new("Script", name, folder)
    f.append(el("Speed", {"FadeIn": 0, "FadeOut": 0, "Duration": 0}))
    for line in lines:
        f.append(el("Command", text=urllib.parse.quote(line, safe="")))
    return fid


def build_zone_functions(F, plan, zkey, mood_fade=1500):
    """Stimmungen einer Zone. Rückgabe: {stimmung: (funktions-id, ist_palette, faktoren)}"""
    z = plan.zones[zkey]
    fxs = plan.zone_fixtures(zkey)
    folder, name = f"Zonen/{z['name']}", z["name"]
    T = plan.data["tempo"]["default"]
    out = {}
    for m in z["moods"]:
        mood = plan.moods[m]
        label = mood.get("label", m)
        if "palette" in mood:
            pal = [plan.colors[c] for c in plan.palettes[mood["palette"]]]
            # Jedes Gerät ist der Palette um einen Schritt voraus -> Farben wandern durch den Raum
            order = sorted(fxs, key=lambda f: (f.pos[0], f.pos[1]))
            steps = []
            for k in range(len(pal)):
                n = len(pal)
                # beim Retro Wash läuft die Palette zusätzlich durch die 6 Ringsegmente
                vals = {f.id: f.ring([pal[(k + i + px) % n] for px in range(6)]) if f.profile.get("retro")
                        else f.colour(pal[(k + i) % n]) for i, f in enumerate(order)}
                steps.append(F.scene(f"{name}: {label} {k + 1}", vals, folder + "/Schritte"))
            if mood.get("jump"):
                factors, speed = (1, 1, 4), (0, 0, T // 4)
            else:
                factors, speed = (6, 6, 6), (T, T, T)
            out[m] = (F.chaser(f"{name}: {label}", steps, folder, "Loop", speed), True, factors)
        else:
            vals = {f.id: f.colour(plan.colors[mood["color"]]) for f in fxs} if "color" in mood else {}
            fid = F.scene(f"{name}: {label}", vals, folder)
            scene_speed(F.items[-1], mood_fade, mood_fade)
            out[m] = (fid, False, None)
    return out


def display_values(plan):
    """Szenenwerte der Anzeige: (ziffer(k) -> Werte, Rahmen an -> Werte oder {})"""
    d = plan.display
    seg = {s: out - 1 for s, out in d.spec["segments"].items()}
    frame = d.spec.get("frame")

    def digit(k):
        return {d.id: {ch: 255 if s in (DIGITS[k] if k is not None else "") else 0 for s, ch in seg.items()}}

    return digit, ({d.id: {frame - 1: 255}} if frame else {})


def build_display(F, plan):
    """Anzeige: Ziffern 0–9, Aus, Rahmen. Rückgabe: {schlüssel: funktions-id} (leer ohne Anzeige)"""
    if not plan.display:
        return {}
    digit, frame = display_values(plan)
    A = "Anzeige"
    ids = {k: F.scene(f"Anzeige {k}", digit(k), A) for k in range(10)}
    # „Aus“ setzt nichts (HTP): im Solo-Frame stoppt es nur die laufende Ziffer; Rahmen extra
    ids["aus"] = F.scene("Anzeige aus", digit(None), A)
    if frame:
        ids["rahmen"] = F.scene("Anzeige Rahmen", frame, A)
    for k, seq in (plan.display.spec.get("sequences") or {}).items():
        ids[f"seq:{k}"] = build_sequence(F, plan, seq, A)
    return ids


def build_sequence(F, plan, seq, folder):
    """Ablauf auf der Anzeige: digits (Zeichenkette, Leerzeichen = Pause) oder segments (Liste von
    Segmentgruppen, „-“ = Pause), je Schritt ms (Standard 1000 – Relais/Röhren: ~1 Hz). Zweimal
    dasselbe hintereinander bekommt eine kurze Lücke, sonst sähe man nur ein langes Zeichen."""
    d = plan.display
    seg = {s: out - 1 for s, out in d.spec["segments"].items()}
    digits = seq.get("digits")
    shown = [DIGITS[int(c)] if c != " " else "" for c in str(digits)] if digits is not None \
        else [st.replace("-", "") for st in seq["segments"]]
    ms = seq.get("ms", 1000)
    cache = {}

    def scene(segs):
        key = "".join(sorted(segs))
        if key not in cache:
            cache[key] = F.scene(f"Anzeige {seq['label']}: {key or 'leer'}",
                                 {d.id: {ch: 255 if s in key else 0 for s, ch in seg.items()}}, folder)
        return cache[key]

    steps = []
    for i, segs in enumerate(shown):
        if i and segs and segs == shown[i - 1]:
            steps.append((scene(""), 0, 400, 0))
        steps.append((scene(segs), 0, ms, 0))
    return F.chaser(f"Anzeige: {seq['label']}", steps, folder)


def build_wled(F, plan):
    """WLED: Aus und je Preset eine Szene. Rückgabe: {"aus"|preset-nummer: funktions-id}"""
    if not plan.wled:
        return {}
    fid = plan.wled.id
    # Kanal 0 = An/Aus (HTP, beim Stoppen aus), Kanal 1 = Preset-Nummer. „Aus“ ist ein eigener
    # Wert (255): ist gar nichts aktiv, zeigt die Bridge das Preset aus wled.default
    ids = {"aus": F.scene("WLED aus", {fid: {0: 255, 1: 255}}, "WLED")}
    for n, label in (plan.wled.spec.get("presets") or {}).items():
        ids[n] = F.scene(f"WLED {n}: {label}", {fid: {0: 255, 1: n}}, "WLED")
    return ids


def wled_joins(plan, effect):
    return bool(plan.wled) and effect in (plan.wled.spec.get("effects") or [])


def wled_follow(F, plan, fxs, chaser_id, hold, heart=False):
    """Schild in die Schritte eines Retro-Wash-Chasers aufnehmen: jede COB steuert einen Abschnitt,
    Blitze in den Ringen (Gewitter) färben das ganze Schild. hold: Kanal, der anzeigt, dass der Effekt
    läuft (auch in den Pausen). heart: statt der Abschnitte alles rot."""
    items = {f.get("ID"): f for f in F.items}
    for sid in {st.text for st in items[str(chaser_id)].findall(q("Step"))}:
        scene, vals = items[sid], {hold: 255}
        for i, fx in enumerate(fxs[:2]):
            fv = next((v for v in scene.findall(q("FixtureVal")) if v.get("ID") == str(fx.id)), None)
            nums = list(map(int, fv.text.split(","))) if fv is not None and fv.text else []
            src = dict(zip(nums[::2], nums[1::2]))
            lit = {c: src[ch] for c, ch in enumerate(rw.COB) if src.get(ch)}
            if heart:
                vals[plan.wled.profile["rgb"][0]] = max([0, *lit.values()])
                continue
            vals.update({WLED_SEG[6 * i + c]: v for c, v in lit.items()})
            pixels = [[src.get(ch, 0) for ch in px] for px in rw.PIXEL]
            if not lit and any(map(any, pixels)):
                for ch, *v in zip(plan.wled.profile["rgb"], *pixels):
                    vals[ch] = max(vals.get(ch, 0), *v)
        scene.append(el("FixtureVal", {"ID": plan.wled.id}, ",".join(f"{c},{v}" for c, v in sorted(vals.items()))))


def build_retro(F, plan, display_ids=None):
    """Retro-Wash-Funktionen (Lauflichter, Aktionen) ohne eigene Farben. Rückgabe: ids aus retro_wash."""
    fxs = sorted((f for f in plan.fixtures if f.type == "retro-wash"), key=lambda f: (f.universe, f.address))
    if not fxs:
        return {}
    F.prefix = "Retro Wash"
    countdown = None
    if plan.display:
        # die Anzeige zählt beim Countdown mit (Ziffer in derselben Szene wie die COBs)
        digit, frame = display_values(plan)
        countdown = {"from": plan.display.spec.get("countdown_from", 9), "digit": digit, "frame": frame}
    ids = rw.build_functions(F, [f.id for f in fxs], colours=False, countdown=countdown)
    if wled_joins(plan, "lauflicht"):
        for _, fid, _ in ids["lauf"]:
            wled_follow(F, plan, fxs, fid, WLED_CHASE)
    if wled_joins(plan, "buehne"):
        for key in ("alle", "herz", "welle", "schlange", "obenunten", "gluehbirne", "funkeln", "countdown", "blitz"):
            if key in ids:
                wled_follow(F, plan, fxs, ids[key], WLED_HOLD, heart=key == "herz")
    if display_ids:
        # Die Relais-Kanäle sind HTP (beim Stoppen wieder aus) – eine stehende Ziffer würde sich mit
        # dem Countdown mischen. Deshalb vorher alle Anzeige-Buttons stoppen.
        stop = script(F, "Countdown: Anzeige freimachen", "Aktionen",
                      [f"stopfunction:{fid}" for fid in display_ids.values()])
        ids["countdown"] = collection(F, "Aktion: Countdown mit Anzeige", [stop, ids["countdown"]], "Aktionen")
    ids["fixtures"] = fxs
    # Herzschlag der Bühne wie der im ganzen Raum: COB-Hintergrund (Lauflicht, Voll) während der
    # Schläge dämpfen, sonst verwischt ein laufendes Lauflicht den Takt
    dimmed = fxs + ([plan.wled] if wled_joins(plan, "buehne") else [])
    mask = F.scene("Herz Hintergrund dunkel (Mask)", masked(dimmed, HEART_BACKGROUND), "Aktionen", blend="Mask")
    dark = F.chaser("Herz Hintergrund", [(mask, 0, chaser_duration(F, ids["herz"]), 0)], "Aktionen")
    ids["herz"] = collection(F, "Aktion: Herzschlag (Bühne)", [dark, ids["herz"]], "Aktionen")
    return ids


def chaser_duration(F, fid):
    """Laufzeit eines Chasers mit Zeiten pro Schritt (Summe aus Einblenden und Halten)"""
    f = next(f for f in F.items if f.get("ID") == str(fid))
    return sum(int(st.get("FadeIn")) + int(st.get("Hold")) for st in f.findall(q("Step")))


def run_time(F, fid):
    """Laufzeit eines Chasers (mit Ausblenden des letzten Schritts) oder einer Collection (längstes
    Mitglied); Szenen und Skripte 0"""
    f = next(f for f in F.items if f.get("ID") == str(fid))
    steps = f.findall(q("Step"))
    if f.get("Type") == "Collection":
        return max((run_time(F, st.text) for st in steps), default=0)
    if f.get("Type") == "Chaser" and steps:
        return chaser_duration(F, fid) + int(steps[-1].get("FadeOut"))
    return 0


def build_cob_layer(F, plan, zkey, retro, fade=1500):
    """COB-Ebene einer Zone: {option: (funktions-id, tempo-faktoren oder None)}"""
    z = plan.zones[zkey]
    fxs = [f for f in retro.get("fixtures", []) if f.zone == zkey]
    if not z.get("cobs") or not fxs:
        return {}
    F.prefix = "Show"
    folder = f"Zonen/{z['name']}"
    lauf = {label: (fid, factors) for label, fid, factors in retro["lauf"]}
    out = {}
    for key in z["cobs"]:
        label, variant = COB_OPTIONS[key]
        if variant:
            if variant in lauf:                       # Schlange/fortlaufend gibt es nur ab 2 Geräten
                out[key] = lauf[variant]
        elif key == "glimmen":
            out[key] = (retro["glimmen"], None)
        else:
            vals = rw.cobs([f.id for f in fxs], 255) if key == "voll" else {}     # „aus“: leere Szene
            fid = F.scene(f"{z['name']}: COBs {label}", vals, folder)
            scene_speed(F.items[-1], fade, fade)
            out[key] = (fid, None)
    return out


def cob_helpers(plan, cob_funcs):
    """Hilfs-Dimmer im Loopback-Universum, ein Kanal je COB-Option: {zone: (fixture-id, universum,
    startadresse, {option: kanal})}"""
    loop = [k for k, u in plan.data["universes"].items() if u.get("loopback")]
    zones = [z for z, c in cob_funcs.items() if c]
    if zones and not loop:
        sys.exit("COB-Ebene braucht ein Universum mit „loopback: true“ im Patch-Plan")
    out, fid, addr = {}, len(plan.fixtures), 0
    for zkey in zones:
        out[zkey] = (fid, plan.universes[loop[0]], addr, {k: i for i, k in enumerate(cob_funcs[zkey])})
        fid += 1
        addr += len(cob_funcs[zkey])
    return out


def build_scenes(F, plan, zone_funcs, cob_funcs, helpers, wled_ids):
    out = {}
    for skey, s in plan.data["scenes"].items():
        lines = []
        for zkey, m in s["zones"].items():
            funcs = zone_funcs[zkey]
            lines += [f"stopfunction:{fid}" for mk, (fid, *_) in funcs.items() if mk != m]
            lines.append(f"startfunction:{funcs[m][0]}")
        for zkey, c in (s.get("cobs") or {}).items():
            funcs = cob_funcs.get(zkey, {})
            if c in funcs:
                # Nicht direkt starten, sondern den COB-Button „drücken“ (Hilfskanal -> Loopback ->
                # Eingang des Buttons): nur dann wirkt der Submaster „Helligkeit COBs“ im Rahmen.
                # Vorher alles stoppen, damit der Druck nie einen laufenden Button ausschaltet.
                hid, _, _, chans = helpers[zkey]
                lines += [f"stopfunction:{fid}" for fid, _ in funcs.values()]
                lines += ["wait:50", f"setfixture:{hid} ch:{chans[c]} val:255", "wait:150",
                          f"setfixture:{hid} ch:{chans[c]} val:0"]
        if "wled" in s:
            lines += [f"stopfunction:{fid}" for k, fid in wled_ids.items() if k != s["wled"]]
            lines.append(f"startfunction:{wled_ids[s['wled']]}")
        out[skey] = script(F, f"Szene: {s['label']}", "Gesamt", lines)
    return out


HEART_BACKGROUND = 60          # Helligkeit des Hintergrunds zwischen den Herzschlägen (von 255)


def masked(fxs, value):
    """Mask-Werte: Dimmer-Kanäle, bei Geräten ohne Dimmer die Farbkanäle. Beim Retro Wash nur die
    COBs – sein Master-Dimmer wirkt auch auf die Ringe, und die sollen unverändert weiterlaufen."""
    out = {}
    for f in fxs:
        if f.profile.get("retro"):
            chans = list(rw.COB)
        elif f.profile.get("wled"):
            chans = list(WLED_SEG)            # Lauflicht; die Presets ruhen während des Effekts
        else:
            chans = f.profile["dimmer"] or list(f.profile.get("rgb", ()))
        out[f.id] = {ch: value for ch in chans}
    return out


def collection(F, name, fids, folder):
    """Startet die Funktionen gemeinsam, in dieser Reihenfolge"""
    fid, f = F._new("Collection", name, folder)
    for n, child in enumerate(fids):
        f.append(el("Step", {"Number": n}, child))
    return fid


def walk(fxs):
    """Weg durchs Habitat: vom Gerät ganz links immer zum nächsten noch nicht besuchten, danach
    Umwege entfernen (2-opt: Teilstücke umdrehen, solange der Weg kürzer wird; auch Anfang und
    Ende dürfen wandern). Läuft von links nach rechts."""
    def d(a, b):
        return math.dist(a.pos, b.pos)

    rest = sorted(fxs, key=lambda f: (f.pos[0], f.pos[1]))
    path = [rest.pop(0)]
    while rest:
        path.append(rest.pop(min(range(len(rest)), key=lambda i: d(path[-1], rest[i]))))
    better = True
    while better:
        better = False
        for i in range(len(path) - 1):
            for j in range(i + 1, len(path)):
                before = path[i - 1] if i else None
                after = path[j + 1] if j + 1 < len(path) else None
                old = (d(before, path[i]) if before else 0) + (d(path[j], after) if after else 0)
                new = (d(before, path[j]) if before else 0) + (d(path[i], after) if after else 0)
                if new < old - 1e-9:
                    path[i:j + 1] = reversed(path[i:j + 1])
                    better = True
    return path if path[0].pos[0] <= path[-1].pos[0] else path[::-1]


def build_global_actions(F, plan, display_ids=None):
    """Übergreifende Aktionen; nur Zonen, die teilnehmen, und keine langsamen Geräte (Shelly).
    Mit Anzeige zählt jede vorher herunter (display.countdown_actions); „Niete“ ist nur der Countdown."""
    def members(action):
        fxs = [f for f in plan.fixtures if not f.slow and f.zone
               and action in (plan.zones[f.zone].get("global_actions") or [])]
        return fxs + ([plan.wled] if fxs and wled_joins(plan, action) else [])

    def flash(fxs, colour, level):
        return {f.id: {**f.colour(colour, cob=level if colour.get("r") else None), **f.dimmer(level)} for f in fxs}

    def heart(fxs, level):
        """Herzschlag: Retro Wash nur COBs (Ringe und Dimmer bleiben), sonst Rot + Dimmer"""
        return {f.id: rw.cobs([f.id], level)[f.id] if f.profile.get("retro")
                else {**f.colour({"r": level}), **f.dimmer(level), **hold(f)} for f in fxs}

    def hold(f):
        """WLED: „Effekt läuft“, damit in den Pausen nicht das Preset durchblitzt"""
        return {WLED_HOLD: 255} if f.profile.get("wled") else {}

    A, ids = "Taster", {}
    acts = plan.data["global_actions"]

    fxs = members("herzschlag")
    if "herzschlag" in acts and fxs:
        stark = F.scene("Herz überall stark", heart(fxs, 255), A)
        schwach = F.scene("Herz überall schwach", heart(fxs, 140), A)
        pause = F.scene("Herz überall Pause", {f.id: hold(f) for f in fxs if hold(f)}, A)
        steps = []
        bpms = [78, 78, 76, 74, 72, 70, 68, 66, 63, 60, 58]
        for i, bpm in enumerate(bpms):
            cycle, gap, last = round(60000 / bpm), 300 + (78 - bpm), i == len(bpms) - 1
            steps += [(stark, 40, 60, 220), (pause, 0, gap - 100, 0), (schwach, 40, 40, 1000 if last else 300)]
            if not last:
                steps.append((pause, 0, cycle - gap - 80, 0))
        beat = F.chaser("Herzschlag überall: Schläge", steps, A)
        # Hintergrund abdunkeln: HTP kann nur aufhellen – bei voller Zonen-Helligkeit und hellen
        # Paletten/Lauflichtern sähe man die Schläge sonst kaum. Eine Mask-Szene dämpft alles, was
        # vor ihr gestartet wurde (Helligkeitsregler, Stimmungen, COBs), die danach gestarteten
        # Schläge nicht. Sie läuft so lange wie die Schläge und blendet dann zurück.
        total = sum(a + h for _, a, h, _ in steps)
        mask = F.scene("Herzschlag überall: Hintergrund dunkel (Mask)", masked(fxs, HEART_BACKGROUND), A,
                       blend="Mask")
        # ohne Ein-/Ausblenden: eine Mask blendet in Richtung 0, also dunkler statt zurück
        dark = F.chaser("Herzschlag überall: Hintergrund", [(mask, 0, total, 0)], A)
        ids["herzschlag"] = collection(F, "Aktion: Herzschlag überall", [dark, beat], A)

    fxs = members("welle")
    if "welle" in acts and fxs:
        # Geräte nach x gruppieren (alles innerhalb von 60 px leuchtet gemeinsam)
        groups = []
        for f in sorted(fxs, key=lambda f: f.pos[0]):
            if groups and f.pos[0] - groups[-1][0].pos[0] < 60:
                groups[-1].append(f)
            else:
                groups.append([f])
        weiss = {"r": 255, "g": 255, "b": 255, "w": 255}
        wave = [F.scene(f"Welle Raum {i + 1}", flash(g, weiss, 255), A) for i, g in enumerate(groups)]
        order = list(range(len(wave))) + list(range(len(wave) - 2, -1, -1))
        ms = rw.step_ms(order, 220, 7000)
        ids["welle"] = F.chaser("Aktion: Welle durch den Raum", [(wave[i], 80, ms, 700) for i in order], A)

    fxs = members("lichtpunkt")
    if "lichtpunkt" in acts and fxs:
        colour = plan.colors[acts["lichtpunkt"].get("color", "eisblau")]
        path = walk(fxs)
        held = {f.id: hold(f) for f in fxs if hold(f)}       # Schild: Preset ruht, solange der Punkt läuft
        # Retro Wash: nur die Ringe (dazu sein Master-Dimmer), die COBs sind weiß
        dots = [F.scene(f"Lichtpunkt {i + 1}", {**held, f.id: {**f.colour(colour), **f.dimmer(255), **hold(f)}}, A)
                for i, f in enumerate(path)]
        # weich ein, langsam aus: der Punkt zieht einen kurzen Schweif hinter sich her
        point = F.chaser("Lichtpunkt: Weg", [(d, 150, rw.step_ms(dots, 350, 8000), 700) for d in dots], A)
        # wie beim Herzschlag den Hintergrund dämpfen, sonst geht der Punkt in hellen Stimmungen unter
        mask = F.scene("Lichtpunkt: Hintergrund dunkel (Mask)", masked(fxs, HEART_BACKGROUND), A, blend="Mask")
        dark = F.chaser("Lichtpunkt: Hintergrund", [(mask, 0, run_time(F, point), 0)], A)
        ids["lichtpunkt"] = collection(F, "Aktion: Lichtpunkt wandert", [dark, point], A)

    n = plan.display.spec.get("countdown_actions", 0) if plan.display else 0
    if n or (plan.display and ("niete" in acts or "niete_kurz" in acts)):
        # Countdown auf der Anzeige, je Ziffer 1 s (Relais + Röhren: nicht schneller als ~1 Hz). Wie
        # beim Countdown der Bühne vorher alle Anzeige-Buttons stoppen (Relais-Kanäle sind HTP).
        digit, _ = display_values(plan)
        nums = [(F.scene(f"Raum-Countdown {k}", digit(k), A), 0, 1000, 0) for k in range(n, 0, -1)]
        free = script(F, "Raum-Countdown: Anzeige freimachen", A,
                      [f"stopfunction:{fid}" for fid in (display_ids or {}).values()]) if display_ids else None

        def counted(label, steps, countdown=True):
            ch = F.chaser(f"{label}: Ablauf", (nums if countdown else []) + steps, A)
            return collection(F, f"Aktion: {label}", [free, ch], A) if free else ch

        if n:
            ids = {k: counted(f"{acts[k]['label']} mit Countdown", [(fid, 0, run_time(F, fid) + 500, 0)])
                   for k, fid in ids.items()}
        if "niete" in acts or "niete_kurz" in acts:
            g = plan.display.spec["segments"]["g"] - 1
            strich = F.scene("Niete: Mittelstrich", {plan.display.id: {**digit(None)[plan.display.id], g: 255}}, A)
            leer = F.scene("Niete: leer", digit(None), A)
        if "niete" in acts:
            # Niete: nach dem Countdown nur der Mittelstrich, blinkt zweimal
            ids["niete"] = counted(acts["niete"]["label"], [(strich, 0, 1500, 0), (leer, 0, 500, 0), (strich, 0, 2000, 0)])
        if "niete_kurz" in acts:
            # nur die Niete, ohne Countdown: Mittelstrich blinkt dreimal (1 s an, 1 s aus – Relais-Takt)
            ids["niete_kurz"] = counted(acts["niete_kurz"]["label"],
                                        [(strich, 0, 1000, 0), (leer, 0, 1000, 0)] * 2 + [(strich, 0, 1500, 0)],
                                        countdown=False)
    return ids


# ---------------------------------------------------------------- Virtual Console

def page_frame(caption, wid, children, height=PAGE_H):
    f = el("Frame", {"Caption": caption, "ID": wid}, children=[
        el("Appearance", children=[el("Font", text="Roboto Condensed,16,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,,0,0")]),
        el("WindowState", {"Visible": "True", "X": 0, "Y": 0, "Width": PAGE_W, "Height": height}),
        el("AllowResize", text="False"), el("ShowHeader", text="False"), el("ShowEnableButton", text="True"),
        el("Collapsed", text="False"), el("Disabled", text="False")])
    f.extend(children)
    return f


def resize(widget, w, h):
    ws = widget.find(q("WindowState"))
    ws.set("Width", str(w))
    ws.set("Height", str(h))
    return widget


def level_slider(W, caption, fxs, x, y, h):
    lvl = el("Level", {"LowLimit": 0, "HighLimit": 255, "Value": 255})
    for f in fxs:
        for ch in f.profile["dimmer"]:
            lvl.append(el("Channel", {"Fixture": f.id}, ch))
    return el("Slider", {"Caption": caption, "ID": W._id(), "WidgetStyle": "Slider",
                         "InvertedAppearance": "false"}, children=[
        W.ws(x, y, 80, h), el("SliderMode", {"ValueDisplayStyle": "Percentage"}, "Level"), lvl])


SOLO_W = 20 + 2 * BTN_W + 8
DIAL_W = 190


def solo_buttons(W, caption, items, x, colours, inputs=None, extra=(), width=None):
    """items: [(schlüssel, beschriftung, funktions-id)] als Solo-Frame mit zwei Spalten.
    inputs: {schlüssel: (universum, kanal)} als Eingang des Buttons; extra: weitere Widgets."""
    btns = []
    for i, (key, label, fid) in enumerate(items):
        b = resize(W.button(label, fid, 10 + (BTN_W + 8) * (i % 2), 40 + (BTN_H + 8) * (i // 2),
                            colours.get(key, colours.get(None))), BTN_W, BTN_H)
        if inputs and key in inputs:
            b.append(el("Input", {"ID": 0, "Universe": inputs[key][0], "Channel": inputs[key][1]}))
        btns.append(b)
    rows = (len(items) + 1) // 2
    return W.frame(caption, x, 40, width or SOLO_W, 50 + rows * (BTN_H + 8), btns + list(extra), solo=True)


def zone_width(plan, zkey, cob_funcs):
    """Breite des Zonen-Rahmens in Spalten (1, mit COB-Ebene 2)"""
    return 2 if cob_funcs.get(zkey) else 1


def zone_frame(W, plan, zkey, funcs, cobs, helper, x, y, w, h):
    z = plan.zones[zkey]
    inner_h = h - 50
    items = [(m, plan.moods[m].get("label", m), funcs[m][0]) for m in z["moods"]]
    children = [solo_buttons(W, "Stimmung", items, 10, {**MOOD_COLOURS, None: 0x37474F})]
    x2 = 10 + SOLO_W + 10
    if cobs:
        items = [(k, COB_OPTIONS[k][0], fid) for k, (fid, _) in cobs.items()]
        _, uni, addr, chans = helper
        rows = (len(items) + 1) // 2
        # Submaster: dimmt die COB-Funktionen der Buttons in diesem Rahmen (auch wenn eine
        # Gesamt-Szene sie über den Loopback-Eingang „gedrückt“ hat)
        sub = el("Slider", {"Caption": "Helligkeit COBs", "ID": W._id(), "WidgetStyle": "Slider",
                            "InvertedAppearance": "false"}, children=[
            W.ws(SOLO_W, 40, 80, rows * (BTN_H + 8) - 8),
            el("SliderMode", {"ValueDisplayStyle": "Percentage"}, "Submaster"),
            el("Level", {"LowLimit": 0, "HighLimit": 255, "Value": 255})])
        inputs = {k: (uni, addr + ch) for k, ch in chans.items()}
        children.append(solo_buttons(W, "COBs", items, x2, {"aus": 0x303030, None: COB_COLOUR}, inputs, [sub],
                                     SOLO_W + 90))
        x2 += SOLO_W + 90 + 10
    pal = [(fid, fac) for fid, is_pal, fac in funcs.values() if is_pal]
    if pal:
        t = plan.data["tempo"]
        dial = W.speeddial("Tempo Farben" if cobs else "Tempo", [fid for fid, _ in pal], x2, 40, t["default"],
                           [fac for _, fac in pal], 60000, list(t["presets"].items()))
        children.append(resize(dial, DIAL_W, inner_h))
        x2 += DIAL_W + 10
    runs = [(fid, fac) for fid, fac in cobs.values() if fac]
    if runs:
        dial = W.speeddial("Tempo COBs", [fid for fid, _ in runs], x2, 40, 1200, [fac for _, fac in runs], 10000,
                           [("Standard", 1200), ("Langsam", 2500), ("Schnell", 600)])
        children.append(resize(dial, DIAL_W, inner_h))
    children.append(level_slider(W, "Helligkeit", plan.zone_fixtures(zkey), w - 90, 40, inner_h))
    return W.frame(z["name"], x, y, w, h, children)


def build_rooms_page(W, plan, zone_funcs, cob_funcs, helpers, scene_ids, action_ids, y0=0):
    """Widgets der Seite „Räume“ und deren Höhe."""
    osc = plan.data["global_actions"]
    top = [resize(W.button(plan.data["scenes"][k]["label"], fid, 10 + 128 * i, 40, SCENE_COLOUR), BTN_W, BTN_H)
           for i, (k, fid) in enumerate(scene_ids.items())]
    x = 10 + 128 * len(scene_ids) + 30
    top.append(resize(W.button("Alles stoppen", INVALID_ID, x, 40, 0x8B0000, action="StopAll"), BTN_W, BTN_H))
    x += 128 + 30
    for i, (k, fid) in enumerate(action_ids.items()):
        # ohne OSC: das bekommt der gleiche Button auf der Seite „Aktionen“ (zwei Buttons mit
        # derselben Funktion am selben Eingang würden sie gleich wieder stoppen)
        top.append(resize(W.button(osc[k]["label"], fid, x + 128 * i, 40, ACTION_COLOUR), BTN_W, BTN_H))
    children = [W.frame("Gesamt", 10, y0 + 10, PAGE_W - 40, 130, top)]
    zw = (PAGE_W - 40 - 10 * (ZONE_COLS - 1)) // ZONE_COLS
    max_rows = max(max(len(z["moods"]), len(cob_funcs.get(k, {}))) for k, z in plan.zones.items())
    zh = 100 + ((max_rows + 1) // 2) * (BTN_H + 8)
    col = row = 0
    for zkey in plan.zones:
        span = zone_width(plan, zkey, cob_funcs)
        if col + span > ZONE_COLS:
            col, row = 0, row + 1
        children.append(zone_frame(W, plan, zkey, zone_funcs[zkey], cob_funcs.get(zkey, {}), helpers.get(zkey),
                                   10 + col * (zw + 10), y0 + 150 + row * (zh + 10), span * zw + (span - 1) * 10, zh))
        col += span
    return children, y0 + 150 + (row + 1) * (zh + 10)


def display_frame(W, plan, display_ids, x, y):
    """Anzeige: Ziffern, Aus und Sequenzen in einem Solo-Frame (immer nur eins), Rahmen extra.
    Rückgabe: (frame, höhe)"""
    keys = list(range(10)) + ["aus"]
    btns = [resize(W.button("Aus" if k == "aus" else str(k), display_ids[k], 10 + 68 * (i % 6),
                            40 + 68 * (i // 6), 0x303030 if k == "aus" else DISPLAY_COLOUR), 60, 60)
            for i, k in enumerate(keys)]
    seqs = plan.display.spec.get("sequences") or {}
    # Sequenzen darunter, je Button zwei Ziffern-Spalten breit, mit OSC für den Taster
    btns += [resize(W.button(seq["label"], display_ids[f"seq:{k}"], 10 + 136 * (i % 3), 40 + 136 + 68 * (i // 3),
                             DISPLAY_COLOUR, osc=f"/aktion/{seq['osc']}"), 128, 60)
             for i, (k, seq) in enumerate(seqs.items())]
    solo_h = 40 + 68 * (2 + (len(seqs) + 2) // 3) + 10
    children = [W.frame("Ziffer", 10, 10, 20 + 68 * 6, solo_h, btns, solo=True)]
    w = 20 + 68 * 6 + 10
    if "rahmen" in display_ids:
        children.append(resize(W.button("Rahmen", display_ids["rahmen"], w, 50, DISPLAY_COLOUR), BTN_W, BTN_H))
        w += BTN_W + 10
    h = solo_h + 30
    return W.frame(plan.display.spec.get("name", "Anzeige"), x, y, w + 10, h, children), h


def wled_frame(W, plan, wled_ids, x, y):
    """WLED: Aus und Presets in einem Solo-Frame (immer nur eins)."""
    presets = plan.wled.spec.get("presets") or {}
    per_row = min(len(wled_ids), (PAGE_W - 20 - x) // (BTN_W + 8))
    btns = [resize(W.button("Aus" if k == "aus" else str(presets[k]), fid, 10 + (BTN_W + 8) * (i % per_row),
                            40 + (BTN_H + 8) * (i // per_row), 0x303030 if k == "aus" else WLED_COLOUR),
                   BTN_W, BTN_H) for i, (k, fid) in enumerate(wled_ids.items())]
    rows = (len(btns) + per_row - 1) // per_row
    h = 50 + rows * (BTN_H + 8)
    return W.frame(plan.wled.spec.get("name", "WLED"), x, y, 12 + per_row * (BTN_W + 8), h, btns, solo=True), h


def build_actions_page(W, plan, retro, action_ids, display_ids=None, wled_ids=None):
    """Seite „Aktionen“: alles Einmalige, mit den OSC-Pfaden für den Taster."""
    osc = plan.data["global_actions"]
    room = [W.button(osc[k]["label"], fid, 10 + 140 * i, 40, ACTION_COLOUR, osc=f"/aktion/{osc[k]['osc']}")
            for i, (k, fid) in enumerate(action_ids.items())]
    room_w = max(300, 20 + 140 * len(room))
    frames = [W.frame("Raum", 10, 10, room_w, 140, room)]
    # rechts neben „Raum“ und „Bühne“ (Bühne: 6 Buttons breit): Anzeige, darunter WLED
    right_x, right_y = 10 + max(room_w, 20 + 140 * 6 if retro else 0) + 20, 10
    if display_ids:
        frame, h = display_frame(W, plan, display_ids, right_x, right_y)
        frames.append(frame)
        right_y += h + 10
    if wled_ids:
        frame, h = wled_frame(W, plan, wled_ids, right_x, right_y)
        frames.append(frame)
        right_y += h + 10
    if retro:
        # Bühne: Retro-Wash-Aktionen mit festen OSC-Nummern (1–9; Schlange nur ab 2 Geräten)
        acts = [("Alle COBs 5 s", "alle", 0x007583, 1), ("Herzschlag", "herz", 0x8B1A1A, 2),
                ("Welle", "welle", 0x5A5A5A, 3), ("Schlange", "schlange", 0x2E7D32, 5),
                ("oben+unten", "obenunten", 0x1565C0, 6), ("Glühbirne", "gluehbirne", 0x8D6E00, 7),
                ("Funkeln", "funkeln", 0x455A64, 8), ("Countdown", "countdown", 0xBF360C, 9)]
        acts = [a for a in acts if a[1] in retro]
        per_row = 6
        btns = [W.button(cap, retro[key], 10 + 140 * (i % per_row), 40 + 100 * (i // per_row), colour,
                         osc=f"/aktion/{num}") for i, (cap, key, colour, num) in enumerate(acts)]
        y = 40 + 100 * ((len(acts) + per_row - 1) // per_row)
        # Gewitter: drei Buttons an derselben Adresse und Taste G – COBs und Himmel bleiben dunkel,
        # solange gehalten wird (per Taster über die Impulsdauer)
        btns += [W.button("Gewitter (Taste G halten)", retro["blitz"], 10, y, 0x1A237E, osc="/aktion/4", key="G"),
                 W.button("COBs aus (Flash zum Gewitter)", retro["cobs_aus"], 150, y, 0x303030,
                          action="Flash", flash=True, osc="/aktion/4", key="G"),
                 W.button("Himmel dunkel (Flash zum Gewitter)", retro["dunkel"], 290, y, 0x101830,
                          action="Flash", osc="/aktion/4", key="G")]
        frames.append(W.frame("Bühne (Retro Wash)", 10, 160, 20 + 140 * per_row, y + 100, btns))
        return frames, max(160 + y + 100, right_y)
    return frames, max(160, right_y)


# ---------------------------------------------------------------- Übernahme aus alter Datei

def widget_paths(vc):
    out = {}

    def walk(e, path):
        for c in e:
            cap = c.get("Caption")
            if cap is None:
                continue
            p = path + ((c.tag, cap),)
            out[p] = c
            walk(c, p)
    walk(vc, ())
    return out


def carry_over_inputs(old_vc, new_vc):
    if old_vc is None:
        return 0
    new = widget_paths(new_vc)
    n = 0
    for path, w in widget_paths(old_vc).items():
        extra = [c for c in w if c.tag in (q("Input"), q("Key"))]
        target = new.get(path)
        if extra and target is not None and target.find(q("Input")) is None and target.find(q("Key")) is None:
            target.extend(copy.deepcopy(e) for e in extra)
            n += 1
    return n


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan", nargs="?", default=os.path.join(ROOT, "show", "patch.yaml"))
    ap.add_argument("-o", "--output", default=os.path.join(ROOT, "show", "show.qxw"))
    args = ap.parse_args()

    plan = Plan(args.plan)
    old_iomap = old_vc = None
    if os.path.exists(args.output):
        old = ET.parse(args.output).getroot()
        old_iomap = old.find(f"{q('Engine')}/{q('InputOutputMap')}")
        old_vc = old.find(q("VirtualConsole"))

    F = Functions(0, "")
    zone_funcs = {}
    for zkey in plan.zones:
        F.prefix = "Show"
        zone_funcs[zkey] = build_zone_functions(F, plan, zkey)
    display_ids = build_display(F, plan)
    wled_ids = build_wled(F, plan)
    retro = build_retro(F, plan, display_ids)
    cob_funcs = {zkey: build_cob_layer(F, plan, zkey, retro) for zkey in plan.zones}
    helpers = cob_helpers(plan, cob_funcs)
    F.prefix = "Show"
    scene_ids = build_scenes(F, plan, zone_funcs, cob_funcs, helpers, wled_ids)
    action_ids = build_global_actions(F, plan, display_ids)

    W = Widgets(2, plan.universes[plan.data["osc"]["universe"]], plan.data["osc"]["prefix"])
    # Zwei VC-Seiten. Die Web-Oberfläche von QLC+ 5.3 vermisst Slider auf einer beim Laden
    # verborgenen Seite nicht neu (40 px Schiebeweg) – das behebt ansible/deploy.yml auf dem Pi.
    rooms, rooms_h = build_rooms_page(W, plan, zone_funcs, cob_funcs, helpers, scene_ids, action_ids)
    acts, acts_h = build_actions_page(W, plan, retro, action_ids, display_ids, wled_ids)
    pages = [page_frame("Räume", 0, rooms, max(PAGE_H, rooms_h + 10)),
             page_frame("Aktionen", 1, acts, max(PAGE_H, acts_h + 10))]

    root = el("Workspace", {"CurrentWindow": "VC"}, children=[
        el("Creator", children=[el("Name", text="Q Light Controller Plus"), el("Version", text="5.3.0"),
                                el("Author", text="tools/show.py")]),
        el("Engine", children=[build_iomap(plan, old_iomap), *build_fixtures(plan, helpers), *F.items]),
        el("VirtualConsole", children=pages)])
    kept = carry_over_inputs(old_vc, root.find(q("VirtualConsole")))

    tree = ET.ElementTree(root)
    ET.indent(tree, space=" ")
    with open(args.output, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE Workspace>\n'
                 + ET.tostring(root, encoding="unicode") + "\n")

    per_uni = {}
    for f in plan.fixtures:
        end = f.address + f.ftype["channels"]
        per_uni[f.universe] = max(per_uni.get(f.universe, 0), end)
    print(f"{len(plan.fixtures)} Geräte in {len(plan.zones)} Zonen, {len(F.items)} Funktionen")
    for u, end in sorted(per_uni.items()):
        print(f"  Universum {u + 1}: belegt bis Kanal {end}")
    if old_iomap is not None:
        print("Ein-/Ausgabe-Konfiguration aus der alten Datei übernommen" + (f", {kept} Eingangsbindungen" if kept else ""))
    print(f"Geschrieben: {args.output}")


if __name__ == "__main__":
    main()
