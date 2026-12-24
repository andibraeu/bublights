# bublights

Lichtsteuerung mit QLC+ 5 über DMX für **UKING ZQ01334 385W Retro Wash**: Lauflicht, Farbwechsel,
interaktive Aktionen per Taster (Grobhandtaster aus `serendipity-switch`, ESP32 → OSC → QLC+).

| Pfad | Inhalt |
|---|---|
| `fixtures/UKING-ZQ01334-Retro-Wash.qxf` | Fixture-Definition (15- und 33-Kanal-Modus) |
| `fixtures/Euchips-PX24500.qxf` | Fixture für den DMX-Decoder PX24500 (RGB- und 3-Kanal-Dimmer-Modus, je 3 Kanäle) |
| `fixtures/Cameo-FLAT-PRO-7-G2.qxf` | Cameo FLAT PRO 7 G2 (13-, 10- und 5-Kanal-Modus) – die QLC+-Bibliothek kennt nur die G1 |
| `fixtures/Shelly-Bulb-virtual.qxf` | Virtuelle Fixture für Shelly-Bulbs (Dimmer + RGBW), gelesen von der Shelly-Bridge |
| `fixtures/WLED-virtual.qxf` | Virtuelle Fixture für das WLED-Gerät (Preset + Live-Effekte), gelesen von der WLED-Bridge |
| `fixtures/DMX-Relay-8CH.qxf` | DMX512-Relais-Box, 8 Kanäle an/aus (für die 7-Segment-Anzeige) |
| `tools/retro_wash.py` | Generator für Funktionen und Virtual Console in beliebigen Workspaces |
| `tools/show.py` | Erzeugt den Show-Workspace aus dem Patch-Plan |
| `tools/rayon_sync.py` | Gleicht den Rayon-Hallenplan (DXF + Tabelle) mit dem Patch-Plan ab |
| `show/patch.yaml` | Patch-Plan der Veranstaltung: Geräte, Adressen, Zonen, Farben, Stimmungen, Szenen |
| `show/show.qxw` | Erzeugter Show-Workspace (nicht von Hand bearbeiten, siehe unten) |
| `ansible/` | Playbook: Shelly- und WLED-Bridge (als systemd-Dienste) und Show-Datei auf den Pi bringen |
| `docs/hallenplan.png` | Hallenplan; die Koordinaten im Patch-Plan beziehen sich darauf (nur lokal, nicht im Repo) |
| `docs/HalleABuB_lights.dxf`, `docs/Lights.csv` | Rayon-Exporte: Leuchten-Layer und Leuchten-Tabelle (für `tools/rayon_sync.py`) |
| `uking-retro.qxw` | Workspace mit 2 Geräten (DMX 1 und 34, 33-Kanal-Modus) zum Ausprobieren |

## Show-Workspace (Veranstaltung)

```sh
tools/show.py        # show/patch.yaml -> show/show.qxw
```

Fixtures einmalig verlinken: `for f in fixtures/*.qxf; do ln -sf $PWD/$f ~/.qlcplus/fixtures/; done`.
Die Uking-PARs (ZQ01061, ZQ01026) nutzen „UKing ZQ-B117 Par Can 4in1 RGBW“ (8 Kanäle) aus der Bibliothek.
Die Cameos am Gerät auf **13CH** stellen – nur dieser Modus hat Dimmer und RGBWA.
Die DMX-USB-Adapter stehen mit Seriennummer im Patch-Plan (`dmx_usb`); der Generator trägt sie
in die Universen ein – unabhängig davon, an welchem USB-Port sie stecken.
Test-Strahler Eurolite LED PARty Spot: „Eurolite LED PARty RGBW“, 6 Kanäle, aus der Bibliothek.

Die Show ist nach Ebenen aufgebaut, nicht nach Geräten: **Farbe** (Stimmungen der Zonen),
**COBs** (Bewegung der Retro Washes, nur Bühne) und **Aktionen** (einmalig, Taster).

**Seite „Räume“**
- **Gesamt**: Szenen (Einlass, Programm, …) setzen jede Zone auf eine Stimmung und die Bühne auf
  eine COB-Option (Scripts: stoppen die anderen Optionen, starten die gewünschte). Dazu „Alles
  stoppen“ und die beiden Raum-Aktionen.
