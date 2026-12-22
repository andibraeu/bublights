#!/usr/bin/env python3
"""Gleicht den Rayon-Hallenplan (DXF + Leuchten-Tabelle) mit show/patch.yaml ab.

Rayon exportiert (Export -> DXF) pro Leuchte nur Symbol, Position und Größe – die Namen
und eigenen Felder (DMX-Adresse, Universum, Hersteller) nicht. Sichtbare Tags/Texte auf
dem Leuchten-Layer kommen aber mit. Die Zuordnung läuft deshalb in drei Schritten:

  1. Tag -> Symbol: Jeder Text auf dem Layer gehört zum nächstgelegenen Symbol (max. 1,5 m,
     und deutlich näher als das zweitnächste – sonst wird er als unklar gemeldet).
  2. Symbol -> Gerät: über den Rayon-Namen (Feld `rayon:` in patch.yaml), über eine
     Geräte-ID im Text (z. B. „wz-c3“) oder sonst über die Lage (nächstes Gerät, max.
     --max-move Meter).
  3. Tabelle (CSV-Export der Rayon-Tabelle, Spalten Name, DMX Address, Universum, brand):
     Universum und Hersteller werden gegen patch.yaml geprüft, und es gibt die Liste der
     DMX-Adressen zum Eintragen in Rayon.

Symbole, die keine Leuchten sind (DMX-Zentrale, Switches), stehen in plan.rayon.infra und
werden nur aufgelistet.

Ohne --write wird nur berichtet. Mit --write werden in patch.yaml die pos-Werte ersetzt und
fehlende `rayon:`-Namen ergänzt (nur in der jeweiligen Zeile, Kommentare bleiben stehen).

Umrechnung und Layer stehen in patch.yaml unter plan.rayon:
  pixel_x = scale * x + offset[0],  pixel_y = -scale * y + offset[1]   (x, y in Metern)

Beispiel:
  tools/rayon_sync.py              # Bericht mit plan.rayon.dxf und plan.rayon.csv
  tools/rayon_sync.py --write      # übernehmen
  tools/rayon_sync.py --export-csv docs/Lights-adressen.csv   # Tabelle mit Adressen für Rayon
  tools/rayon_sync.py anderer.dxf --csv andere.csv            # andere Exporte
"""

import argparse
import csv
import math
import os
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG_MAX_M = 1.5          # Tag höchstens so weit vom Symbol entfernt
TAG_RATIO = 1.5          # zweitnächstes Symbol mindestens um diesen Faktor weiter weg


