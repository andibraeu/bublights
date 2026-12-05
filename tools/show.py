#!/usr/bin/env python3
"""Erzeugt den Show-Workspace (QLC+ 5) aus dem Patch-Plan show/patch.yaml.

Inhalt des erzeugten Workspaces:

  * alle Geräte aus dem Patch-Plan, je Zone eine Fixture-Gruppe
  * je Zone Stimmungen (aus / statische Farbe / wandernde Palette), einen Tempo-Regler
    für die Paletten und einen Helligkeitsregler, der direkt auf die Dimmer-Kanäle wirkt
    (unabhängig davon, wer die Stimmung gestartet hat)
  * Gesamt-Szenen: Scripts, die in jeder Zone die passende Stimmung starten und die
    übrigen Stimmungen der Zone stoppen
  * übergreifende Taster-Aktionen (Herzschlag, Welle durch den Raum) per OSC
  * Seite „Bühnen-Effekte“ mit der Retro-Wash-Steuerung aus tools/retro_wash.py

Die Datei wird jedes Mal komplett neu erzeugt. Erhalten bleiben aus einer vorhandenen
Ziel-Datei nur die Ein-/Ausgabe-Konfiguration (Universen, Plugins) und von Hand gebundene
Eingänge/Tasten an Widgets (anhand des Pfads aus Beschriftungen).

Beispiel:
  tools/show.py                       # show/patch.yaml -> show/show.qxw
  tools/show.py plan.yaml -o test.qxw
"""

import argparse
import copy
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
}

# Layout der Seite „Licht“ (Pixel)
PAGE_W, PAGE_H = 1920, 1080
BTN_W, BTN_H = 120, 75
ZONE_COLS = 3
MOOD_COLOURS = {"aus": 0x303030}
SCENE_COLOUR, ACTION_COLOUR = 0x1B5E20, 0x8B1A1A


def clamp(v):
    return max(0, min(255, round(v)))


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
        """Kanalwerte für eine Farbe {r,g,b,w,a}. cob: COB-Helligkeit beim Retro Wash (Standard: Weißanteil)."""
        r, g, b, w, a = (c.get(k, 0) for k in "rgbwa")
        p = self.profile
        if "rgbwa" in p:
            return dict(zip(p["rgbwa"], map(clamp, (r, g, b, w, a))))
        r2, g2 = r + a, g + a * 0.45            # Amber aus Rot und Grün mischen
        if "rgbw" in p:
            return dict(zip(p["rgbw"], map(clamp, (r2, g2, b, w))))
        if "rgb" in p:                          # Weiß (warm) ebenfalls aus RGB
            return dict(zip(p["rgb"], map(clamp, (r2 + w, g2 + w * 0.85, b + w * 0.6))))
        # Retro Wash: Weiß auf die COBs (warmweiß), Farbe in die Ringe
        vals = {ch: clamp(w if cob is None else cob) for ch in rw.COB}
        rgb = tuple(map(clamp, (r2, g2, b)))
        vals.update(zip(rw.RGB, rgb))
        for px in rw.PIXEL:
            vals.update(zip(px, rgb))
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
            for a in z.get("global_actions") or []:
                if a not in self.data["global_actions"]:
                    errors.append(f"Zone {zkey}: unbekannte Aktion {a}")
        for skey, s in self.data["scenes"].items():
            for zkey, m in s["zones"].items():
                if zkey not in self.zones:
                    errors.append(f"Szene {skey}: unbekannte Zone {zkey}")
                elif m not in self.zones[zkey]["moods"]:
                    errors.append(f"Szene {skey}: Zone {zkey} hat keine Stimmung {m}")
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

    # Universen für die Shelly-Bridge: E1.31-Unicast an localhost (gefunden wird der Ausgang über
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
                el("PluginParameters", {"multicast": 0, "ucastIP": "127.0.0.1", "ucastPort": 5568,
                                        "universe": spec.get("e131_universe", spec["number"])})]))
    return iomap


