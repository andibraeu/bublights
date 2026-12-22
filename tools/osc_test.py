#!/usr/bin/env python3
"""OSC zum Taster debuggen, ohne Abhängigkeiten.

  osc_test.py listen [PORT]                  zeigt jedes ankommende OSC-Paket (Standard 7701)
  osc_test.py send HOST PATH [WERT] [--hold MS] [--port P]
                                             schickt WERT (Standard 1.0), nach --hold MS dann 0.0

Beim Empfang steht dabei, welcher Button in show/show.qxw auf den Pfad hört (QLC+ bildet
OSC-Pfade per CRC-16 auf Kanäle ab). Zum Lauschen den Taster vorübergehend auf die IP des
Rechners zeigen lassen, auf dem listen läuft – auf dem Pi belegt QLC+ den Port selbst.
"""
import socket
import struct
import functools
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

print = functools.partial(print, flush=True)  # noqa: A001 – sofort zeigen, auch in Pipes

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retro_wash import osc_hash  # noqa: E402

SHOW = Path(__file__).resolve().parent.parent / "show" / "show.qxw"


def pad(b):
    return b + b"\0" * (4 - len(b) % 4)


def encode(path, value):
    if isinstance(value, int):
        return pad(path.encode()) + pad(b",i") + struct.pack(">i", value)
    return pad(path.encode()) + pad(b",f") + struct.pack(">f", value)


def read_str(data, i):
    end = data.index(b"\0", i)
    return data[i:end].decode(errors="replace"), (end // 4 + 1) * 4


def decode(data):
    if data.startswith(b"#bundle"):
        out, i = [], 16
        while i < len(data):
            n = struct.unpack(">i", data[i:i + 4])[0]
            out += decode(data[i + 4:i + 4 + n])
            i += 4 + n
        return out
    path, i = read_str(data, 0)
    tags, i = read_str(data, i) if i < len(data) else (",", i)
    args = []
    for t in tags[1:]:
        if t in "if":
            args.append(struct.unpack(">" + t, data[i:i + 4])[0])
            i += 4
        elif t == "s":
            s, i = read_str(data, i)
            args.append(s)
        elif t in "TF":
            args.append(t == "T")
        else:
            args.append(f"?{t}")
    return [(path, tags, args)]


def buttons():
    """Kanal -> Beschriftungen der Buttons mit OSC-Eingang in der Show."""
    if not SHOW.exists():
        return {}
    ns = "{http://www.qlcplus.org/Workspace}"
    found = {}
    for b in ET.parse(SHOW).iter(ns + "Button"):
        for inp in b.findall(ns + "Input"):
            found.setdefault(int(inp.get("Channel")), []).append(b.get("Caption"))
    return found


def listen(port):
    known = buttons()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", port))
    print(f"lausche auf UDP {port} … (Strg+C beendet)")
    last = None
    while True:
        data, (ip, _) = s.recvfrom(65535)
        now = time.monotonic()
        gap = f"+{now - last:.2f}s" if last else ""
        last = now
        try:
            msgs = decode(data)
        except Exception as e:  # kaputtes Paket trotzdem zeigen
            print(f"{time.strftime('%H:%M:%S')} {ip} unlesbar ({e}): {data!r}")
            continue
        for path, tags, args in msgs:
            hit = known.get(osc_hash(path))
            where = f"-> {', '.join(hit)}" if hit else "-> kein Button in show.qxw"
            print(f"{time.strftime('%H:%M:%S')} {gap:>8} {ip} {path} {tags} {args} {where}")


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    if argv[0] == "listen":
        listen(int(argv[1]) if len(argv) > 1 else 7701)
        return
    if argv[0] == "send":
        args, hold, port = [], None, 7701
        it = iter(argv[1:])
        for a in it:
            if a == "--hold":
                hold = int(next(it))
            elif a == "--port":
                port = int(next(it))
            else:
                args.append(a)
        host, path = args[0], args[1]
        value = float(args[2]) if len(args) > 2 else 1.0
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(encode(path, value), (host, port))
        print(f"{path} {value} -> {host}:{port}")
        if hold is not None:
            time.sleep(hold / 1000)
            s.sendto(encode(path, 0.0), (host, port))
            print(f"{path} 0.0 -> {host}:{port}")
        return
    sys.exit(f"unbekannt: {argv[0]} (listen oder send)")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        pass