def read_dxf(path, layer):
    """Symbole (INSERT) und Texte (TEXT/MTEXT) des Layers aus dem ENTITIES-Abschnitt."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = [ln.strip() for ln in fh.read().splitlines()]
    pairs = list(zip(lines[0::2], lines[1::2]))
    symbols, texts = [], []
    in_entities, ent = False, None

    def flush():
        if not ent or ent.get("8") != layer:
            return
        x, y = float(ent.get("10", 0)), float(ent.get("20", 0))
        if ent["0"] == "INSERT":
            symbols.append({"block": ent.get("2", ""), "x": x, "y": y,
                            "scale": float(ent.get("41", 1)), "name": None})
        elif ent["0"] in ("TEXT", "MTEXT"):
            # MTEXT-Formatierung grob entfernen (\P = Zeilenumbruch, {\f...;} usw.)
            txt = ent.get("1", "").replace("\\P", " ")
            txt = re.sub(r"\\[A-Za-z][^;\\]*;|[{}]", "", txt)
            texts.append({"text": " ".join(txt.split()), "x": x, "y": y})

    for code, value in pairs:
        if code == "0" and value == "SECTION":
            continue
        if code == "2" and ent is None and value in ("ENTITIES", "HEADER", "BLOCKS", "OBJECTS", "TABLES"):
            in_entities = value == "ENTITIES"
            continue
        if not in_entities:
            continue
        if code == "0":
            flush()
            ent = None if value == "ENDSEC" else {"0": value}
            if value == "ENDSEC":
                in_entities = False
        elif ent is not None and code not in ent:   # erstes Vorkommen gilt (z. B. Einfügepunkt)
            ent[code] = value
    flush()
    return symbols, texts


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return {r["Name"].strip(): {k: (v or "").strip() for k, v in r.items()} for r in rows if r.get("Name")}


def norm(s):
    s = s.lower().strip()
    for a, b in (("ü", "ue"), ("ö", "oe"), ("ä", "ae"), ("ß", "ss")):
        s = s.replace(a, b)
    return s


def natural(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("dxf", nargs="?", help="DXF-Export (Standard: plan.rayon.dxf im Patch-Plan)")
    ap.add_argument("plan", nargs="?", default=os.path.join(ROOT, "show", "patch.yaml"))
    ap.add_argument("--csv", help="CSV-Export der Rayon-Leuchtentabelle (Standard: plan.rayon.csv)")
    ap.add_argument("--write", action="store_true", help="pos und rayon-Namen in patch.yaml übernehmen")
    ap.add_argument("--export-csv", metavar="DATEI",
                    help="Rayon-Tabelle mit ausgefüllter DMX-Adresse schreiben (gleiche Spalten und Reihenfolge)")
    ap.add_argument("--max-move", type=float, default=1.5,
                    help="Zuordnung über die Lage nur bis zu diesem Abstand (Meter)")
    args = ap.parse_args()

    with open(args.plan, encoding="utf-8") as fh:
        text = fh.read()
    data = yaml.safe_load(text)
    cfg = data["plan"]["rayon"]
    # Standard-Dateien aus dem Patch-Plan (Pfade relativ zum Repo)
    args.dxf = args.dxf or (cfg.get("dxf") and os.path.join(ROOT, cfg["dxf"]))
    if not args.dxf:
        sys.exit("Kein DXF angegeben und kein plan.rayon.dxf im Patch-Plan.")
    if not args.csv and cfg.get("csv") and os.path.exists(os.path.join(ROOT, cfg["csv"])):
        args.csv = os.path.join(ROOT, cfg["csv"])
    s, (ox, oy) = cfg["scale"], cfg["offset"]
    max_px = args.max_move * s

    symbols, texts = read_dxf(args.dxf, cfg["layer"])
    if not symbols:
        sys.exit(f"Keine Symbole auf Layer „{cfg['layer']}“ gefunden.")
    for sym in symbols:
        sym["px"] = (round(s * sym["x"] + ox), round(-s * sym["y"] + oy))

    fixtures = {f["id"]: dict(f, zone=zk) for zk, z in data["zones"].items() for f in z["fixtures"]}
    for key in ("display", "wled"):               # Geräte ohne Zone, eigene Abschnitte
        if data.get(key):
            fixtures[data[key]["id"]] = dict(data[key], zone=None)
    types = data["fixture_types"]
    problems = []

    # 1. Tags -> Symbole. Erst die Tags aus csv_ignore (DMX-Technik ohne Gerät) an Technik-Symbole,
    #    dann alle anderen an das nächste noch freie Symbol – so landet ein Leuchten-Tag nicht auf
    #    der DMX-Zentrale daneben. Ein Technik-Symbol mit Geräte-Tag (Relais-Box) zählt als Gerät.
    infra_names = cfg.get("infra", {})
    ignore = set(cfg.get("csv_ignore", []))
    for t in sorted(texts, key=lambda t: t["text"] not in ignore):
        want_infra = t["text"] in ignore
        cand = sorted((math.hypot(q["x"] - t["x"], q["y"] - t["y"]), i) for i, q in enumerate(symbols)
                      if (q["block"] in infra_names if want_infra else q["name"] not in ignore))
        if not cand:
            continue
        (d1, i1), d2 = cand[0], (cand[1][0] if len(cand) > 1 else 99)
        if d1 > TAG_MAX_M or d2 < d1 * TAG_RATIO:
            problems.append(f"Tag „{t['text']}“ ist keinem Symbol eindeutig zuzuordnen "
                            f"(Abstand {d1:.1f} m / {d2:.1f} m) – in Rayon näher an die Leuchte setzen")
            continue
        sym = symbols[i1]
        if sym["name"]:
            problems.append(f"Symbol bei {list(sym['px'])} hat zwei Tags: „{sym['name']}“ und „{t['text']}“")
            continue
        sym["name"] = t["text"]

    def is_device(q):
        return q["block"] not in infra_names or (q["name"] and q["name"] not in ignore)

    infra = [q for q in symbols if not is_device(q)]
    lights = [q for q in symbols if is_device(q)]

    # 2. Symbole -> Geräte
    pairs, taken = {}, set()

    def take(fid, i, how):
        pairs[fid] = (i, how)
        taken.add(i)

    def dist(fid, i):
        (fx, fy), (sx, sy) = fixtures[fid]["pos"], lights[i]["px"]
        return math.hypot(fx - sx, fy - sy)

    by_name = {}
    for i, q in enumerate(lights):
        if q["name"]:
            by_name.setdefault(q["name"], []).append(i)
    double = {name for name, idx in by_name.items() if len(idx) > 1}
    for name in sorted(double, key=natural):
        problems.append(f"„{name}“ gibt es im Plan {len(by_name[name])}-mal: "
                        + ", ".join(str(list(lights[i]["px"])) for i in by_name[name]) + " – in Rayon umbenennen")
    for fid, f in fixtures.items():
        # bei doppelten Namen das Symbol, das am nächsten an der bisherigen Position liegt
        idx = [i for i in by_name.get(f.get("rayon"), []) if i not in taken]
        if idx:
            take(fid, min(idx, key=lambda i: dist(fid, i)) if f.get("pos") else idx[0], "Name")
    for i, q in enumerate(lights):
        fid = next((w for w in re.split(r"[\s,;]+", (q["name"] or "").lower()) if w in fixtures), None)
        if fid and fid not in pairs and i not in taken:
            take(fid, i, "ID im Tag")

    # Lage: global kürzeste Paare zuerst; Symbole mit fremdem Rayon-Namen nicht umdeuten
    cand = sorted((dist(fid, i), fid, i) for fid, f in fixtures.items() if fid not in pairs and f.get("pos")
                  for i in range(len(lights)) if i not in taken)
    for d, fid, i in cand:
        if fid in pairs or i in taken or d > max_px:
            continue
        own = fixtures[fid].get("rayon")
        if own and lights[i]["name"] and lights[i]["name"] != own:
            continue
        take(fid, i, "Lage")

    # Bericht: Zuordnung
    print(f"{len(lights)} Leuchten und {len(infra)} DMX-Technik auf „{cfg['layer']}“, "
          f"{len(fixtures)} Geräte in patch.yaml, {len(texts)} Tags\n")
    pos_updates, name_updates = {}, {}
    print("Zugeordnet:")
    for fid, f in fixtures.items():
        if fid not in pairs:
            continue
        i, how = pairs[fid]
        old = list(f.get("pos") or [])            # noch ohne Position: nur über Tag zugeordnet
        q, d = lights[i], dist(fid, i) if old else 0
        moved = f"  verschoben um {d / s:.1f} m" if d >= 3 else ""
        name = q["name"] or f.get("rayon") or "–"
        print(f"  {fid:10} {name:14} {str(old or '–'):12} -> {str(list(q['px'])):12} ({how}){moved}")
        if list(q["px"]) != old:
            pos_updates[fid] = q["px"]
        if q["name"] and f.get("rayon") != q["name"]:
            if f.get("rayon"):
                problems.append(f"{fid}: in patch.yaml „{f['rayon']}“, im Plan getaggt als „{q['name']}“")
            elif q["name"] not in double:
                name_updates[fid] = q["name"]

    missing = [fid for fid in fixtures if fid not in pairs]
    extra = [q for i, q in enumerate(lights) if i not in taken]
    if missing:
        print("\nNur in patch.yaml (kein Symbol gefunden):")
        for fid in missing:
            f = fixtures[fid]
            print(f"  {fid:10} {f.get('rayon', '–'):14} {f['type']:11} {list(f.get('pos') or []) or 'noch ohne Position'}")
    if extra:
        print("\nNur im Rayon-Plan (kein Gerät in patch.yaml):")
        for q in extra:
            print(f"  {q['name'] or 'ohne Tag':14} {list(q['px'])}  ({q['x']:.2f} m, {q['y']:.2f} m)")
    if infra:
        print("\nDMX-Technik (kein Gerät):")
        for q in infra:
            print(f"  {q['name'] or infra_names[q['block']]:14} {list(q['px'])}  ({q['x']:.2f} m, {q['y']:.2f} m)")

    # 3. Tabelle
    if args.csv:
        table = read_csv(args.csv)
        names = {f.get("rayon") or name_updates.get(fid): fid for fid, f in fixtures.items()}
        names.pop(None, None)
        tagged = {q["name"] for q in symbols if q["name"]}
        untagged = []
        for name, row in table.items():
            if name in ignore:
                continue
            if name not in names:
                if name in tagged:
                    problems.append(f"Tabelle: „{name}“ ({row.get('brand')}, {row.get('Universum')}) "
                                    "ist getaggt, hat aber kein Gerät in patch.yaml")
                else:
                    untagged.append(name)
                continue
            f = fixtures[names[name]]
            uni = row.get("Universum", "")
            if uni and uni != "-" and norm(uni) != norm(f["universe"]):
                problems.append(f"{f['id']} / {name}: Universum in Rayon „{uni}“, in patch.yaml „{f['universe']}“")
            brand, manu = row.get("brand", ""), types[f["type"]]["manufacturer"]
            if brand and brand not in ("Custom", "Generic") and norm(brand) != norm(manu):
                problems.append(f"{f['id']} / {name}: Hersteller in Rayon „{brand}“, Gerätetyp ist {manu}")
        for name, fid in names.items():
            if name not in table:
                problems.append(f"{fid}: „{name}“ steht nicht in der Rayon-Tabelle")

        if untagged:
            print(f"\nIn der Tabelle, aber noch ohne Tag im Plan ({len(untagged)}):")
            print("  " + ", ".join(sorted(untagged, key=natural)))

        # in der Reihenfolge der Rayon-Tabelle (so lässt sich die Spalte von oben nach unten abtippen)
        print("\nDMX-Adressen zum Eintragen in Rayon (Reihenfolge der Tabelle):")
        unis = data["universes"]
        order = [n for n in table if n in names] + sorted((n for n in names if n not in table), key=natural)
        todo = 0
        for name in order:
            f = fixtures[names[name]]
            soll = str(f["address"])
            ist = table.get(name, {}).get("DMX Address", "")
            mark = "" if ist == soll else ("  <- eintragen" if not ist else f"  <- in Rayon steht {ist}")
            todo += bool(mark)
            print(f"  {name:32} {f['universe']:7} {soll:>4}  ({f['id']}, U{unis[f['universe']]['number']}){mark}")
        print(f"  {todo} von {len(order)} noch einzutragen" if todo else "  alle eingetragen")

        if args.export_csv:
            rows = list(table.values())
            for row in rows:
                if row["Name"] in names:
                    row["DMX Address"] = str(fixtures[names[row["Name"]]]["address"])
            with open(args.export_csv, "w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
            print(f"  Tabelle mit Adressen: {args.export_csv}")

    if problems:
        print("\nZu klären:")
        for p in problems:
            print(f"  - {p}")

    if not args.write:
        print(f"\n{len(pos_updates)} Positionen und {len(name_updates)} Rayon-Namen würden geändert. "
              "Mit --write übernehmen.")
        return
    n = 0
    for fid in set(pos_updates) | set(name_updates):
        m = re.search(r"\{id:\s*" + re.escape(fid) + r"\s*,[^\n]*\}", text)
        block = re.search(r"^  id: " + re.escape(fid) + r"[ \t]*\n(?:  .*\n)*", text, re.M)
        if not m and block:                       # eigener Abschnitt (display, wled): ein Feld je Zeile
            new = block.group(0)
            values = {}
            if fid in pos_updates:
                values["pos"] = "[{}, {}]".format(*pos_updates[fid])
            if fid in name_updates:
                values["rayon"] = f'"{name_updates[fid]}"'
            for key, val in values.items():
                new, found = re.subn(rf"^  {key}: (\[[^\]]*\]|\"[^\"]*\")", lambda _: f"  {key}: {val}", new, count=1, flags=re.M)
                if not found:
                    new = new.rstrip("\n") + f"\n  {key}: {val}\n"
            text = text[:block.start()] + new + text[block.end():]
            n += 1
            continue
        if not m:
            print(f"WARNUNG: Zeile für {fid} nicht gefunden, bitte von Hand anpassen")
            continue
        line = m.group(0)
        if fid in pos_updates:
            px, py = pos_updates[fid]
            line = re.sub(r"pos:\s*\[[^\]]*\]", f"pos: [{px}, {py}]", line, count=1)
        if fid in name_updates:
            line = line[:-1].rstrip() + f', rayon: "{name_updates[fid]}"' + "}"
        text = text[:m.start()] + line + text[m.end():]
        n += 1
    with open(args.plan, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"\n{n} Geräte in {os.path.relpath(args.plan, ROOT)} geändert.")


if __name__ == "__main__":
    main()