def build_fixtures(plan):
    out = []
    for f in plan.fixtures:
        t = f.ftype
        out.append(el("Fixture", children=[
            el("Manufacturer", text=t["manufacturer"]), el("Model", text=t["model"]), el("Mode", text=t["mode"]),
            el("ID", text=f.id), el("Name", text=f.key), el("Universe", text=f.universe),
            el("Address", text=f.address), el("Channels", text=t["channels"])]))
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
                vals = {f.id: f.colour(pal[(k + i) % len(pal)]) for i, f in enumerate(order)}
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


def build_scenes(F, plan, zone_funcs):
    out = {}
    for skey, s in plan.data["scenes"].items():
        lines = []
        for zkey, m in s["zones"].items():
            funcs = zone_funcs[zkey]
            lines += [f"stopfunction:{fid}" for mk, (fid, *_) in funcs.items() if mk != m]
            lines.append(f"startfunction:{funcs[m][0]}")
        out[skey] = script(F, f"Szene: {s['label']}", "Gesamt", lines)
    return out


def build_global_actions(F, plan):
    """Übergreifende Aktionen; nur Zonen, die teilnehmen, und keine langsamen Geräte (Shelly)."""
    def members(action):
        return [f for f in plan.fixtures if not f.slow
                and action in (plan.zones[f.zone].get("global_actions") or [])]

    def flash(fxs, colour, level):
        return {f.id: {**f.colour(colour, cob=level if colour.get("r") else None), **f.dimmer(level)} for f in fxs}

    A, ids = "Taster", {}
    acts = plan.data["global_actions"]

    fxs = members("herzschlag")
    if "herzschlag" in acts and fxs:
        stark = F.scene("Herz überall stark", flash(fxs, {"r": 255}, 255), A)
        schwach = F.scene("Herz überall schwach", flash(fxs, {"r": 140}, 140), A)
        pause = F.scene("Herz überall Pause", {}, A)
        steps = []
        bpms = [78, 78, 76, 74, 72, 70, 68, 66, 63, 60, 58]
        for i, bpm in enumerate(bpms):
            cycle, gap, last = round(60000 / bpm), 300 + (78 - bpm), i == len(bpms) - 1
            steps += [(stark, 40, 60, 220), (pause, 0, gap - 100, 0), (schwach, 40, 40, 1000 if last else 300)]
            if not last:
                steps.append((pause, 0, cycle - gap - 80, 0))
        ids["herzschlag"] = F.chaser("Aktion: Herzschlag überall", steps, A)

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
        hold = rw.step_ms(order, 220, 7000)
        ids["welle"] = F.chaser("Aktion: Welle durch den Raum", [(wave[i], 80, hold, 700) for i in order], A)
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