- **Je Zone**: Stimmungen im Solo-Frame (immer genau eine), *Tempo* für die wandernden Paletten,
  *Helligkeit* als Level-Slider direkt auf die Dimmer-Kanäle der Zone. Die Helligkeit wirkt damit
  immer, egal ob die Stimmung per Zonen-Button, Gesamt-Szene oder Taster läuft. Szenen und
  Paletten setzen nur Farbkanäle.
- **Bühne** zusätzlich: **COBs** (Aus, Glimmen, Voll, Lauflichter, Schlange, oben+unten) mit eigenem
  Tempo. Die Stimmungen färben bei den Retro Washes nur die Ringe – Paletten laufen dabei durch die
  6 Segmente –, die COBs gehören allein der COB-Auswahl. So lässt sich alles kombinieren
  (Regenbogen + Schlange, Talk + Voll, …).
  **Helligkeit COBs** (Submaster im COBs-Rahmen) dimmt nur die COBs, die Bühnen-Helligkeit
  weiterhin COBs und Ringe zusammen (Master-Dimmer). Ein Submaster wirkt in QLC+ nur auf
  Funktionen, die Buttons seines Rahmens gestartet haben – deshalb starten die Gesamt-Szenen die
  COBs nicht direkt, sondern „drücken“ den Button: Hilfs-Dimmer `buehne-cob-tasten` im internen
  Universum 4 (Loopback-Aus- und -Eingang) → Eingang des COB-Buttons.
- Paletten blenden beim Stoppen im Tempo der Zone aus (Wechsel Warm → Kühl = weiche Überblendung).