def zone_frame(W, plan, zkey, funcs, x, y, w, h):
    z = plan.zones[zkey]
    moods = z["moods"]
    rows = (len(moods) + 1) // 2
    btns = []
    for i, m in enumerate(moods):
        b = W.button(plan.moods[m].get("label", m), funcs[m][0], 10 + (BTN_W + 8) * (i % 2),
                     40 + (BTN_H + 8) * (i // 2), MOOD_COLOURS.get(m, 0x37474F))
        btns.append(resize(b, BTN_W, BTN_H))
    solo_w, solo_h = 20 + 2 * BTN_W + 8, 50 + rows * (BTN_H + 8)
    inner_h = h - 50
    children = [W.frame("Stimmung", 10, 40, solo_w, solo_h, btns, solo=True)]
    pal = [(fid, fac) for fid, is_pal, fac in funcs.values() if is_pal]
    if pal:
        t = plan.data["tempo"]
        dial = W.speeddial("Tempo", [fid for fid, _ in pal], solo_w + 20, 40, t["default"],
                           [fac for _, fac in pal], 60000, list(t["presets"].items()))
        children.append(resize(dial, 190, inner_h))
    children.append(level_slider(W, "Helligkeit", plan.zone_fixtures(zkey), w - 90, 40, inner_h))
    return W.frame(z["name"], x, y, w, h, children)


def build_light_page(W, plan, zone_funcs, scene_ids, action_ids, y0=0):
    """Widgets der Unterseite „Licht“ und deren Höhe."""
    osc = plan.data["global_actions"]
    top = [resize(W.button(plan.data["scenes"][k]["label"], fid, 10 + 128 * i, 40, SCENE_COLOUR), BTN_W, BTN_H)
           for i, (k, fid) in enumerate(scene_ids.items())]
    x = 10 + 128 * len(scene_ids) + 30
    top.append(resize(W.button("Alles stoppen", INVALID_ID, x, 40, 0x8B0000, action="StopAll"), BTN_W, BTN_H))
    x += 128 + 30
    for i, (k, fid) in enumerate(action_ids.items()):
        top.append(resize(W.button(osc[k]["label"], fid, x + 128 * i, 40, ACTION_COLOUR,
                                   osc=f"/aktion/{osc[k]['osc']}"), BTN_W, BTN_H))
    children = [W.frame("Gesamt", 10, y0 + 10, PAGE_W - 40, 130, top)]
    zw = (PAGE_W - 40 - 10 * (ZONE_COLS - 1)) // ZONE_COLS
    max_moods = max(len(z["moods"]) for z in plan.zones.values())
    zh = 100 + ((max_moods + 1) // 2) * (BTN_H + 8)
    for i, zkey in enumerate(plan.zones):
        col, row = i % ZONE_COLS, i // ZONE_COLS
        children.append(zone_frame(W, plan, zkey, zone_funcs[zkey], 10 + col * (zw + 10), y0 + 150 + row * (zh + 10),
                                   zw, zh))
    rows = (len(plan.zones) + ZONE_COLS - 1) // ZONE_COLS
    return children, y0 + 150 + rows * (zh + 10)


def build_retro_page(W, F, plan, y0=0):
    """Widgets der Unterseite „Bühnen-Effekte“ und deren Höhe."""
    fxs = sorted((f for f in plan.fixtures if f.type == "retro-wash"), key=lambda f: (f.universe, f.address))
    if not fxs:
        return [], 0
    F.prefix = "Retro Wash"
    ids = rw.build_functions(F, [f.id for f in fxs])
    inner, w, h = rw.build_console(W, ids)
    # „Basis“ und „Stop All“ entfallen: den Dimmer stellt der Helligkeitsregler der Zone,
    # Stop All gibt es auf der Seite „Licht“.
    for b in inner[:2]:
        inner.remove(b)
    for b in inner[:3]:
        ws = b.find(q("WindowState"))
        ws.set("X", str(int(ws.get("X")) - 300))
    return [W.frame("Retro Wash", 0, y0, w, h, inner)], y0 + h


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
    F.prefix = "Show"
    scene_ids = build_scenes(F, plan, zone_funcs)
    action_ids = build_global_actions(F, plan)

    W = Widgets(2, plan.universes[plan.data["osc"]["universe"]], plan.data["osc"]["prefix"])
    # Zwei VC-Seiten. Die Web-Oberfläche von QLC+ 5.3 vermisst Slider auf einer beim Laden
    # verborgenen Seite nicht neu (40 px Schiebeweg) – das behebt ansible/deploy.yml auf dem Pi.
    light, light_h = build_light_page(W, plan, zone_funcs, scene_ids, action_ids)
    retro, retro_h = build_retro_page(W, F, plan)
    pages = [page_frame("Licht", 0, light, max(PAGE_H, light_h + 10))]
    if retro:
        pages.append(page_frame("Bühnen-Effekte", 1, retro, max(PAGE_H, retro_h + 10)))

    root = el("Workspace", {"CurrentWindow": "VC"}, children=[
        el("Creator", children=[el("Name", text="Q Light Controller Plus"), el("Version", text="5.3.0"),
                                el("Author", text="tools/show.py")]),
        el("Engine", children=[build_iomap(plan, old_iomap), *build_fixtures(plan), *F.items]),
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