**Seite „Aktionen“**: Raum (Herzschlag überall, Welle durch den Raum, Lichtpunkt wandert, Niete, Nur Niete) und Bühne (die
Retro-Wash-Aktionen aus `tools/retro_wash.py` inkl. Gewitter mit Taste G). Hier hängen die
OSC-Eingänge des Tasters. Daneben die **Anzeige** (siehe unten) und die Presets des **WLED-Geräts**
(siehe [WLED](#wled)).

**7-Segment-Anzeige** (`display` im Patch-Plan): sieben 230-V-LED-Röhren an einer DMX-Relais-Box,
der achte Ausgang schaltet einen Rahmen. Sie gehört zu keiner Zone – Stimmungen und Raum-Aktionen
schalten sie nicht. Buttons: Ziffern 0–9, Aus und die Sequenzen im Solo-Frame, Rahmen extra. Beim **Countdown**
der Bühne (Aktion 9) zählt sie mit: ab `countdown_from` (6) je Sekunde eine Ziffer, die 12 COBs der
Retro Washes gehen dazu gleichmäßig aus; bei 0 Blitz, danach blinkt der Rahmen zweimal (~9 s).
Die Relais-Kanäle sind normale Intensity-Kanäle (HTP, gehen beim Stoppen aus – LTP-Kanäle behalten
in QLC+ ihren letzten Wert, ein Relais ginge dann nie mehr aus) und werden nie überblendet
(`ExcludeFade`), sonst schalten sie mitten in einer Blende. Damit sich eine stehende Ziffer nicht mit
dem Countdown mischt, stoppt der Countdown vorher alle Anzeige-Buttons. Grand Master unter 50 %
schaltet die Relais ab. Relais und LED-Netzteile sind träge (Röhren brauchen bis ~0,5 s zum An- und
Ausgehen): nicht schneller als etwa 1 Hz schalten.
Vor jeder **Raum-Aktion** (Taster 11–14) zählt die Anzeige von `countdown_actions` (6) herunter, je
Sekunde eine Ziffer, dann startet die Aktion. Die **Niete** ist nur dieser Countdown, danach blinkt
der Mittelstrich (~10 s), sonst passiert nichts. Die **Nur Niete** (Taster 15, sendet der Taster, wenn er nichts auslöst) lässt den Countdown weg:
der Mittelstrich blinkt nur dreimal (~5 s). `countdown_actions: 0` startet die Aktionen sofort.

**Sequenzen** (`display.sequences`): Abläufe nur auf der Anzeige, ohne Countdown, als Buttons im
Solo-Frame der Anzeige (stoppen also eine stehende Ziffer; die Countdowns stoppen auch sie).
`digits` sind Ziffern nacheinander (Leerzeichen = Pause), `segments` Segmentgruppen (`-` = Pause),
`ms` die Dauer je Schritt (Standard 1000). Zweimal dasselbe hintereinander bekommt eine kurze Lücke.

| OSC-Pfad | Sequenz | Dauer |
|---|---|---|
| `/retro/aktion/16` | „42“: 4, 2, Pause, 4, 2 | 5 s |
| `/retro/aktion/17` | „23“: 2, 3, Pause, 2, 3 | 5 s |
| `/retro/aktion/18` | π: 3, Pause, dann 14159265358979 (15 Stellen) | 16 s |
| `/retro/aktion/19` | Kreis im Uhrzeigersinn, oben beginnend, ein Segment je 0,7 s | ~5 s |
| `/retro/aktion/20` | Kreis gegen den Uhrzeigersinn | ~5 s |
| `/retro/aktion/21` | Kippen: oben links + unten rechts ↔ unten links + oben rechts, viermal | 8 s |

**Taster**: zusätzlich zu `/retro/aktion/1…9` gibt es die Raum-Aktionen, jeweils mit Countdown davor
(siehe Anzeige):

| OSC-Pfad | Aktion | Dauer mit Countdown |
|---|---|---|
| `/retro/aktion/11` | Herzschlag überall | ~17 s |
| `/retro/aktion/12` | Welle durch den Raum, von links nach rechts im Hallenplan | ~12 s |
| `/retro/aktion/13` | Lichtpunkt wandert: ein Punkt (Farbe `color`, Standard Eisblau) zieht mit Schweif von Gerät zu Gerät durchs Habitat, Hintergrund gedämpft wie beim Herzschlag | ~17 s |
| `/retro/aktion/14` | Niete: Countdown, dann nur der Mittelstrich | ~10 s |
| `/retro/aktion/15` | Nur Niete: ohne Countdown, der Mittelstrich blinkt dreimal – für „kein Treffer“ | ~5 s |

Den Weg des Lichtpunkts rechnet `tools/show.py` aus den Positionen im Hallenplan aus (möglichst
kurz, ohne Zickzack, von links nach rechts). Teilnehmende
Zonen stehen unter `global_actions` im Patch-Plan; Shellys sind bei schnellen Aktionen außen vor.
Die Aktionen hellen nur auf (HTP) und bringen ihre eigene Farbe mit.
Der **Herzschlag überall** dunkelt dafür den Hintergrund ab: eine Mask-Szene auf die Dimmer der
beteiligten Geräte (auf 60/255) läuft so lange wie die Schläge und dämpft alles, was vorher lief
(Helligkeitsregler, Stimmungen, COBs) – die Schläge selbst nicht. Ohne das wären die Schläge bei
voller Helligkeit und hellen Paletten unsichtbar. Ein- und Ausblenden der Mask geht nicht (sie
blendet in Richtung 0, also dunkler), deshalb springt der Hintergrund am Ende zurück.
Bei den Retro Washes pulsieren nur die COBs (gedämpft wird auch nur der COB-Hintergrund); Ringe
und Master-Dimmer bleiben unberührt, die Palette läuft ruhig weiter. Das gilt auch für den
Herzschlag der Bühne (Aktion 2).

**Ändern**: alles im Patch-Plan, dann `tools/show.py`. Die Datei wird komplett neu erzeugt;
übernommen werden nur die Ein-/Ausgabe-Konfiguration und von Hand gebundene Eingänge/Tasten
(anhand des Widget-Pfads). QLC+ dabei nicht mit derselben Datei offen haben.

Der Strip am Euchips hat keinen Dimmer-Kanal – der Helligkeitsregler der Bühne wirkt dort nicht.

### Abgleich mit dem Rayon-Hallenplan

Der Hallenplan wird in Rayon gepflegt (Layer `infra_licht`). Rayon ist die Quelle für die Positionen
der Leuchten, der Patch-Plan die für die Adressen. Der DXF-Export enthält von jeder Leuchte nur
Symbol und Position, keine Namen und Felder – deshalb bekommt jede Leuchte in Rayon einen **Tag**
mit ihrem Namen (dicht an die Leuchte setzen). Dann:

```sh
tools/rayon_sync.py                                        # Bericht
tools/rayon_sync.py --write                                # Positionen + Namen übernehmen
tools/rayon_sync.py --export-csv docs/Lights-adressen.csv  # Tabelle mit Adressen (lokal)
```

Exporte immer unter festem Namen ablegen (überschreiben): DXF nur mit dem Leuchten-Layer als
`docs/HalleABuB_lights.dxf`, die Tabelle als `docs/Lights.csv`. Beide sind im Repo, so zeigt die
Git-Historie, wie sich der Plan verändert hat.

Der Bericht zeigt, welche Leuchte zu welchem Gerät gehört (Feld `rayon:` im Patch-Plan), was nur
auf einer Seite vorkommt, Abweichungen bei Universum und Hersteller gegenüber der Tabelle und die
**DMX-Adressen zum Eintragen in Rayon**. Einstellungen unter `plan.rayon` im Patch-Plan (Layer,
Umrechnung Meter → Pixel des Hallenplans, Symbole der DMX-Technik, Tabellenzeilen ohne Gerät).

## WLED

Das WLED-Gerät (`wled` im Patch-Plan) ist eine virtuelle Fixture auf Universum 5: Aktiv,
Preset-Nummer und Live-Kanäle für Effekte. QLC+ gibt das Universum per E1.31 an `127.0.0.1:5569` aus,
`tools/wled_bridge.py` liest es und ruft `/win&T=0`, `/win&T=1` und `/win&PL=<n>` auf.
Playlists haben in WLED ebenfalls eine Preset-Nummer und funktionieren genauso.

Auf der Seite „Aktionen“ gibt es **Aus** und einen Button je Preset (Solo-Frame). Wird der laufende
Button noch einmal gedrückt oder „Alles stoppen“, läuft wieder das Standard-Preset (`default` im
Patch-Plan); das gilt auch direkt nach dem Start von QLC+. Dunkel wird es nur mit **Aus**, solange
der Button aktiv ist. Gesamt-Szenen können es
mitschalten (`wled: <Nummer>` oder `wled: aus`), bisher macht das nur „Alles aus“.

1. `tools/wled_bridge.py --presets <IP>` listet alle Presets im Format des Patch-Plans.
2. `host` und `presets` im Patch-Plan eintragen, testen mit `tools/wled_bridge.py --send 1`
   (Preset 1) und `--send 0` (aus), dann `tools/show.py`.
3. Neben QLC+ `tools/wled_bridge.py -v` starten. Auf dem Pi läuft sie als Dienst `wled-bridge`
   (Playbook siehe [Shelly-Bulbs](#shelly-bulbs), Log: `journalctl -u wled-bridge -f`).

**Effekte im Takt**: Presets per HTTP sind dafür zu träge. Bei Effekten schickt die Bridge die Farben
direkt per UDP (WLED-Realtime, Port 21324) und gibt das Schild danach wieder frei. `effects` im
Patch-Plan legt fest, woran es teilnimmt:
- `herzschlag`, `welle`: Raum-Aktionen – pulsiert rot bzw. blitzt auf, wenn die Welle an seiner
  Position (`pos`) vorbeikommt.
- `buehne`: Aktionen der Retro Washes. Die 12 COBs steuern 12 Abschnitte des Schilds; Herzschlag rot,
  Gewitter blitzt über das ganze Schild.
- `lauflicht`: COB-Lauflichter der Bühne laufen mit, solange kein Preset gewählt ist.

Vorrang: Aus > Effekt > gewähltes Preset > Lauflicht > Standard-Preset. Test ohne QLC+:
`tools/wled_bridge.py --demo`. In WLED muss „Receive UDP realtime“ an sein (Config → Sync Interfaces).

Ohne `default` im Patch-Plan ist das Gerät aus, solange kein Preset aktiv ist. Änderungen
über die WLED-Oberfläche oder einen Neustart des WLED-Geräts bemerkt sie nicht: dann den Button
aus- und wieder einschalten. Grand Master unter 50 % wirkt wie „nichts
aktiv“, das Schild zeigt dann also das Standard-Preset.

## Shelly-Bulbs

QLC+ kann Shellys nicht direkt ansteuern. Die Bulbs sind virtuelle Fixtures (Dimmer, R, G, B, W) auf
Universum 3; QLC+ gibt es per E1.31 auf der Schnittstelle `127.0.0.1` aus (trägt der Generator ein,
von Hand: Ausgang „E1.31 / 127.0.0.1“ – Multicast-Standard oder Unicast, beides wird empfangen).
`tools/shelly_bridge.py` liest es und setzt die Bulbs per RPC (Gen2 und neuer, ohne Gerätepasswort).
Die Bridge muss deshalb auf demselben Rechner wie QLC+ laufen. Sendet eine zweite QLC+-Instanz,
wird sie ignoriert und gemeldet.

1. Bulb ins Licht-WLAN, IP herausfinden (`tools/shelly_bridge.py --find` listet alle Shellys im Netz),
   am besten fest reservieren.
2. Prüfen (von einem Rechner im Licht-WLAN): `tools/shelly_bridge.py --probe <IP>` – zeigt Modell
   und erkannte API und lässt die Bulb Rot, Grün, Blau, Weiß, Kerze und Aus zeigen.
3. IP im Patch-Plan beim Gerät eintragen (`host: "<IP>"`), dann `tools/show.py`.
4. QLC+ mit `show/show.qxw` starten, daneben `tools/shelly_bridge.py -v` (zeigt jeden Befehl).

Die Bridge sendet je Bulb nur Änderungen und höchstens alle 0,2 s (`--interval`), mit 0,5 s
Überblendung auf der Bulb (`--transition`). Nicht erreichbare Bulbs werden weiter versucht und
bekommen beim Wiederkommen den aktuellen Stand.

Auf dem Pi läuft die Bridge als systemd-Dienst `shelly-bridge`, unabhängig von QLC+ (sie wartet,
bis Daten kommen). Einrichten und aktualisieren per Ansible – IP und Benutzer des Pi vorher in
`ansible/inventory.ini` eintragen:

```sh
ansible-playbook -i ansible/inventory.ini ansible/deploy.yml                  # Bridges + Patch-Plan
ansible-playbook -i ansible/inventory.ini ansible/deploy.yml --tags all,show  # dazu show.qxw + Fixtures
```

Das Playbook installiert `python3-yaml`, falls es fehlt (nur dafür braucht der Pi Internet), kopiert Skripte und Patch-Plan nach `~/bublights` und
startet die Bridges nur neu, wenn sich etwas geändert hat. Log auf dem Pi: `journalctl -u shelly-bridge -f`.

Mit `show` wird zusätzlich das **Autostart-Projekt** von QLC+ aktualisiert. Die Web-Oberfläche
(Configuration → Autostart „current“) legt es als Kopie in `~/.qlcplus/autostart.qxw` ab, samt den
Ein-/Ausgabe-Einstellungen des Pi. Das Playbook holt diese Datei, erzeugt sie mit `tools/show.py`
aus dem Patch-Plan neu (Ein-/Ausgaben und von Hand gebundene Eingänge bleiben erhalten; lokale
Kopie in `build/`) und legt sie mit Backup zurück, dazu die eigenen Fixtures nach
`~/.qlcplus/fixtures`. Hat sich das Projekt geändert, startet das Playbook QLC+ neu und wartet,
bis die Web-Oberfläche wieder antwortet (das Licht ist dabei einige Sekunden aus). Das QLC+-Image
startet QLC+ über den Dienst `labwc-session` (meldet `pi` auf tty1 an) → labwc →
`~/.config/labwc/autostart`. labwc und QLC+ laufen dabei in der Login-Sitzung auf tty1, nicht im
Dienst – ein bloßes `systemctl restart labwc-session` reicht deshalb nicht (alte Instanz bleibt,
neue findet den Bildschirm belegt). Das Playbook stoppt den Dienst, beendet die Sitzung auf tty1
(notfalls hart) und startet den Dienst wieder.
Ohne Neustart: `-e qlcplus_restart=false`.

Außerdem behebt das Playbook einen Fehler der Web-Oberfläche von QLC+ 5.3.1: Slider auf einer Seite,
die beim Laden nicht sichtbar war, bekommen nur 40 px Schiebeweg. Es fügt in
`/usr/share/qlcplus/web/webaccess-v5.js` beim Seitenwechsel ein Neuvermessen ein (Original als
Backup daneben, nach einem QLC+-Update beim nächsten Lauf wieder). Danach die Seite im Browser neu laden.

## Einrichtung

1. Fixture installieren: `ln -s $PWD/fixtures/UKING-ZQ01334-Retro-Wash.qxf ~/.qlcplus/fixtures/`
2. Geräte am Display auf **33 Kanäle** stellen, Adressen **1, 34, 67, …** (je 33 Kanäle).
3. `uking-retro.qxw` öffnen, unter Ein-/Ausgänge das eigene DMX-Interface auf Universum 1 legen.
4. Für den Taster: auf **Universum 2** als Eingang **OSC** aktivieren (Port 7701). Nicht auf
   Universum 1 – dort ist Passthrough an, OSC-Werte würden auf DMX-Kanälen landen.

## Generator: in andere Projekte übernehmen

```sh
tools/retro_wash.py projekt.qxw                                  # vorhandene Retro Washes nutzen
tools/retro_wash.py projekt.qxw --add-fixtures 2 --osc-universe 2
tools/retro_wash.py vorlage.qxw -o show.qxw --page "Seite 3" --x 0 --y 200
```

- Findet alle Retro Washes (33-Kanal-Modus) im Workspace; die Reihenfolge der Kette ergibt sich
  aus der Adresse, abweichend mit `--order 1,0` (Fixture-IDs).
- Alles Erzeugte liegt im Funktions-Ordner **Retro Wash** und im VC-Rahmen **Retro Wash** auf der
  gewählten Seite (`--name` ändert beides). Ein erneuter Lauf ersetzt nur diese Teile; der Rest des
  Workspaces bleibt unverändert.
- In QLC+ von Hand gebundene Eingänge (MIDI, Tasten, …) an erzeugten Widgets werden anhand der
  Beschriftung übernommen. Eigene Änderungen an erzeugten Funktionen oder Widgets gehen dagegen
  verloren – dafür lieber den Generator anpassen.
- `--osc-universe U` bindet die Aktions-Buttons direkt an `/retro/aktion/1…4` (kein Auto Detect
  nötig). Das OSC-Plugin bildet Pfade per CRC-16 auf Kanalnummern ab, das Skript rechnet das nach.
- DMX-USB-Ausgänge mit begrenzter Kanalzahl (`UniverseChannels`) werden automatisch erweitert.
- QLC+ nicht mit derselben Datei offen haben bzw. danach ohne Speichern neu laden.

## Bedienung (VC-Rahmen „Retro Wash“)

- **Basis** öffnet den Master-Dimmer – ohne ihn bleibt alles dunkel (der Dimmer wirkt auf COBs *und* Ringe).
- **Lauflicht** synchron / gegenläufig / fortlaufend / Schlange / farbig über alle Geräte und
  „oben+unten“ (Solo-Frame: immer nur eine Variante). Schlange: Gerät 1 von oben nach unten, Gerät 2
  von unten nach oben usw., viermal so schnell wie das Tempo. oben+unten: COBs gehen paarweise von
  außen nach innen an und wieder aus. farbig: wie fortlaufend, dazu der Ring um die leuchtende COB in
  einer Farbe je Gerät. Ein gemeinsamer Speed-Dial, die Verhältnisse bleiben erhalten.
- **Glimmen** hält alle COBs schwach an (Grundlicht), Lauflicht und Aktionen hellen darüber auf.
- **Farbwechsel** synchron / versetzt (Geräte mit unterschiedlichen Farben).
- **Ringlauf** (zusätzlich zum Farbwechsel): eisblauer Punkt im Ring, läuft von unten nach oben –
  gegen das synchrone Lauflicht, im Tempo des Lauflichts.
- **Aktionen** (einmalig, legen sich über das Programm, jeweils höchstens ~10 s): Alle COBs 5 s,
  Herzschlag, Welle (läuft über alle Geräte), Gewitter (siehe unten),
  Schlange, oben+unten, Glühbirne (glimmt an, flackert, geht voll an), Funkeln (zufällige COBs),
  Countdown (COBs gehen nacheinander aus, Schlussblitz).
- **Gewitter**: Blitze in den Ringen (Wetterleuchten, Einschlag von oben nach unten, zwischen den
  Geräten springend), dazu „COBs aus“ und „Himmel dunkel“ (nachtblau abgedunkelter Farbwechsel).
  COBs und Himmel bleiben nur dunkel, *solange gehalten wird* – per Taster über die Impulsdauer, von
  Hand mit gehaltener Taste **G** (ein Klick auf den Button startet nur die Blitze). Nach dem
  Loslassen läuft alles wie vorher weiter.
- **Helligkeit COB / Farben** sind Submaster: sie dimmen alles, was über Buttons im jeweiligen Rahmen läuft.

| OSC-Pfad | Aktion |
|---|---|
| `/retro/aktion/1` | Alle COBs 5 s |
| `/retro/aktion/2` | Herzschlag (~10 s) |
| `/retro/aktion/3` | Welle (~9 s bei 2 Geräten, viermal runter und hoch) |
| `/retro/aktion/4` | Gewitter (~5 s) + „COBs aus“ + „Himmel dunkel“ (Flash, solange gehalten) |
| `/retro/aktion/5` | Schlange, dreimal hin und zurück (~7 s, nur bei mehreren Geräten) |
| `/retro/aktion/6` | oben+unten, dreimal füllen und leeren (~8 s) |
| `/retro/aktion/7` | Glühbirne (~10 s) |
| `/retro/aktion/8` | Funkeln (~8 s) |
| `/retro/aktion/9` | Countdown (~9 s) |

## Taster

Der Grobhandtaster (`serendipity-switch`) hängt im selben WLAN wie der QLC+-Rechner. Auf seiner
Einrichtungsseite:

| Feld | Wert |
|---|---|
| Was ein Treffer auslöst | OSC-Taste senden |
| Adresse von QLC+ | IP des QLC+-Rechners |
| OSC-Port | 7701 (Universum 2) |
| OSC-Pfad | `/retro/aktion` |
| Aktions-IDs | `1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 16, 17, 18, 19, 20, 21` – bei jedem Treffer eine zufällig, nie zweimal dieselbe hintereinander |
| Kein Treffer | `15` (Nur Niete) |
| Impulsdauer | 5000 ms – so lange bleiben beim Gewitter COBs und Himmel dunkel |
| Sperre | mindestens 18 s (Raum-Aktionen mit Countdown dauern bis ~17 s), sonst bricht ein neuer Treffer eine laufende Aktion ab |

Trefferchance nach Geschmack: 100 % löst bei jedem Druck aus. Ohne ESP32 testen:
`python3 tools/qlc_ws.py --osc-port 7701 osc <QLC-IP> /retro/aktion/3` im Taster-Projekt (der
Gewitter braucht dabei die Haltezeit, die das Tool nicht hat).

## Bausteine (übertragbar auf andere Geräte)

| Baustein | Wofür | Achtung |
|---|---|---|
| Chaser mit Duration = Fade-In, Fade-Out länger | weiches Lauflicht mit Schweif | Eine Szene kann nicht gleichzeitig in zwei Chasern laufen – eigene Szenen pro Chaser. |
| Single-Shot-Chaser über laufendem Programm | Aktionen, danach läuft alles weiter | Intensität ist HTP: eine Aktion kann nur aufhellen. |
| Submaster-Slider im Frame | Helligkeit einer Button-Gruppe, auch bei OSC-Auslösung | Wirkt nur auf Funktionen, die Buttons *im Frame* starten (nicht über Collections oder Scripts). |
| Flash-Button mit Override + Force LTP | Kanäle zwangsweise auf 0 (COBs aus) | Nur solange gedrückt, kein Fade. |
| Szene mit `BlendMode="Mask"` als Flash | bereits laufende Funktionen abdunkeln | Wirkt nur auf Faders, die *vorher* gestartet wurden. |
| Speed-Dial mit mehreren Funktionen + Presets | ein Tempo für alle Varianten, „Standard“ per Klick | Faktor (×2, ½) gilt zusätzlich zur Zeit. |

Vermeiden: Slider im Modus **Adjust** auf Intensität – sie starten ihre Funktion beim Laden selbst
und stoppen sie nach einem Stop All dauerhaft, bis man sie hochzieht.
