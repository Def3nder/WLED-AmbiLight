# AmbiCam – Kamera-Ambilight für den TCL Q7C

Eine Kamera an der gegenüberliegenden Wand filmt den Fernseher. Ein Raspberry Pi
entzerrt das Bild, mittelt die Farben am Bildrand und schickt sie per WLAN an WLED.
Das funktioniert auch mit Netflix, Prime Video und Disney+, weil die Kamera nur
sieht, was auf dem Panel leuchtet. Am Kopierschutz ändert das nichts.

```
Kamera (gegenüber)  →  Raspberry Pi: entzerren → Randzonen → Farben glätten  →  WLAN/UDP  →  WLED (ESP32) → 200 LEDs
```

## Passt das zu deinem Raum?

Ausgangslage: 55-Zoll-TV (121,8 × 68,5 cm), Kamera 4 m entfernt auf Höhe der TV-Oberkante.

| | Wert |
|---|---|
| Bildausschnitt der Camera Module 3 in 4 m (66° × 41°) | ca. 5,2 m × 3,0 m |
| Anteil des TV am Kamerabild | ca. 23 % der Breite |
| TV-Größe im Kamerabild bei 1536 × 864 | ca. 360 × 200 Pixel |
| Gebraucht für 200 LEDs | ca. 64 + 36 + 64 + 36 Zonen, also 3–6 Pixel je Zone |

Die Auflösung reicht damit gut aus. Weil die Kamera fast frontal auf den TV schaut,
ist das Bild kaum verzerrt. Den Rest gleicht die Ecken-Kalibrierung aus.

**Achtung, Sichtlinie:** Steht das Sofa zwischen Kamera und TV, verdecken Köpfe auf
Höhe der TV-Oberkante den unteren Bildrand. Ein Rechenbeispiel: Die TV-Oberkante liegt
bei etwa 1,25 m, die Sichtlinie zur Unterkante liegt 1 m vor der Kamera bei etwa 1,08 m,
und ein Kopf im Sitzen reicht bis 1,2–1,3 m. Dann die Kamera **höher hängen**, z. B.
auf 2 m, und leicht nach unten neigen. Die Software entzerrt das schräge Bild.

## Einkaufsliste

Die Preise sind grobe Richtwerte.

| Teil | Hinweis | ca. |
|---|---|---|
| Raspberry Pi 5 (2 oder 4 GB) | ein vorhandener Pi 4 reicht auch | 50–70 € |
| Raspberry Pi Camera Module 3, **Standard**, komplett mit Platine und Kabel | hat Autofokus, den die Software fest auf 4 m stellt; Ersatz: NoIR (siehe unten) | 25–30 € |
| Kamerakabel für den Pi 5 (22 → 15 Pin) | Länge nach Montage, 200–500 mm; beim Pi 4 liegt das Kabel bei | 3–5 € |
| Netzteil 27 W USB-C (offizielles Pi-5-Netzteil) | Steckdose an der Kamerawand nötig | 13 € |
| Active Cooler für den Pi 5 | | 6 € |
| microSD-Karte 32 GB (A1/A2) | | 10 € |
| Gehäuse für Pi und Kamera, kleine Wandhalterung mit Kugelkopf | Kamera muss sich neigen lassen | 10–20 € |

Zusammen etwa 120–150 €. WLED mit ESP32 und 200 LEDs ist schon vorhanden.

**Ersatz, wenn die Standardversion fehlt: Camera Module 3 NoIR (76°).** Sie hat denselben
Sensor und denselben Bildwinkel, aber keinen Infrarotfilter. Der TV selbst strahlt
praktisch kein Infrarot ab, deshalb geht das grundsätzlich. Infrarot aus dem Raum
verfälscht aber die Farben: Sonne durchs Fenster, Glüh- oder Halogenlampen, ein Kamin.
Am stärksten trifft das dunkle Szenen, die dann einen Rot- bzw. Magentastich bekommen.
Abends mit LED-Beleuchtung fällt das kaum auf. Einen gleichbleibenden Farbstich gleicht
das Einmessen aus. Die Software braucht keine Änderung, Raspberry Pi OS erkennt die
NoIR-Variante und lädt ihre eigene Farbabstimmung. Bei Bedarf hilft ein kleiner
IR-Sperrfilter vor dem Objektiv.

Ungeeignet ist die **Sensor Assembly** (z. B. SC2241): Ihr fehlen Platine und Kabel.

## Wo AmbiCam seine Daten ablegt

Zwei Dateien, beide dort, wo `--config` hinzeigt. Mit dem Dienst aus `install.sh` ist das `/var/lib/ambicam/` (außerhalb des Repositorys, ein Update überschreibt sie nie):

| Datei | Inhalt | Gehört nicht ins Projekt, weil … |
|---|---|---|
| `config.json` | alles, was du **einstellst**: WLED-Adresse, LED-Zahlen, Helligkeit, Glättung, Kamera, MQTT-Zugang | WLAN-Adressen und Passwörter drinstehen können |
| `config.calibration.json` | alles, was das Einmessen **ermittelt**: Bildschirmecken, Schwarzwert, Weißabgleich, Kamera-Farbverstärkung und das Farbprofil mit seiner Messtabelle | sie nur für genau diese Kamera an genau dieser Stelle gelten |

So bleibt die `config.json` kurz und lesbar. Die Kalibrierdatei lässt sich einzeln sichern, löschen
(dann wird neu eingemessen) oder auf einen anderen Pi kopieren, wenn die Kamera am selben Platz hängt.
Sie wird nur neu geschrieben, wenn sich daran etwas geändert hat, und erst angelegt, wenn eingemessen wurde.

**Bestehende Dateien:** Hat eine frühere Version alles in der `config.json` abgelegt, trennt AmbiCam beim
nächsten Start beides auf. Vorher entsteht eine Kopie `config.json.bak`, die nie überschrieben wird.
Gibt es beide Dateien, gilt die Kalibrierdatei. Ist sie unlesbar (z. B. abgeschnitten), wird sie als
`config.calibration.json.bad` aufgehoben, und AmbiCam startet ohne Kalibrierung. Dann einfach neu einmessen.

## USB-Webcam statt Pi-Kamera (zum Testen)

Mit einer USB-Webcam lässt sich das Ganze schon vor dem Kauf der Pi-Kamera ausprobieren,
auch die Kalibrierungen. Am Pi (Raspberry Pi OS) funktioniert es mit dem vorinstallierten
`v4l-utils`; sonst `sudo apt install v4l-utils`.

```sh
v4l2-ctl --list-devices
cd /opt/ambicam/camera && python3 -m ambicam --config /var/lib/ambicam/config.json --source usb   # Dienst vorher stoppen: sudo systemctl stop ambicam
```

`--source usb` nimmt die erste USB-Kamera. Bei Bedarf: `--source usb:/dev/video0`. Im Eintrag
`camera` der `config.json` steht der Wert dauerhaft, dann geht es ohne `--source`.

Eine Webcam regelt Belichtung, Weißabgleich und Helligkeit normalerweise selbst. Das ist für
ein Ambilight falsch: Dunkle Filmszenen würden aufgehellt, die Farben würden wandern. AmbiCam
stellt deshalb alle Automatiken ab und setzt feste Werte:

| Regler | Wert |
|---|---|
| Belichtung | manuell, Zeit aus „Belichtungszeit“ (Standard 1/120 s; die Kamera rechnet in Schritten von 100 µs) |
| Weißabgleich | manuell, Farbtemperatur 4500 K (einstellbar) |
| Verstärkung (Gain) | 64 (einstellbar) |
| Netzfrequenz | 50 Hz, gegen Streifen unter Kunstlicht (die Kamera steht ab Werk oft auf 60 Hz) |
| Feste Bildrate | ja (die Kamera darf die Bildrate bei wenig Licht nicht senken) |
| Helligkeit, Kontrast, Sättigung, Schärfe, Gegenlichtausgleich | auf die Werkseinstellung der Kamera |
| Bildformat | 1280 × 720, MJPEG, 30 Bilder/s |

Welche Regler eine Kamera tatsächlich hat, fragt AmbiCam vorher ab. Fehlt einer, wird er
übersprungen und in der Weboberfläche unter „Kamera“ gemeldet, ebenso wenn die Kamera einen
Wert nicht genau übernimmt. Eine **Logitech C310** hat meines Wissens keinen Fokusregler
(Fixfokus). Gesehen an echten Reglerlisten dieser Kamera: Belichtung, Weißabgleich,
Verstärkung und Netzfrequenz lassen sich setzen.

**Meldung „Corrupt JPEG data: … extraneous bytes before marker 0xd0“:** Das ist eine Warnung der
JPEG-Bibliothek, die das MJPEG-Bild der Webcam entpackt. Im Datenstrom standen überzählige Bytes.
Das Bild kommt meist trotzdem an, aber der Weg von der Kamera ist gestört. Der Reihe nach probieren:
1. Kamera direkt an einen USB-Anschluss des Pi, **ohne Hub**, mit einem kurzen, guten Kabel.
2. Netzteil prüfen: `vcgencmd get_throttled` sollte `throttled=0x0` zeigen. Bei anderen Werten reicht der Strom nicht.
3. Weniger Daten: In `config.json` `"usb_width": 640, "usb_height": 480, "usb_fps": 15` setzen.
4. Ohne Kompression: `"usb_format": "YUYV"`. Das ist stabil, schafft aber nicht jede Größe schnell. Die
   Logitech C310 liefert unkomprimiert 640 × 360 und 640 × 480 mit 30 Bildern pro Sekunde, 960 × 544 mit
   15, 1280 × 720 nur mit **7,5**. Für den Test empfohlen (16:9, 30 Bilder/s):
   `"usb_format": "YUYV", "usb_width": 640, "usb_height": 360, "usb_fps": 30`. Liefert die Kamera
   nicht, was verlangt ist, steht das in der Weboberfläche unter „Kamera“.
5. Was die Kamera anbietet: `v4l2-ctl -d /dev/video0 --list-formats-ext`.

Nach Änderungen an Größe, Bildrate oder Format den Dienst neu starten
(`sudo systemctl restart ambicam`). Die Bildschirmecken müssen danach neu eingemessen werden,
weil sie für eine bestimmte Bildgröße gelten.

**Die Warnung im Terminal ausblenden:** AmbiCam filtert die Zeile „Corrupt JPEG data …“ bei einer
USB-Kamera selbst aus der Fehlerausgabe heraus, alles andere bleibt unverändert sichtbar. Damit die
Information nicht verloren geht, zählt AmbiCam die ausgeblendeten Warnungen: Sind es welche, steht in
der Weboberfläche unter „Kamera“ z. B. „7 beschädigte JPEG-Bilder in der letzten Minute“. Ob der Filter auf
deinem Pi wirkt, prüft ein Selbsttest, der die echte Warnung erzeugt:

```sh
cd /opt/ambicam/camera && python3 -m ambicam.stderrfilter
```

Er meldet „Filter funktioniert“ oder „Filter wirkt NICHT“. Im zweiten Fall startest du von Hand mit
`2>/dev/null` (Fehlermeldungen insgesamt ausblenden) oder lebst mit der Zeile. Unter Windows wirkt der
Filter nicht, dort schreibt OpenCV die Warnung an ihm vorbei; das betrifft nur Tests am PC.

Grenzen im Vergleich zur Pi-Kamera:
- **Bildwinkel:** Eine Webcam sieht meist weiter (C310: etwa 60° diagonal laut Hersteller). Der TV
  ist bei 4 m Abstand etwa 30 % der Bildbreite breit: ca. 390 Pixel bei 1280, ca. 195 Pixel bei 640
  Pixel Bildbreite. Für Ecken-Erkennung und Farbmessung reicht das, für feine Stufen weniger.
- **Verzögerung:** Webcams puffern und komprimieren, etwa 50–150 ms. Bei weich überblendeten
  Farben ist das kaum zu merken.
- **Kein Ein-Knopf-Weißabgleich der Kamera:** Der Knopf „Kamera-Weißabgleich“ fehlt bei
  Webcams. Die Farbtemperatur stellst du von Hand ein; das Farbprofil gleicht den Rest aus.
- **Bildgröße:** Gespeicherte Bildschirmecken gelten für die Bildgröße, mit der sie gesetzt
  wurden. Nach dem Umstecken auf eine andere Kamera einmal neu einmessen.
- **Windows:** Dort kann AmbiCam die Regler nicht setzen (`v4l2-ctl` gibt es nur unter Linux).
  Die Kamera läuft mit ihrer Automatik, die Weboberfläche weist darauf hin.

## Das Kamerabild ruckelt

Zwei verschiedene Dinge können ruckeln, und sie haben nichts miteinander zu tun:

1. **Die Vorschau in der Weboberfläche.** Früher war sie ein Standbild, das nur alle 0,7 Sekunden neu geladen
   wurde (etwa 1,3 Bilder pro Sekunde). Das sieht immer wie eine Diaschau aus, ganz gleich, was die Kamera
   liefert; ein Wechsel zwischen YUYV und MJPG ändert daran nichts. Jetzt ist es ein echter **Live-Stream**
   mit bis zu 12 Bildern pro Sekunde, im Browser gemessen: etwa 11 Bilder pro Sekunde statt 1,3. Wer es
   anders möchte, ruft `/stream.mjpg?fps=25&width=1280` direkt auf (höchstens 25 Bilder pro Sekunde).
2. **Die Kamera selbst.** Sie liefert die Bilder, aus denen die LED-Farben entstehen. Ob sie gleichmäßig
   liefert, zeigt die Kopfzeile der Weboberfläche: Dort steht die tatsächliche Bildrate. Fährst du mit der Maus
   darüber, steht dort auch der übliche Abstand zwischen zwei Bildern, die **längste Pause** und die Zahl der
   **Aussetzer** (Pausen von mehr als dem 2,5-fachen des üblichen Abstands) in den letzten 5 Sekunden.
   Macht die Kamera eine Pause von 200 ms oder mehr, färbt sich das Feld rot und zeigt „Kamera ruckelt“.

Was man tun kann, wenn die **Kamera** ruckelt (rotes Feld):
- **Direkt am Pi, ohne Hub, mit kurzem Kabel.** Eine gestörte USB-Verbindung zeigt sich als Pausen.
- **Belichtung im Blick behalten.** Eine Belichtungszeit, die länger ist als ein Kamerabild (bei 30 Bildern
  pro Sekunde länger als 1/30 s), senkt die Bildrate. Bei schwachem Licht kürzer belichten und dafür die
  Verstärkung erhöhen.
- **Weniger Daten:** `"usb_width": 640, "usb_height": 360` in der `config.json`. Danach neu einmessen.
- **Pi-Last prüfen:** `top` zeigt, ob etwas anderes den Prozessor belegt. AmbiCam selbst braucht je Bild etwa
  ein bis wenige Millisekunden (Anzeige „Verarbeitung“ im Tooltip).

Steht dort dagegen eine gleichmäßige Bildrate (z. B. 30 Bilder/s, keine Aussetzer), aber die Vorschau wirkt
trotzdem zäh, liegt es am Netzwerk zwischen Pi und Browser (WLAN). Dann hilft die Vorschau mit
`/stream.mjpg?fps=8&width=640`.

## WLED vorbereiten

- **LED-Anzahl:** Unter *Config → LED Preferences* die Zahl auf 200 stellen.
- **Echtzeit-Empfang:** Unter *Config → Sync Interfaces → Realtime* muss „Receive UDP
  realtime“ aktiv sein (Standard). Die Software sendet DRGB auf Port 21324; 200 LEDs
  passen in ein einziges Paket.
- **Feste Adresse:** Dem ESP32 im Router eine feste IP-Adresse geben.

## Raspberry Pi einrichten (install.sh und update.sh)

Der Code liegt auf GitHub (`https://github.com/Def3nder/WLED-AmbiLight.git`, Branch `main`). Auf dem Pi sorgen zwei Skripte für alles Weitere,
nach dem Muster der anderen Dienste: **`install.sh`** richtet einmalig alles ein, **`update.sh`** holt später den neuesten Stand. AmbiCam läuft
danach als **Dienst** und startet nach jedem Neustart des Pi von selbst, ohne dass du etwas von Hand starten musst.

**Voraussetzung:** Der Stand, der auf den Pi soll, muss auf GitHub liegen (`git push` vom PC). Die Skripte holen nur, was dort ist.

### Einmalig: Pi vorbereiten und installieren

1. Raspberry Pi OS Lite (64 Bit) mit dem Raspberry Pi Imager auf die Karte schreiben. Dabei gleich WLAN, Benutzer (hier `ralf`) und SSH einrichten.
2. Kamera anschließen und prüfen: `rpicam-hello --list-cameras` (bei einer USB-Webcam: `v4l2-ctl --list-devices`).
3. Auf dem Pi, als `ralf`:
   ```sh
   sudo install -d -o ralf -g ralf /opt/ambicam
   git clone https://github.com/Def3nder/WLED-AmbiLight.git /opt/ambicam
   cd /opt/ambicam/camera && ./install.sh
   ```
   Ist das Repository privat, vorher einen Zugang einrichten (Deploy-Key oder Token) oder `git clone` mit einer SSH-Adresse benutzen.
   Ist das Skript nicht ausführbar, hilft `bash install.sh` (und `git add --chmod=+x camera/install.sh camera/update.sh` auf dem PC, einmal).

`install.sh` macht, in dieser Reihenfolge (jeder Schritt wird vorher geprüft, das Skript lässt sich beliebig oft wiederholen):

1. **Pakete installieren**, die fehlen (Liste in `deploy/apt-packages.txt`): OpenCV, NumPy, `git`, `curl` als Pflicht; Pi-Kamera (`python3-picamera2`),
   Home Assistant (`python3-paho-mqtt`), `adb`, `v4l-utils` als optional (ein fehlendes optionales Paket ist nur eine Warnung). Mit `SKIP_APT=1` ohne diesen Schritt.
2. **Gruppe `video`:** nimmt `ralf` auf, damit der Dienst die Kamera benutzen darf.
3. **Einstellungen anlegen:** `/var/lib/ambicam/` (außerhalb des Repositorys, damit ein Update sie **nie** überschreibt). Gibt es schon eine `~/ambicam/config.json`
   (und `config.calibration.json`) aus dem Betrieb von Hand, werden die Dateien dorthin **kopiert**, die alten bleiben liegen. Eine vorhandene Einstellung in `/var/lib/ambicam` wird nicht angefasst.
4. **Dienst `ambicam`:** schreibt `/etc/systemd/system/ambicam.service`, meldet ihn für den Systemstart an (`systemctl enable`) und startet ihn. Er läuft als `ralf`,
   nach dem Netzwerk, startet bei einem Absturz neu und gibt nach 10 Fehlstarts in 5 Minuten auf (zum Beispiel bei fehlender Kamera), statt endlos zu scheitern.
5. **sudo-Regel** `/etc/sudoers.d/ambicam` (siehe unten).
6. **Prüfung:** Wartet bis zu 30 Sekunden, ob die Weboberfläche antwortet, und sagt sonst, wo man nachsieht (`journalctl -u ambicam -n 50`).

Danach: `http://ambicam.local:8080/`.

### Update, auch aus der Ferne

Auf dem Pi oder vom PC aus, **ohne Passwort**:

```powershell
ssh ralf@ambicam.local "cd /opt/ambicam/camera && ./update.sh"
```

`update.sh` macht:

1. Prüft, dass nichts Lokales im Weg ist (geänderte, verfolgte Dateien, falscher Branch) und holt `main` von GitHub. Gibt es nichts Neues, passiert nichts
   („schon aktuell“; `FORCE=1` startet trotzdem neu).
2. Zeigt, was neu ist, und holt es per `git pull --ff-only` (kein Überschreiben, kein Zusammenführen).
3. **Prüft den neuen Stand, bevor der Dienst angefasst wird:** lässt er sich laden? Wenn nicht, wird der Stand zurückgesetzt, und der Dienst läuft unverändert weiter.
   Mit `RUN_TESTS=1` läuft vorher die ganze Testsuite (dauert auf dem Pi mehrere Minuten).
4. Stoppt den Dienst, **sichert** `/var/lib/ambicam` nach `/var/backups/ambicam` (die letzten 10 bleiben) und startet den Dienst wieder.
5. **Prüft, ob die Weboberfläche antwortet.** Wenn nicht, geht es **automatisch auf den vorherigen Stand zurück**, startet neu und meldet das ausdrücklich als
   „Update fehlgeschlagen und zurückgenommen“. Startet auch der alte Stand nicht, steht dabei, dass es vermutlich nicht am Update liegt (Kamera?).
6. Weist darauf hin, wenn sich `install.sh` oder die Paketliste geändert haben (dann einmal `./install.sh` ausführen).

### Die sudo-Regel (warum update.sh ohne Passwort geht)

`install.sh` legt `/etc/sudoers.d/ambicam` an. Sie erlaubt `ralf` **ausschließlich** diese drei Befehle ohne Passwort, nichts sonst:

```
ralf ALL=(root) NOPASSWD: /usr/bin/systemctl start ambicam, /usr/bin/systemctl stop ambicam, /usr/bin/systemctl restart ambicam
```

Sie gilt nur für den Dienst `ambicam` (kein `ALL`, keine Jokerzeichen, kein `apt`, keine Shell). Die Datei wird vor dem Einspielen mit `visudo -c` geprüft
(eine fehlerhafte Datei in `sudoers.d` würde sudo sperren) und gehört `root` mit Rechten 440. Entfernen: `sudo rm /etc/sudoers.d/ambicam`,
oder gar nicht erst anlegen mit `SUDOERS=0 ./install.sh` (dann fragt `update.sh` am Anfang einmal nach dem sudo-Passwort).
**Pakete installieren** darf `ralf` ohne Passwort bewusst **nicht** (das wäre gleichbedeutend mit root): Dafür bleibt `./install.sh` mit Passwort.

### Nützliche Befehle

```sh
systemctl status ambicam          # läuft er?
journalctl -u ambicam -f          # Protokoll mitlesen
sudo systemctl restart ambicam    # neu starten (Einstellungen von Hand geändert)
sudo systemctl disable --now ambicam   # nicht mehr beim Start, und jetzt stoppen
```

Manuell zum Ausprobieren (Dienst vorher stoppen, die Kamera lässt sich nur einmal öffnen):
`cd /opt/ambicam/camera && python3 -m ambicam --config /var/lib/ambicam/config.json`.

## Kamera über Kopf oder spiegelverkehrt

Hängt die Kamera auf dem Kopf, genügt ein Klick auf **„Kamera hängt kopfüber“** unter
„Bildausrichtung“. Das setzt **beide** Haken, „Vertikal spiegeln“ und „Horizontal spiegeln“.
Beides ist nötig: Eine Drehung um 180° ist eine Spiegelung an beiden Achsen. Nur vertikal
gespiegelt wäre das Bild links und rechts vertauscht, und die LEDs der Seiten säßen
auf der falschen Seite. Für eine Kamera, die nur spiegelverkehrt liefert, genügt ein einzelner Haken.

- **Ecken:** Beim Umschalten dreht AmbiCam die gespeicherten Ecken selbst mit. Neu einmessen
  musst du nur, wenn du die Kamera dabei auch bewegt hast.
- **Alle Kameras:** Die Spiegelung geschieht in der Software, sie wirkt bei Pi-Kamera und USB-Webcam
  gleich. Die Haken stehen in `config.json` (nicht in der Kalibrierdatei).
- **Prüfen:** Das Kamerabild in der Weboberfläche muss danach aufrecht stehen.
  „LED-Seiten prüfen“ zeigt, ob oben, rechts, unten und links stimmen.

## Weißabgleich der Pi-Kamera

Eine Einstellung „Farbtemperatur in Kelvin“ gibt es bei der Pi-Kamera nicht, und das ist normal.
Im manuellen Weißabgleich von libcamera legt man nur zwei **Verstärkungen** fest: Rot und Blau
(Grün bleibt bei 1). Die Farbtemperatur kennt die Kamera nur als Schätzung, die sie aus diesen
Verstärkungen und ihrer Farbabstimmung ableitet. Man kann sie lesen, aber nicht setzen.

- **Felder:** Unter „Kamera“ stehen jetzt „Weißabgleich: Rot-Verstärkung“ und „Blau-Verstärkung“.
  Eine zu hohe Rot-Verstärkung macht das Bild wärmer (rötlicher), eine zu hohe Blau-Verstärkung kälter.
- **Einfacher:** Der Knopf **„Kamera-Weißabgleich“** (TV zeigt Weiß) stellt beide Werte ein und
  trägt sie ein. **Gemessen wird nur im Inneren des Bildschirms**, in demselben Bereich wie bei allen anderen Messungen, und nicht
  im ganzen Bild: Die eingebaute Automatik der Kamera wertete früher das **ganze Bild** aus, sodass Lampen, Wand und Holz im Raum
  das Ergebnis bestimmten (der TV kam dann bläulich an, bei einem Wert wie Rot 1,5 und Blau 2,8). Jetzt zeigt der Pi Weiß und
  misst nur den Bildschirm. Er nimmt dabei **nichts über die Kamera an** (weder ihre Kennlinie noch, dass Rot und Blau nur auf ihren
  eigenen Kanal wirken: eine echte Kamera mischt die Kanäle nach dem Weißabgleich noch einmal durch eine Farbmatrix). Stattdessen
  probiert er aus: zwei kleine Testschritte (etwas mehr Rot, etwas mehr Blau) zeigen, wie **diese** Kamera reagiert, daraus rechnet er die
  Gains (Newton-Verfahren im Logarithmus) und korrigiert nach; ein Schritt wird nur übernommen, wenn das Weiß dadurch neutraler wird, sonst
  halbiert. Ziel: Rot/Grün und Blau/Grün innerhalb von 2 % von 1. Das sind meist 4 bis 7 Messungen, höchstens 12. Wird ein Kanal abgeschnitten, bleibt
  der Punkt außen vor, er wird weder als bester Stand gemerkt noch zum Lernen benutzt. Die Meldung nennt die Messungen und die Verhältnisse; der ganze
  Verlauf (Gains und Verhältnisse jeder Messung) steht im Status (`white_balance.history`), damit sich ein Lauf auch nachträglich ansehen lässt.
  Die **Ecken müssen festgelegt sein**.
- **Belichtung dabei:** Weiß darf nicht überstrahlen, sonst ist die Messung wertlos (ein abgeschnittener Kanal lässt sich nicht
  ausgleichen). Ist Weiß bei deiner Belichtung überstrahlt, misst AmbiCam **kurz mit kürzerer Belichtung** (halbiert bis zu fünfmal)
  und stellt danach alles wieder auf deine Einstellung. Deine Belichtung ändert sich dadurch nicht, die Gains sind davon unabhängig.
  Klappt es bei keiner Belichtung, steht in der Meldung, dass Weiß überbelichtet ist; ist der Bildschirm zu dunkel, steht das dort.
- **Feinarbeit:** Was dann an Farbstich bleibt, gleichen Weißabgleich in der Software und das
  Farbprofil aus. Bei der USB-Webcam dagegen gibt es einen echten Kelvin-Regler.

## Sensor-HDR der Pi-Kamera (zum Testen)

Die Camera Module 3 kann auf dem Sensor selbst eine lange und eine kurze Belichtung mischen (HDR). Das ist der Regler
`wide_dynamic_range` am Sensor-Gerät (`/dev/v4l-subdevN`), geschaltet mit `v4l2-ctl`. Standardmäßig ist es **aus**: AmbiCam fährt mit fester
Belichtung, festem Gain und festen Weißabgleich-Gains, ohne HDR. Der Haken **„Sensor-HDR (Camera Module 3, Test)“** unter „Kamera“ schaltet es
ein. Warum man es probieren kann: Bei einem hellen HDR-TV muss die feste Belichtung so kurz sein, dass Weiß nicht überstrahlt, und dann fehlt
im Dunkeln Signal. Mit HDR liefert der Sensor beides in einem Bild.

**Ergebnis des ersten Tests an der echten Camera Module 3 (2026-12-15): für die Farbmessung nicht geeignet, besser aus lassen.** Mit
HDR an (und 1/60 s, die Belichtung, die „Belichtung & Verstärkung optimieren“ gewählt hat) war der mittlere Fehler der Farbkalibrierung
**ΔE 20,0 statt 3,3** ohne HDR, die Bildrate **30 statt 44** Bilder pro Sekunde. Die rohen Kamerawerte zeigen warum: Die Tonkurve ist stark
zusammengedrückt (Grau 16 → 40, Grau 32 → 103, Grau 128 → 177, Grau 192 → 194, Weiß → 203: zwischen Grau 192 und Weiß liegen nur wenige
Stufen, Pastelltöne sind kaum von Weiß zu unterscheiden), und sie ist **nicht für jeden Kanal gleich**: Das dunkle „Glut dunkel“ (Rot 56)
kam mit Rot **199** an, ein Grau mit Rot 64 nur mit etwa 147. Ein Profil aus einer Kennlinie je Kanal plus Matrix kann das nicht ausgleichen. Auch
„Belichtung & Verstärkung optimieren“ erkannte die Pastelltöne deshalb nicht. Getestet wurde nur diese eine Einstellung; HDR bei sehr kurzer
Belichtung ist nicht probiert. Die Kalibrierung warnt jetzt bei HDR und hohem Fehler.

Was sich dabei ändert, und was offen ist:

- **Auflösung und Bildrate:** Im HDR-Modus bietet der Sensor nur seinen Modus mit 2304 × 1296 an, die Bildrate ist meines Wissens niedriger als die
  44 bis 60 Bilder pro Sekunde ohne HDR. Die tatsächliche Rate zeigt die Kopfzeile der Seite.
- **Belichtung:** Wie `ExposureTime` und Gain im HDR-Modus wirken und ob 700 µs dort möglich sind, ist offen. Probiere es aus und achte auf die Kopfzeile
  und das Kamerabild.
- **Tonkurve:** Der Sensor mischt nichtlinear. Das Farbprofil kann das teilweise ausgleichen, aber am Übergang zwischen den Belichtungen sind Farbverschiebungen
  möglich. Ob es besser oder schlechter wird, zeigt die **Farbkalibrierung**: nach dem Einschalten neu kalibrieren und den Fehler (ΔE) der Gruppen,
  vor allem „Nacht“ und „Dunkel“, mit dem von vorher vergleichen (zuletzt 3,3 im Mittel, „Nacht“ 3,1).

So geht AmbiCam damit um:

- **Reihenfolge:** HDR wird **vor** dem Öffnen der Kamera geschaltet (Picamera2 liest die Sensormodi beim Start) und **nach** dem Schließen wieder zurückgenommen,
  aber nur, wenn AmbiCam es eingeschaltet hat. Beim Aus- und Wiedereinschalten mit dem Schalter „AmbiCam“ gilt dasselbe.
- **Umschalten:** Ändert sich der Haken, wird die Kamera kurz geschlossen und mit der neuen Einstellung wieder geöffnet (ein, zwei Sekunden ohne Bild). Ist
  AmbiCam aus, wirkt es beim nächsten Einschalten.
- **Nie ein Fehler:** Fehlt `v4l2-ctl` (Paket `v4l-utils`, auf dem Pi `sudo apt install v4l-utils`), fehlt die Berechtigung für `/dev/v4l-subdev*`, hat die
  Kamera den Regler nicht oder übernimmt der Sensor den Wert nicht, läuft die Kamera im **normalen Modus**, und unter „Kamera“ steht in Worten, warum.
- **Gesperrt, solange die Kamera offen ist:** Der Regler trägt auf einer laufenden Kamera die Marke `grabbed` (und `modify-layout`: das Umschalten
  ändert das Format). So sah es auf einem Pi aus, auf dem der Dienst lief: `wide_dynamic_range ... value=0 flags=grabbed, modify-layout, has-min-max`
  an `/dev/v4l-subdev0` (der Sensor; `subdev1` hat den Regler nicht). Deshalb lässt sich HDR **nicht von Hand mit `v4l2-ctl` testen, solange der Dienst
  läuft**, und deshalb schaltet AmbiCam es vor dem Öffnen. Ist er trotzdem gesperrt, weil ein anderes Programm (z. B. `rpicam-hello`) die Kamera
  benutzt, versucht AmbiCam nichts und sagt, dass die Kamera in Benutzung ist.
- **Liegengeblieben:** Ist HDR nach einem Absturz oder durch ein anderes Programm noch an, obwohl der Haken aus ist, wird es beim Öffnen ausgeschaltet.
- **Das Profil merkt es sich:** Mit dem Farbprofil wird gespeichert, ob HDR an war. Ändert sich das, meldet die Seite „Farbprofil passt nicht“
  (auch der Sensor in Home Assistant), denn die Kamera zeichnet dann mit einer ganz anderen Tonkurve.
- **Zum Zurückgehen** den Haken ausschalten und speichern.
- **Vergleich an der echten Kamera (2026-12-15, mittlerer Fehler ΔE der Farbkalibrierung, Verstärkung 1,12, wo nichts anderes steht):**

  | Einstellung | Fehler | Bilder/s | Pastell | Haut | Dunkel | Nacht |
  |---|---|---|---|---|---|---|
  | HDR an, 1/60 s | 21,3 (neues Modell 15,0) | 30 | 10,6 | 6,0 | 28,2 | 8,6 |
  | HDR an, 1/500 s | 7,85 | 30 | 19,9 | 10,4 | 7,4 | 4,1 |
  | HDR an, 1/1000 s | 4,06 | 30 | 6,6 | 5,7 | 5,7 | 3,6 |
  | HDR an, 1/1000 s, Verstärkung 2,0 | 6,28 | 30 | **15,8** | 7,6 | 6,2 | 3,2 |
  | **HDR aus, 1/1000 s** | **3,47** | **43** | **5,3** | **4,9** | **3,5** | **3,2** |
  | HDR aus, 1/1000 s, Verstärkung 1,75 | **3,42** | 43 | – | – | – | – |
  | HDR aus, 1/1000 s, Verstärkung 2,0 | 3,51 | 43 | 5,3 | 4,6 | 3,7 | 3,4 |

  **Ergebnis: Das HDR bringt hier nichts.** Eine Belichtungsreihe mit HDR (700 bis 16600 µs) zeigte, dass Dunkles und satte Farben sich nicht
  zugleich verbessern lassen: Ab etwa 2800 µs schneiden Rot und Blau ab, darunter fehlt dem Dunklen das Signal (Grau 16 misst bei 1000 µs nur
  1,6). Bei der kurzen Belichtung, mit der die satten Farben noch passen, sieht das HDR aus wie eine normale Kamera, kostet aber gut ein Drittel der
  Bildrate. Ohne HDR ist der Fehler kleiner und die Bildrate höher. Der Haken bleibt deshalb **aus** (Standard).
  Mit HDR wird es bei mehr Verstärkung **schlechter**, nicht besser: Bei Verstärkung 2,0 messen „Grau 224“ und „Weiß“ in der Kamera 163,3 und 164,4, also
  nur eine Stufe auseinander. Die Pastelltöne liegen in diesem zusammengedrückten Bereich („Pastell Flieder“ ΔE 34,8) und lassen sich nicht mehr von Weiß trennen.
- **Das Farbprofil kennt dafür ein zweites Modell (Helligkeits-Verstärkung):** Das Sensor-HDR hebt jedes Pixel um eine Verstärkung an, die von
  der Helligkeit des **Pixels** abhängt (dunkel stark, hell kaum), nicht je Farbkanal. Die Kalibrierung rechnet deshalb zwei Modelle durch, das
  bisherige je Kanal und das neue (die Helligkeit des Pixels wird über die Tabelle der Grautreppe zurückgerechnet, alle drei Kanäle um denselben
  Faktor, danach die 3×3-Matrix), und behält das, das die weggelassenen Farben besser vorhersagt. Das neue gewinnt nur, wenn es klar besser ist
  (mindestens 5 %). In der Zusammenfassung des Profils steht dann „Modell: Helligkeits-Verstärkung (für Sensor-HDR)“. An den echten Messungen
  der Camera Module 3 (1/60 s, HDR an, 2026-12-15) sinkt der Fehler damit von ΔE 21,3 auf 15,0, bei Pastell auf 10,6, bei Haut auf 6,0 und bei
  dunklen Szenen auf 8,6. **Eine Grenze bleibt:** Ist bei einer Farbe ein Kamerakanal am Anschlag (ab 245), ist die gesendete Farbe nicht mehr
  zu erkennen. Bei 1/60 s traf das Rot, Blau, Magenta und andere satte Farben (Grundfarben ΔE 50). Die Kalibrierung warnt dann
  („… am Anschlag … kürzere Belichtung wählen“). Das Modell kann fehlende Information nicht ersetzen, hier hilft nur eine kürzere Belichtung.

Ob dein Pi es kann, zeigt:

```sh
for d in /dev/v4l-subdev*; do echo "$d"; v4l2-ctl -d "$d" -l | grep -i wide_dynamic_range; done
```

(Auf einem Pi mit laufendem Dienst steht dort `flags=grabbed`: das ist normal, siehe oben. Der Regler ist da.)

## Einmessen

Zuerst immer: WLED-Adresse und LED-Zahlen eintragen. Danach die Ecke, an der LED 1 sitzt,
und die Richtung einstellen, jeweils vom Sofa aus gesehen. Speichern und **„LED-Seiten
prüfen“** drücken: Oben muss rot leuchten, rechts grün, unten blau, links gelb, LED 1–3 weiß.

### Ein Knopf: alles automatisch (empfohlen)

Der Pi schaltet die Testbilder per adb selbst auf dem TV und misst alles in etwa
30 Sekunden:

1. TV einschalten, falls er im Standby ist.
2. Weißes und schwarzes Testbild zeigen. Der Bildschirm ist das, was sich zwischen beiden
   ändert. Das funktioniert unabhängig von Raumlicht, Möbeln und Personen.
3. Bei der **Pi-Kamera:** den **Kamera-Weißabgleich nur auf dem Bildschirm** einstellen (Rot- und Blau-Verstärkung, siehe „Weißabgleich
   der Pi-Kamera“; dafür müssen die Ecken schon bekannt sein, deshalb kommt er nach Schritt 2), danach Weiß und Schwarz noch einmal
   messen, weil sich die Kamera dabei verändert hat.
4. Schwarzwert und Weißabgleich in der Software aus den beiden Bildern bestimmen.
5. Selbsttest mit den farbigen Rändern. Hängt die Kamera kopfüber, korrigiert AmbiCam
   die Ecken selbst.
6. TV zurück auf den Startbildschirm, bzw. wieder in den Standby, wenn er aus war.

Einrichtung:
- Am TV unter *Entwickleroptionen* „USB-Debugging“ einschalten (wie für die Tests).
- In der Weboberfläche unter **Ein-Knopf-Einmessen** die TV-Adresse eintragen
  (z. B. `192.168.1.77`).
- **„Alles automatisch einmessen“** drücken. Beim ersten Mal fragt der TV
  „USB-Debugging zulassen?“. Mit **„Immer von diesem Computer zulassen“** bestätigen und
  noch einmal starten.

Die Test-App „AmbiLight-Test“ muss auf dem TV installiert sein; sie zeigt die Testbilder (Bauen und Installieren: [Haupt-README](../README.md#die-test-app-auf-dem-tv)).
Den Knopf gibt es auch in Home Assistant („Automatisch einmessen“).

**Zur Sicherheit:** Mit dieser Freigabe kann der Pi den Fernseher vollständig fernsteuern.
Der Schlüssel dafür liegt auf dem Pi unter `~/.android/`. Wer das nicht möchte, misst
von Hand ein (siehe unten) und lässt die TV-Adresse leer.

### Das Farbprofil und die Kamera-Einstellung (Warnung, Schwarzwert, Ausgleich)

Das Farbprofil gilt nur für die **Kamera-Einstellung, mit der es gemessen wurde**. Läuft die Kamera später mit der doppelten
Belichtung, ist jeder Rohwert größer, und das Profil liest ihn als hellere Farbe. Am stärksten fällt das im Dunkeln auf: Das Schwarz
des Bildschirms (für die Kamera nie ganz schwarz) wird als dunkles Grau gelesen. Deshalb:

- **Das Profil merkt sich seine Einstellung** (Belichtung, analoge Verstärkung, Weißabgleich-Gains der Kamera, bei der Webcam
  Verstärkung und Farbtemperatur). Weichen sie später ab (mehr als etwa 15 % Empfindlichkeit, 10 % bei den Gains), erscheint oben
  **„Farbprofil passt nicht zur Kamera-Einstellung“** (die Meldung sagt, was sich geändert hat), im Abschnitt des Profils steht ein
  Hinweis, und in Home Assistant gibt es den Sensor **„Farbprofil passt nicht“** (Diagnose). Belichtung und analoge Verstärkung
  werden zusammengezählt: halbe Belichtung bei doppelter Verstärkung ist dieselbe Empfindlichkeit. Auch ein erneuter
  Kamera-Weißabgleich nach der Farbkalibrierung wird gemeldet.
- **Ältere Profile** (vor dieser Funktion) kennen ihre Einstellung nicht. Dann steht „unbekannt“. Unter „Farben“ lässt sich die
  Belichtung eintragen, bei der das Profil entstand (z. B. 1429 µs für 1/700 s); dabei wird angenommen, dass die analoge
  Verstärkung dieselbe war wie jetzt. Nach der nächsten Farbkalibrierung ist sie gespeichert.
- **Schwarzwert vor dem Farbprofil abziehen** (Standard an): Was die Kamera **jetzt** von einem schwarzen Bildschirm sieht
  („Schwarzwert messen“), und zwar über das Schwarz hinaus, mit dem das Profil gebaut wurde, wird **vor** dem Profil abgezogen. Bisher
  wurde der Schwarzwert mit einem Profil nicht benutzt. Ein Beispiel aus der Praxis: Der gemessene Schwarzwert war Grün 1,5, beim
  Profil war er 0. Die Grau-Kennlinie macht aus roher Grün 1,5 den TV-Wert 14, mit der Farbverstärkung 3 wurden daraus 43: der
  grünliche Boden in den dunklen Bildteilen. Mit dem Abzug ist er weg. Wurde der Schwarzwert unter denselben Bedingungen wie das Profil
  gemessen, ändert sich nichts. Nach einer Änderung der Belichtung also „Schwarzwert messen“ wiederholen.
- **Belichtungsunterschied ausgleichen** (Standard aus, Näherung): Rechnet die Rohwerte auf die Belichtung des Profils um
  (Faktor (Belichtung des Profils ÷ jetzige)^(1/2,2), die Kamera-Kennlinie wird als Gamma 2,2 angenommen), sodass das Profil trotz anderer
  Belichtung weiter passt. Das ist nur eine Näherung und **hilft nicht gegen überstrahlte Farben**: was die Kamera abgeschnitten hat, fehlt. Genauer ist es, bei der Belichtung neu
  zu kalibrieren, mit der man fährt.

### Farben automatisch kalibrieren

Der einfache Weiß-/Schwarzabgleich stellt nur zwei Punkte ein. Bei Pastelltönen und
Hauttönen, auf die das Auge besonders achtet, liegt eine Kamera damit oft daneben:
Sie mischt Farben (ein Rot enthält etwas Grün), staucht die Mitteltöne und hat andere
Farbprimärwerte als der TV. **„Farben automatisch kalibrieren (per adb)“** misst das aus:

1. Der Pi zeigt per adb nacheinander **60 einfarbige Referenzfarben** auf dem TV:
   - 13 Graustufen von Schwarz bis Weiß, im Dunkeln dicht (8, 16, 24, 32), weil dort Schwarzwert, Rauschen und das durchscheinende
     Licht der Hintergrundbeleuchtung entscheiden, wie eine dunkle Szene aussieht
   - die 6 Grund- und Mischfarben (Rot, Grün, Blau, Cyan, Magenta, Gelb)
   - 4 dunkle bzw. kräftige Farben (Dunkelrot, Dunkelgrün, Dunkelblau, Orange)
   - 2 Naturfarben (Himmelblau, Blattgrün)
   - **6 Pastelltöne** (Rosa, Hellblau, Mint, Flieder, Pfirsich, Gelb)
   - **7 Hauttöne** von sehr hell bis sehr dunkel
   - **8 dunkle Farben für dunkle Szenen** („Nacht“: drei Glut-Töne von hellem bis dunklem Orange wie bei Feuer, dunkles Braun,
     tiefes Rot, Nachtblau, Waldgrün, dunkles Violett). Sie sind höher gewichtet, denn das dunkle Ende ist die schwächste Stelle
     des Profils: Filme zeigen solche Farben die meiste Zeit, die helleren Referenzfarben messen sie aber kaum.
   - **14 Gelbtöne** (Zitronen-, Sonnen- und Maisgelb, Bernstein, Gold, Ocker, Oliv, Gelbgrün, Creme, Kerzenlicht, Strohgelb, Sand, Dunkelgelb, Goldbraun),
     höher gewichtet: Bei Gelb fällt eine Abweichung besonders auf.
2. Die Kamera misst jede Farbe (Mittelwert aus mehreren Bildern). Das dauert etwa 2 Minuten.
3. Aus den Paaren „gesendet / gemessen“ entsteht eine **Umrechnung**: eine Kennlinie je
   Farbkanal (aus den Graustufen) und eine 3×3-Farbmatrix (aus allen Farben, Haut- und
   Pastelltöne stärker gewichtet). Sie rechnet „was die Kamera sieht“ in „was der TV
   gesendet hat“ um. Zum Schluss wird noch einmal Weiß gemessen, um zu prüfen, dass
   sich währenddessen die Helligkeit nicht verändert hat.

**Wie gut es ist, steht in der Weboberfläche:** Dort erscheint die Tabelle aller
Farben mit Farbfeldern (gesendet / Kamera roh / korrigiert) und dem Farbabstand **ΔE**
vorher und nachher (unter 3 ist kaum sichtbar, unter 6 gut). Die Gruppe **„Nacht“** zeigt, wie gut das dunkle Ende gelungen ist
(in der Zusammenfassung als „dunkle Szenen“). In einer simulierten Kamera ist das Profil mit den neuen Farben nicht besser als vorher,
weil die Simulation genau dem Modell des Profils folgt; ob es bei einer echten Kamera hilft, zeigt dieser Wert. „Nachher“ ist ein ehrlicher
Wert: Jede Farbe wird einmal weggelassen, das Profil wird aus den übrigen berechnet und
muss die weggelassene vorhersagen. So fällt ein Profil auf, das nur die Messfarben
auswendig gelernt hat. Bringt das Profil keinen spürbaren Gewinn (weniger als 10 % weniger
Fehler), wird es nicht übernommen.

Nach der Kalibrierung setzt AmbiCam die **Sättigung auf 1,0** (vorher 1,25). Die
Anhebung gleicht eine verwaschene Kamera aus, das erledigt das Profil jetzt genauer.
Wer die Farben kräftiger möchte, kann sie wieder erhöhen. Mit **„Farbprofil verwenden“**
lässt sich das Profil ausschalten, **„Farbprofil löschen“** entfernt es. Dann gilt
wieder der einfache Weiß-/Schwarzabgleich.

**Sicherungen mit Datum und Uhrzeit:** Bevor die Kalibrierung ersetzt wird (neues Farbprofil, Profil gelöscht, Ecken, Schwarz-/Weißabgleich),
hebt AmbiCam den bisherigen Stand auf, im Ordner `config.backups/` neben den Einstellungen (auf dem Pi
`/var/lib/ambicam/config.backups/`, Dateinamen wie `2026-12-15_22-41-07.json`). Ein ersetztes Farbprofil wird immer gesichert, kleinere Änderungen
(zum Beispiel verschobene Ecken) nur, wenn die letzte Sicherung älter als 10 Minuten ist. Es bleiben die letzten 60. Auf der Seite listet
der Abschnitt **„Sicherungen der Kalibrierung“** sie mit Zeitpunkt, Anlass, Fehler des Profils (ΔE) und der damaligen Kamera-Einstellung. **„Wiederherstellen“** bringt
das Profil samt Kamera-Einstellungen von damals zurück (Belichtung, analoge Verstärkung, Sensor-HDR, bei der USB-Kamera deren Werte). Der Stand,
der dabei ersetzt wird, wird selbst gesichert, ein Versehen lässt sich also rückgängig machen. Nicht gesichert wird, was nur Einstellungen
sind (Regler für Helligkeit, Sättigung und so weiter): sie stehen in `config.json`. Die Belichtungs-Optimierung ändert nur die Kamera-Einstellung und hat ihren eigenen Knopf
„Vorherige Werte wiederherstellen“.

Voraussetzungen und Hinweise:
- **Ecken zuerst:** Die Ecken werden dabei gleich mit eingemessen (Weiß/Schwarz-Bild).
- **TV-Bildmodus festlegen:** Am TV einen festen Bildmodus wählen (Film/Filmmaker oder Standard, nicht Dynamisch, Lebhaft oder KI) und den
  **Helligkeitssensor**, die **KI-Bildqualität**, den **dynamischen Kontrast**, Local Dimming und die HDR-Verbesserung ausschalten. Sonst ändert der
  TV die Helligkeit während der Messung. Das Profil gilt für den eingestellten Modus.
  **Das ist keine Kleinigkeit:** Am TCL Q7C hellte die Bildverarbeitung dunkle Vollbild-Referenzfarben sichtbar auf, obwohl die Test-App genau die gesendeten
  Werte malt (der adb-Screenshot stimmt Pixel für Pixel mit der gesendeten Farbe überein, z. B. „Rot tief“ = 72/10/10). Nach dem Umstellen am TV fiel das
  Rot, das die Kamera für „Rot tief“ maß, von 229 auf 131 (bei gleicher Kamera-Einstellung). Ein einfarbiges dunkles Vollbild löst bei vielen TVs eine andere
  Regelung aus als ein echter Film mit gemischtem Bildinhalt; mit der Dynamik des TV gemessen sind die dunklen Referenzfarben verfälscht.
- **Kamera nicht mehr verstellen:** Belichtung, Verstärkung, Weißabgleich und Fokus
  müssen so bleiben wie bei der Kalibrierung. Danach neu kalibrieren, wenn sich daran
  etwas ändert.
- **Dunkler Raum:** Möglichst bei Dämmerlicht kalibrieren, wie später beim Fernsehen. Licht im
  Raum spiegelt sich im Bildschirm und fließt in die Messung ein.
- **Grenzen:** Gemessen werden einfarbige Vollbilder. Ein Fernseher kann bei kleinen hellen
  Flächen (z. B. Sterne am Nachthimmel) anders aussehen als bei einem komplett weißen
  Bild. Und das Profil bezieht sich auf die Farben, die der TV *sendet*, nicht darauf,
  wie die LED-Streifen sie wiedergeben.
- Der Knopf hängt auch in Home Assistant („Farben automatisch kalibrieren“).

### Belichtung und Verstärkung optimieren (Knopf)

**„Belichtung & Verstärkung optimieren (per adb)“** sucht die Einstellungen, bei denen die Kamera ihren
Bereich am besten nutzt. Das passiert nur auf Knopfdruck, nie von selbst, und die Vorgabewerte bleiben
unverändert. Voraussetzung: Bildschirmecken gesetzt und TV-Adresse für adb eingetragen. Dauer: etwa eine Minute.

Was der Pi dabei tut:
1. Er zeigt Schwarz und Weiß und sucht zuerst die **Belichtungszeit**: Das Weiß soll auf einen Zielwert
   kommen, ohne dass ein Farbkanal in die Sättigung läuft. Längere Belichtung ist besser als mehr
   Verstärkung (weniger Rauschen). Unterhalb von 1/120 s sind alle Zeiten erlaubt, darüber nur ganze
   Vielfache (gegen Streifen), und nie länger als ein Kamerabild.
2. Reicht die Belichtung allein nicht (der TV ist für die Kamera zu dunkel, oder die Stufen über 1/120 s
   sind zu grob), erhöht er die **Verstärkung**, bis der Zielwert erreicht ist.
3. Er probiert **drei Zielwerte** für Weiß (190, 210, 230 von 255). Bei jedem zeigt er die sechs
   **Pastelltöne** und misst das **Pastell-Verhältnis**: wie weit die Farbkanäle der Pastelle in der Kamera
   auseinanderliegen, geteilt durch das, was der TV gesendet hat. 1,0 ist ideal, unter etwa 0,75 sieht die
   Kamera Pastelle blass.
4. Gewinner ist der **niedrigste** Zielwert, dessen Pastell-Verhältnis höchstens 0,03 hinter dem besten
   liegt. Ein niedrigeres Weiß lässt mehr Platz für HDR-Spitzlichter. Die Kamera-Einstellungen werden
   gesetzt, und alle drei Kandidaten stehen mit Belichtung, Verstärkung und Verhältnis in der Tabelle.
   **„Vorherige Werte wiederherstellen“** macht alles rückgängig.

Zu den Pastelltönen muss man ehrlich sein: Belichtung und Verstärkung bestimmen nur, wie viel Spielraum
die Kamera hat und ob etwas überstrahlt. Wie blass die Kamera Pastelle *sieht*, hängt vor allem von
ihrer eigenen Farbverarbeitung, vom Raumlicht (Spiegelungen) und von den Bildeinstellungen des TV ab.
Die Auswahl der Zielwerte nimmt deshalb nur mit, was sich durch die Einstellung beeinflussen lässt, und
meldet das Pastell-Verhältnis, damit man sieht, wo man steht. Die gezielte Korrektur der Pastelltöne ist
Sache des Farbprofils („Farben automatisch kalibrieren“, Pastelle zählen dort 1,5-fach). **Nach dem
Optimieren das Farbprofil neu erstellen:** Das alte passt nicht mehr genau, die Anzeige weist darauf hin.

**„Pastelltöne prüfen (per adb)“** misst nur: Es zeigt die sechs Pastelle und meldet das Verhältnis
mit einer Einschätzung. Es ändert keine Einstellung. Ist das Bild überstrahlt, sagt es das (dann
sagt das Verhältnis nichts aus).

Meldet die Optimierung, dass das Bild selbst bei kürzester Belichtung und kleinster Verstärkung
überstrahlt ist, ist der TV für die Kamera zu hell: Helligkeit des TV für die Kalibrierung senken oder
einen Graufilter vor das Objektiv setzen.

### Die Verstärkung (ohne Sensor-HDR)

Die Kamera-Einstellung besteht aus Belichtungszeit **und** analoger Verstärkung. Für die Helligkeit zählt das Produkt aus beiden (die Prüfung
„Farbprofil passt nicht“ rechnet auch so). Auf der Seite gibt es für die Belichtung eine Liste mit festen Stufen, die Verstärkung ist das feinere Mittel.

An der echten Camera Module 3 (2026-12-15, HDR aus, 1/1000 s, jeweils neu kalibriert):

| Verstärkung | Fehler ΔE | roh: Weiß | roh: Rot | roh: Grau 32 | roh: Grau 16 |
|---|---|---|---|---|---|
| 1,12 | 3,47 | 157 | 177 | 8 | 1,5 |
| 1,25 | 3,47 | – | – | – | – |
| 1,5 | 3,49 | – | – | – | – |
| 1,75 | **3,42** | (etwa 192) | – | – | – |
| 2,0 | 3,51 | 205 | 220 | 16 | 3,3 |

- **Der Fehler hängt kaum von der Verstärkung ab** (3,42 bis 3,51 liegt im Rauschen der Messung). Sie ändert das **Signal im Dunkeln**: Bei 2,0 steht
  doppelt so viel Signal bei „Grau 32“ und „Grau 16“ wie bei 1,12, eine Kamerastufe entspricht dort etwa 5 statt 10 gesendeten Stufen. Das hilft bei
  dunklen Szenen mit feinen Abstufungen. Der mittlere Fehler zeigt es kaum, weil er Mittelwerte ganzer Flächen misst.
- **Die Reserve nach oben schrumpft:** Weiß misst bei 2,0 schon 205 und Rot 220. Der Richtwert für einen HDR-TV ist Weiß bei 180–220 von 255, damit
  helle Spitzlichter nicht abschneiden. Bei 1,5 liegt Weiß etwa bei 180, bei 1,75 bei 192 (aus den Messwerten interpoliert, nicht gemessen).
- **Empfehlung (ohne HDR, 1/1000 s): Verstärkung 1,5 bis 1,75.** Bei vielen hellen HDR-Szenen 1,5, bei überwiegend dunklen Inhalten bis 2,0.
- **Die Sicherungen helfen beim Vergleichen:** Jede Kalibrierung wird mit ihrer Kamera-Einstellung aufgehoben („Sicherungen der Kalibrierung“). Wiederherstellen
  setzt Profil, Belichtung, Verstärkung und den Haken Sensor-HDR gemeinsam zurück, ganz ohne neue Messung.
- **Was die Verstärkung nicht behebt:** In allen Messreihen waren dieselben Farben am schwächsten: „Rot“ (ΔE etwa 10), „Pastell Mint“ (8,6 bis 8,8),
  „Himmelblau“ und „Haut mittel“ (7 bis 9), „Orange“ (7,4 bis 8), „Blattgrün“ und „Violett dunkel“ (6 bis 7). Ein reicheres Farbmodell (quadratische Terme
  zusätzlich zu Kurven und Matrix) war an denselben Messungen **schlechter** (ΔE 3,95 bis 4,50 statt 3,51, Auslassungsprobe), weil 46 Farben dafür nicht reichen. Das
  jetzige Modell ist also richtig dimensioniert, der Rest liegt bei den satten Randfarben.

### LEDs kalibrieren (Korrektur der LED-Farben)

Das Farbprofil sorgt dafür, dass die Kamera den **TV** richtig sieht. Was der **LED-Streifen** an der Wand daraus macht, ist eine zweite Frage: Sein Weiß ist meist
getönt, seine drei Farben sind nicht die des TV, die Helligkeit folgt dem Wert nicht linear, und die Wand färbt das Licht noch einmal. Die Kamera sieht neben dem TV auch die
**Wand um den TV**, die von den LEDs beleuchtet wird. Damit lässt sich der Streifen genauso einmessen wie der TV:

**Knopf „LEDs kalibrieren (per adb)“** (Weboberfläche, und in Home Assistant der Knopf **LEDs kalibrieren** unter „Konfiguration“). **Voraussetzungen:** festgelegte Ecken, ein Farbprofil
(„Farben automatisch kalibrieren“: die Kamera muss Farben richtig sehen), die WLED-Adresse und möglichst die TV-Adresse (adb, damit der TV auf Schwarz gestellt wird). Das Raumlicht sollte gedämpft und
gleichmäßig sein (ein Wandbild im Dunkeln misst genauer), die Helligkeit in WLED so, wie du sie später verwendest. Die Messung dauert geschätzt 4 bis 6 Minuten.

1. Der TV zeigt Vollbild **Schwarz** (er wird danach in den vorherigen Zustand zurückgestellt, wie bei der Farbkalibrierung). Ohne TV-Adresse muss er in dieser Zeit schwarz oder aus sein.
2. Alle LEDs aus (Bild als Grundlage), dann alle weiß. Daraus wird die **beleuchtete Wandfläche** bestimmt (rund um den TV, ohne den TV selbst) und eine **Belichtung** gesucht, bei der das Wandlicht
   hell genug und nicht abgeschnitten ist (längere Belichtung, wenn das Wandlicht schwach ist; die Belichtung der Einstellungen bleibt unverändert).
3. Die 60 Referenzfarben der Farbkalibrierung gehen nacheinander auf **alle** LEDs. Zu jeder misst die Kamera das Licht, das **dazukommt** (das Bild mit den LEDs aus wird abgezogen, Raumlicht und TV fallen
   damit heraus) und rechnet es mit dem Farbprofil in die Farbe um, die ein TV zeigen müsste, damit es gleich aussieht.
4. Aus den Messwerten wird ein einfaches Modell des Streifens angepasst: **eine Kennlinie je LED-Farbe** (Gamma, und bis zu welchem kleinen Wert der Kanal dunkel bleibt) und **eine 3×3-Matrix** (wie die Wand die drei LED-Farben zeigt).
   LED-Licht addiert sich, daher reicht das. Sehr dunkle Farben, die die Kamera nur mit wenigen Stufen misst, bleiben beim Anpassen draußen (die Kurve läuft durch sie hindurch).
5. Die **Umkehrung** davon ist die Korrektur: Für jede gewünschte Farbe wird der Wert berechnet, den der Streifen bekommen muss, damit die Wand sie zeigt. **Weiß wird neutral:** Der stärkste LED-Kanal läuft voll, die anderen
   so weit gedrosselt, wie es für ein Weiß ohne Farbstich nötig ist. Das **kostet Helligkeit** (der Bericht nennt den Wert, bei einem stark bläulichen Streifen ist es viel); mit dem Regler „Helligkeit“ in Home Assistant lässt sich das ausgleichen.
   Dunkle LED-Farben (bis 96) werden mit bis zu 8-facher Belichtung gemessen, sonst sieht die Kamera sie kaum.
6. **Direkter Vergleich von TV und Wand** (nur mit TV-Adresse): Der TV zeigt nacheinander die Gelbtöne, die der Streifen erreichen kann, dazu Weiß, Grau und zwei Hauttöne, und die LEDs zeigen dieselbe Farbe.
   Die Kamera misst den Bildschirm und die Wand (das Licht des TV auf der Wand wird vorher gemessen und abgezogen), und AmbiCam ändert die LEDs in zwei Schritten, bis die Wand zum Bildschirm passt.
   Ein zweiter Durchgang prüft das Ergebnis. Nur wenn es mindestens 5 % besser ist, wird es als Feinabgleich rund um diese Farben übernommen.
7. **Prüfmessung:** 21 Farben (Grautöne, Grundfarben, Pastell, Haut, Glut, Gelbtöne) werden **mit** der Korrektur gesendet und noch einmal gemessen. Nur wenn diese Farben dann tatsächlich besser sind (Farbabweichung ohne die Helligkeit höchstens 90 % von vorher),
   wird die Korrektur übernommen. Sonst bleibt alles, wie es war, und der Bericht sagt „Kein Gewinn“.

- **Ergebnis:** Der Bericht zeigt die Farbabweichung der Prüffarben **vorher und nachher** (ΔE ohne Helligkeit, unter 3 kaum sichtbar), das Gamma, wie das Weiß des Streifens aussah (Rot/Grün/Blau in Prozent der stärksten Farbe)
  und eine Tabelle der Prüffarben (gewünscht, ohne Korrektur, mit Korrektur). Farben, die **kräftiger sind als die drei LED-Farben** (reines Rot, Grün, Blau, oft Gelb), kann der Streifen nicht zeigen, ohne dass eine LED „negativ“
  leuchtet: Sie werden so nah wie möglich angenähert und zählen nicht in die Bewertung.
- **Dunkle und mittlere Töne bleiben hell:** Die Korrektur stellt den Farbton richtig, senkt Grautöne aber nicht ab: Der stärkste LED-Kanal bekommt für Grau 64 weiterhin 64. Ohne diese Anhebung bekäme ein Streifen
  mit flacher Kennlinie (Gamma unter 2,2) nur 23 und wäre in dunklen Szenen fast aus. Sie wirkt auch mit einer schon gespeicherten Korrektur, ohne neue Messung.
- **Wo sie wirkt:** ganz am Ende der Kette, vor der Helligkeit: Farbprofil, Farbverstärkung, Sättigung, Vibrance, Farbtemperatur und Farbton, Weichzeichnung, Glättung, **LED-Korrektur**, Helligkeit. Die Live-Regler
  (Farbtemperatur und Farbton) verschieben also die Farbe, die gewünscht wird, und die Korrektur sorgt dafür, dass der Streifen sie auch so zeigt.
- **Vergleichen:** In Home Assistant gibt es unter „Steuerung“ den Schalter **LED-Korrektur** (an/aus, wirkt sofort), in der Weboberfläche den Haken „LED-Korrektur verwenden“. **„LED-Korrektur löschen“** entfernt sie.
  Sie liegt in der Kalibrierdatei und wird mit den **Sicherungen der Kalibrierung** aufgehoben und wiederhergestellt.
- **Neu einmessen**, wenn sich etwas an WLED ändert (Helligkeit, Gamma-Einstellung, Farbreihenfolge), der Streifen getauscht wird oder die Wand eine andere Farbe bekommt.
- **Grenzen:** Gemessen wird die **Wandfläche um den TV als Ganzes** und für alle LEDs gleich. Unterschiede zwischen den Seiten (eine Seite mit anderem Wandabstand oder von einem Möbel verdeckt) werden nicht ausgeglichen.
  Die Umrechnung der Kamerawerte bei längerer Belichtung nimmt eine lineare Kamera an (wie die Belichtungs-Ausgleich-Näherung). Bei sehr schwachem Wandlicht warnt der Bericht.
- **Stand:** In der Simulation (ein bläulicher, nichtlinearer Streifen an einer Wand, mit Kamerarauschen) macht die Korrektur das Weiß neutral und senkt die Farbabweichung der erreichbaren Prüffarben von etwa 15 auf unter 3. **An einem echten Streifen und
  einer echten Kamera ist sie noch nicht probiert**; ob die Wandfläche bei dir genug Licht bekommt und wie genau die Umrechnung ist, zeigt erst die erste Messung (siehe die Zahlen im Bericht und die Warnungen).

### Farben nach Auge abgleichen

Die Kamera sieht LED-Licht anders als das Auge, weil LEDs nur in schmalen Farbbereichen leuchten. Passt die Wand für die Kamera zum Bildschirm, kann sie für dich trotzdem zu orange sein.
Mehr Messen hilft dagegen nicht, der Knopf **„Farben nach Auge abgleichen (per adb)“** schon. Voraussetzungen: „LEDs kalibrieren“ ist gelaufen, WLED- und TV-Adresse sind eingetragen.

1. Der TV zeigt Gold, die LEDs zeigen dieselbe Farbe. Vom Sofa aus mit dem Handy oder Laptop die Regler **Orange ↔ Grünlich** und **Gelblicher ↔ Bläulicher** verschieben, bis der Farbton der Wand passt.
2. Dasselbe für Bernstein, Kerzenlicht, „Haut mittel“, Weiß, Creme und die Pastelltöne Hellblau, Rosa und Flieder (Farbe anklicken), dann **„Speichern und beenden“**. „Verwerfen“ oder 15 Minuten ohne Änderung lassen alles, wie es war.

Der Abgleich wirkt auf diese Farben und ähnliche, in jeder Helligkeit; kräftiges Blau, Grün und Rot bleiben unverändert. Eine Farbe, die du noch nie eingestellt hast, beginnt mit dem Wert, den sie von ihren Nachbarn bekommt. Er liegt in der LED-Korrektur (und damit in den Sicherungen) und bleibt bei einer
neuen LED-Kalibrierung erhalten. Zum Entfernen alle Regler auf 0 stellen und speichern.

### Farben am TV ansehen (Klick auf eine Zeile)

In der Tabelle des Farbprofils und in der Pastell-Tabelle zeigt ein **Klick auf eine Zeile** die Farbe am TV
(per adb, mit der eingetragenen TV-Adresse; der TV wird bei Bedarf eingeschaltet). So lässt sich ein
Pastellton oder Hautton mit bloßem Auge neben die LEDs halten. Die Farbe bleibt stehen, bis du eine
andere anklickst. **„Testfarbe am TV beenden“** zeigt wieder den Startbildschirm. Die Verbindung wird fünf
Minuten lang wiederverwendet, damit das Durchklicken flott geht.

### Ecken automatisch erkennen

**„Ecken automatisch erkennen“** braucht die **TV-Adresse** (adb) unter „Ein-Knopf-Einmessen“: Die Erkennung
beruht auf einem **vollflächig weißen Bild** am TV. Ohne Adresse läuft sie nicht und meldet
„TV-Adresse (adb) fehlt“ (die Ecken lassen sich dann von Hand anklicken).

Der Pi lässt den TV **100 % Weiß** zeigen
und belichtet die Kamera **kurz** (Standard 500 µs = 1/2000 s). Der Raum wird dabei fast schwarz,
nur das Panel leuchtet. Die helle 16:9-Fläche ist der Bildschirm, unabhängig von Raumlicht, Wandfarbe
und Möbeln. Damit nichts Falsches durchgeht, muss die Fläche

- ungefähr 16:9 sein und rechte Winkel haben,
- sich um mindestens 40 Graustufen von ihrer Umgebung abheben,
- selbst deutlich hell sein (mindestens 60 von 255).

Zeigt sich der Bildschirm so nicht klar, probiert AmbiCam nacheinander längere Zeiten
(¼×, 1×, 4× und 16× des Werts „Kürzeste Belichtung für TV zeigt Weiß“, höchstens etwa das
Vierfache der normalen Belichtung) und nimmt die **kürzeste, die funktioniert**: Das hat am wenigsten
Raumlicht und am wenigsten Überstrahlung am Rand. Danach ist die Belichtung wieder wie vorher, der TV
geht zurück auf den Startbildschirm (und in den Standby, wenn er vorher aus war), und die LEDs behalten
währenddessen ihre Farben. Die Meldung nennt die benutzte Zeit: „TV zeigt Weiß, kurze Belichtung 1/2000 s“.
Zeigt sich nach ein paar Wochen, dass 1/2000 s bei deinem Panel zu dunkel oder zu hell ist, stell den
Wert unter „Kamera“ um.

Klappt das nicht (adb nicht erreichbar, App auf dem TV fehlt, Fläche nicht gefunden), sucht AmbiCam
ersatzweise den Bildschirm, wie er gerade aussieht (heller Bildschirm, oder TV aus vor heller Wand), und
die Meldung sagt, warum das Testbild nicht geholfen hat. Das ist nur dieser Rückfall; ganz ohne TV-Adresse
gibt es ihn nicht.

**Belichtungsfaktor (nur für den Rückfall ohne weißes Testbild):** Die Belichtung ist für einen hellen HDR-TV kurz eingestellt. Ist der TV aus und der
Raum dämmrig, sieht die Kamera dann auch die Wand fast schwarz, und der TV hebt sich nicht ab. Deshalb
versucht die Erkennung es zuerst mit der normalen Belichtung. Findet sie nichts, **verlängert sie die
Belichtung vorübergehend** um den Faktor „Belichtungsfaktor für die Ecken-Erkennung“ (Standard 16, höchstens
auf 1/4 s), erkennt noch einmal und stellt die Belichtung danach wieder zurück. Die Meldung sagt dann
„TV aus, mit verlängerter Belichtung“. Solange das läuft (etwa 2–3 Sekunden), halten die LEDs ihre
letzten Farben. Mit Faktor 1 wird nie verlängert. Der Faktor gilt nur für die Ecken-Erkennung, nicht für
das Einmessen und nicht für den Normalbetrieb. Die Pi-Kamera dehnt dafür die Bilddauer, die USB-Kamera
darf kurz langsamer werden (dynamische Bildrate), sonst begrenzen beide die Belichtung auf ein Bild.

### Warnung „Kamera verschoben“

Alle 30 Sekunden prüft AmbiCam, ob der TV noch dort ist, wo die gespeicherten Ecken
liegen. Das geht, solange der TV aus und der Raum hell ist (mit der normalen Belichtung; die
verlängerte gibt es hier absichtlich nicht, damit die Kamera nicht alle 30 Sekunden umgestellt wird). Weichen die Ecken zweimal
hintereinander um mehr als 2 % der TV-Breite ab, erscheinen „Kamera verschoben?“ in der
Weboberfläche und „Kamera verschoben“ in Home Assistant. Dann einfach neu einmessen.
Während einer Messung wird nicht geprüft. Leuchten die LEDs deutlich, zählt eine Abweichung nicht, weil ihr Licht an der Wand den
erkannten Rand verschiebt; passt der Rand trotzdem, verschwindet die Meldung. Neu gesetzte oder bestätigte Ecken löschen sie ebenfalls.
Abschalten lässt sich die Prüfung unter **Ein-Knopf-Einmessen und Überwachung**.

### Von Hand

Die Testbilder zeigt die Test-App auf dem TV. Sie hat kein eigenes Menü und erscheint nicht im Launcher; man startet sie per adb:
`adb shell am start -n dev.ambilight.probe/.PatternActivity --ei pattern 0`
(0 = Weiß, 1 = Schwarz, 2 = farbige Ränder; mit ◀ ▶ der Fernbedienung wechselt man, „Zurück“ beendet). Eine einzelne Farbe zeigt
`--ei color 16744448` (die Zahl ist `R·65536 + G·256 + B`, hier Orange 255/128/0).
Als Fenster über der laufenden App (80 % deckend, nur zum Finden des Bildschirms): `adb shell am start-foreground-service -n dev.ambilight.probe/.OverlayService --ei pattern 0`,
entfernen mit `--ez hide true`.

1. **LEDs:** wie oben.
2. **Bildschirmecken:** **„Ecken automatisch erkennen“**, oder die vier Ecken anklicken,
   auf **„Zoom auf Bildschirm“** gehen, die Punkte genau auf die Ecken ziehen und
   **„Ecken übernehmen“** drücken.
3. **Belichtung:** Bei weißem Testbild soll das entzerrte Bild hell, aber nicht überstrahlt sein.
   Als Richtwert gilt Weiß bei **180–220 von 255**. Das lässt Platz für echte Spitzlichter, die ein
   HDR-TV deutlich heller zeigt als das weiße SDR-Testbild.
   - **Zu hell** (weiße Flächen ohne Zeichnung, typisch bei hellen HDR-TVs): zuerst die **Verstärkung**
     auf das Minimum, dann in „Belichtungszeit“ eine **kürzere Stufe** wählen (1/250, 1/500, 1/1000, 1/2000 s).
   - **Zu dunkel:** zuerst eine längere Stufe (1/60, 1/40, 1/30 s), dann mehr Verstärkung.
   - **Vorsicht bei Zeiten unter 1/120 s:** 1/120 s ist genau ein Bildwechsel des 120-Hz-Panels und
     vermeidet Streifen. Kürzere Zeiten sehen nur einen Teil davon. Ist die Hintergrundbeleuchtung des TV
     gepulst, kann das Kamerabild flackern oder Streifen zeigen. Bleibt es in der Weboberfläche ruhig,
     ist alles gut; sonst die nächstlängere Stufe nehmen und die Helligkeit des TV für die Kalibrierung
     senken. Ein Graufilter vor dem Objektiv wäre die Alternative.
   - Die Belichtungszeit darf nie länger sein als ein Kamerabild (60 Bilder/s: höchstens 1/60 s,
     30 Bilder/s: höchstens 1/30 s). Solche Stufen sind ausgegraut.
4. **Weißabgleich:** Bei weißem Bild zuerst **„Kamera-Weißabgleich“**, dann
   **„Weißabgleich messen“**.
5. **Schwarzwert:** Den TV **Schwarz** zeigen lassen und **„Schwarzwert messen“** drücken.
6. **Kontrolle:** Testbild **farbige Ränder**. Die LEDs müssen auf jeder Seite die
   Farbe des Bildrands zeigen.
7. **Feinschliff:** Helligkeit, Sättigung (1,2–1,4 wirkt meist natürlich) und Glättung
   nach Geschmack einstellen (siehe unten).

Abends mit gedimmtem Licht wird das Ergebnis am besten. Lampen oder Fenster, die sich
im Bildschirm spiegeln, verfälschen dunkle Szenen. Dagegen hilft eine etwas höhere
Schwarzschwelle.

## Glättung

Das Prinzip stammt aus HyperHDR. Jedes Kamerabild liefert nur neue **Zielfarben**. Ein
eigener Ausgabetakt (Standard 50 Hz) bewegt die LED-Farben dorthin und sendet sie an
WLED. Dadurch bleibt das Licht flüssig, auch wenn die Kamera einmal weniger Bilder
liefert, und alle Zeiten gelten unabhängig von der Bildrate der Kamera.

| Verfahren | Verhalten | Einstellungen |
|---|---|---|
| **Feder** (Standard, wie HyperHDRs Voreinstellung) | Masse-Feder-Dämpfer je Farbkanal: weich und ohne Überschwingen | Federhärte 150, Dämpfung 26 |
| **Adaptiv** | Kleine Änderungen (meist Kamerarauschen) folgen langsam, große Sprünge wie Szenenwechsel sofort | Zeitkonstante, „Sofort folgen ab Sprung“ |
| **Exponentiell** | Gleichmäßige Verzögerung | Zeitkonstante (nach dieser Zeit sind 63 % erreicht) |
| **Aus** | Farben gehen ungeglättet hinaus | – |

Für alle Verfahren gilt:
- **Vorfilter** (0–0,95): mittelt zusätzlich die Zielfarben aufeinanderfolgender
  Kamerabilder.
- **Flackerschutz** (Standard 2 Stufen): Ein LED-Wert ändert sich während einer Bewegung
  erst, wenn er um mindestens so viele Stufen (von 255) abweicht. Damit verschwindet das
  leise Flimmern durch Kamerarauschen. Schwarz und das Endziel werden trotzdem exakt
  erreicht.
- **Immer senden:** Ausgeschaltet schickt AmbiCam nach dem Einschwingen nur noch ein
  Lebenszeichen pro Sekunde. Das genügt, damit WLED im Echtzeitmodus bleibt.

Liefert die Kamera 2 s lang keine Farben, hört AmbiCam auf zu senden, und WLED kehrt
zu seinem eigenen Effekt zurück.

## Dunkelton-Stabilisierung

In sehr dunklen Bildteilen liefert die Kamera nur wenige Zählwerte je Kanal, und der **Farbton** einer solchen Farbe ist größtenteils
Rauschen: ein paar Zählwerte zu viel im Blaukanal, und aus „dunklem Orange“ (Feuer in der Nacht) wird „dunkles Blau“.
Farbverstärkung, Sättigung und Vibrance machen dieses Rauschen noch größer. Der Farbton einer sehr dunklen LED ist also
unzuverlässig, ihre **Helligkeit** (dass dort etwas Dunkles ist) dagegen nicht. Der Regler **„Dunkelton-Stabilisierung“**
(0 bis 1, Standard 0 = aus; Weboberfläche unter „Farben“, Home Assistant unter „Steuerung“) nutzt genau das:

- **Farbton aus der Umgebung.** Eine dunkle LED übernimmt den Farbton ihrer helleren Nachbarn: ein breiter Bereich entlang des Streifens
  (der angrenzende Teil des Bildes, etwa 15 % der LED-Zahl als Breite), in dem helle Nachbarn mehr zählen als dunkle. Nur wo die
  **ganze Umgebung praktisch schwarz** ist, gilt stattdessen die **Farbstimmung des gesamten Bildes** (ebenfalls nach Helligkeit gewichtet
  und langsam nachgeführt). Die Streifenenden werden nicht zu einem Ring verbunden.
- **Langsam.** Je dunkler eine LED ist, desto langsamer ändert sie ihren Farbton (bis etwa 1,5 Sekunden), eine helle LED folgt sofort.
  Ein Szenenwechsel (starke Änderung der Helligkeit entlang des Streifens) setzt alles zurück.
- **Als „dunkel“ gilt der größte Kanal**, nicht die Helligkeit: Ein volles Blau (0, 0, 255) hat nur wenig Helligkeit, ist aber eine hell
  leuchtende LED und bleibt unberührt. Stärke 0 heißt: nichts ist dunkel, Stärke 1: bis zu einem größten Kanal von 120.

Was der Regler **nicht** tut, damit die gewollten Unterschiede zwischen den LEDs bleiben:

- Helle LEDs gehen **genau so** durch, wie sie ankamen (bis zum Bereich der dunklen Farben, davor weich ausblendend).
- Die **Helligkeit (Luma) jeder LED bleibt erhalten**, auch bei den dunklen. Es ändert sich nur der Farbton, nicht, wie hell sie ist.
- Stimmen die dunklen Nachbarn untereinander überein (ein dunkler blauer Nachthimmel), gilt ihr eigener Farbton: Das Gebiet behält seine Farbe.
- Sitzt eine dunkle LED unmittelbar neben einem hellen Gebiet, ist nicht zu unterscheiden, ob ihr Blau Rauschen oder echt ist; dann
  entscheidet der Regler: je höher, desto mehr bekommt sie den Farbton des hellen Nachbarn.

Er sitzt nach der Farbkorrektur und vor der Weichzeichnung. Zum Anfang etwa **0,5** probieren. Wenn ein dunkles Gebiet, das wirklich
bläulich sein soll, zu warm wird, den Wert senken. Hilft er nicht, liegt die Ursache woanders: zu starke Farbverstärkung (die ganz
oder teilweise durch mehr Belichtung ersetzt werden könnte), ein schwaches Farbprofil bei Orange und Dunkel (Farbkalibrierung wiederholen)
oder das Local Dimming des TV selbst.

## Helligkeitsverteilung oben und unten

Zusätzlich zur **Helligkeit** gibt es den Regler **„Helligkeitsverteilung“** (Weboberfläche unter „Farben“, Home Assistant
unter „Steuerung“). Er verteilt die Helligkeit zwischen den LEDs oben und unten, zum Beispiel wenn über dem TV Licht an
ist und die oberen LEDs heller scheinen müssen, damit der Verlauf harmonisch wirkt:

| Wert | Wirkung |
|---|---|
| **0** (Standard) | oben und unten gleich |
| **1** | 100 % oben, 0 % unten: die untere Reihe ist aus |
| **−1** | 100 % unten, 0 % oben: die obere Reihe ist aus |
| dazwischen | z. B. 0,5: oben volle Helligkeit, unten die Hälfte |

Der Regler hat **100 Stufen** (−1 bis 1 in Schritten von 0,02). Wie er rechnet:

- Die **obere Reihe** hat die Höhe 0, die **untere** die Höhe 1, die LEDs an den **Seiten** liegen dazwischen, und ihre
  Helligkeit ändert sich in einer geraden Linie von oben nach unten.
- Es wird nur die **gegenüberliegende Seite abgedunkelt**, nie etwas über die eingestellte Helligkeit hinaus aufgehellt. Bei
  positiven Werten verliert die untere Reihe Helligkeit, bei negativen die obere. Wer oben „mehr“ will, nimmt also einen
  positiven Wert und stellt die **Helligkeit** insgesamt etwas höher.
- Die Verteilung wirkt zuletzt (nach Farbkorrektur, Weichzeichnung und Glättung), zusammen mit der Helligkeit, direkt
  auf die LED-Werte. Die Farben bleiben, nur ihre Helligkeit ändert sich. Die „LED-Seiten prüfen“-Anzeige ist davon nicht betroffen.
- In Home Assistant werden Werte auf ganze Stufen gerundet und auf −1 bis 1 begrenzt.

## Einstellungen speichern

„Einstellungen speichern“ sendet nur die Felder, die du **auf dieser Seite geändert** hast. Alle anderen Felder übernehmen laufend den Stand
des Pi, auch nach einer Kalibrierung oder einer Änderung in Home Assistant. Die Seite muss dafür nicht neu geladen werden.

## Filmbalken-Erkennung

Bei Filmen im Breitbildformat (z. B. 21:9) mit schwarzen Balken oben und unten folgen die LEDs dem **sichtbaren Bild**
statt den Balken. Ein- und ausschalten lässt sich das mit „Filmbalken erkennen“ (auch in Home Assistant).
Wichtig ist, dass die Erkennung **nicht springt**: Ein falscher Wechsel fällt sofort auf, etwa wenn die LEDs
unten plötzlich hell werden und kurz darauf wieder dunkel. Deshalb entscheidet sie langsam und nach mehreren Regeln:

- **Nie nach einem einzelnen Bild.** Gerechnet wird mit den Helligkeitsprofilen der letzten Sekunden, und zwar mit dem
  **Median**. Etwas, das weniger als die Hälfte des Fensters dauert, kann eine Balkenkante nicht verschieben: Blitze,
  kurze dunkle Szenen, Szenenwechsel, ein kurzer Schnitt ohne Balken.
- **Ein Prozent-Wert statt des hellsten Pixels.** Eine Zeile zählt erst als Bild, wenn ein größerer Teil davon hell ist.
  Rauschen und einzelne helle Punkte in den Balken zählen nicht.
- **Beide Seiten müssen übereinstimmen.** Balken werden nur gesetzt oder entfernt, wenn oben **und** unten (bzw.
  links **und** rechts) gleich viel dafür spricht. **Untertitel** im unteren Balken oder ein dunkler oberer Bildteil sind
  einseitig und ändern nichts. Das war die häufigste Ursache für das Springen.
- **Nur eine Richtung.** Balken gibt es entweder oben/unten **oder** links/rechts, nie beides zugleich. Sprechen beide
  Richtungen dafür, gewinnt immer oben/unten. Balken links/rechts sind sehr unwahrscheinlich und brauchen deshalb
  **dreimal so lange** (mit 3 Sekunden Trägheit etwa 7,5 statt 2,5 Sekunden), bis sie gesetzt oder breiter werden.
  Entfernt werden sie genauso schnell wie die oben und unten.
- **Höchstens 21:9.** Breiter ist kein Filmformat. Ist das Schwarz oben und unten breiter, gehört der Rest zum Bild (eine dunkle Szene), und die
  Balken bleiben bei 21:9 stehen. Gerechnet wird mit 2,40:1, dem echten Format der „21:9“-Filme: je Balken höchstens 13 % der Bildhöhe.
- **Nur wirklich schwarze Balken.** Der dunkle Teil einer dunklen Szene wird nicht zum Balken.
- **Stabil und mit Sperre.** Eine Änderung muss danach noch ein Drittel der Trägheit lang gleich bleiben, Änderungen
  von weniger als zwei Zeilen werden ignoriert, und nach einer Änderung ist die Erkennung für die Dauer der Trägheit gesperrt.
- **Ganz dunkles Bild:** Der letzte Stand bleibt.

**Trägheit (Sekunden)** (Standard 3) ist der einzige Regler: die Länge des Zeitfensters. Mit 3 Sekunden dauert es nach einem Wechsel
(Film beginnt, Werbung beginnt) etwa 2,5 Sekunden, bis die Balken folgen. Größere Werte sind ruhiger, aber später. 0 entscheidet
nach wenigen Bildern. Sie steht in der Weboberfläche unter „Farben“ („Trägheit der Filmbalken-Erkennung“).

**Anzeige des erkannten Rands:** In der Weboberfläche zeigen **zwei gelbe waagerechte Linien** den erkannten oberen und
unteren Rand des Bildes. Sie liegen in der **LED-Übersicht**, und zwar über dem **heruntergerechneten Bild**, das die
Erkennung sieht und das **innerhalb des LED-Rings** gezeichnet wird (nicht mehr als eigenes Bild darunter). Ohne Balken liegen
sie am oberen und unteren Bildrand; bei einem 21:9-Film wandern sie nach innen, und die LEDs folgen dem Bereich dazwischen. Gibt es
Balken links und rechts, kommen dünne senkrechte Linien dazu.

Grenzen: Ein Film mit **ungleich breiten** Balken oben und unten wird nicht erkannt. Ein sehr dunkler Film, dessen Balken sich vom Bild kaum
unterscheiden, bleibt beim letzten Stand. Und zum Beginn eines Films dauert es einige Sekunden, bis die Balken gesetzt sind.

## Farbverstärkung, Sättigung und Vibrance

Drei Regler machen die Farben kräftiger. Sie wirken **nur in der Software** auf die erkannten Farben und
verstellen die Kamera nicht (Belichtung und Verstärkung der Kamera stehen unter „Kamera“).

- **Farbverstärkung** (Gain, Standard 1,0, Bereich 0,5 bis 4) ist ein einfacher Faktor auf die Farben. Sie hilft,
  wenn die Kamera den Bildschirm insgesamt dunkel und gedämpft sieht: 2,0 verdoppelt die Helligkeit der Farben.
  Was dadurch über das Maximum käme, wird **als Ganzes** zurückgenommen, damit der Farbton bleibt und nichts
  weiß ausbleicht (ein Orange wird nicht gelb oder weiß). Weiß und schon helle Farben sind am Maximum und
  gewinnen deshalb wenig, die mittleren und dunklen Farben gewinnen am meisten. Wer das gesamte Licht der LEDs
  heller will, nimmt dafür die **Helligkeit**. Die Farbverstärkung ändert dagegen das Verhältnis von dunklen zu
  hellen Farben.
- **Sättigung** (Standard 1,25, Bereich 0,5 bis 2,5) wirkt auf alle Farben gleich stark. Sie gleicht eine
  Kamera aus, die den Bildschirm etwas blass sieht. Mit einem Farbprofil sollte sie bei etwa 1,0 liegen.
- **Vibrance** (Standard 1,0 = aus, Bereich 0,5 bis 2,5) ist eine **gewichtete** Sättigung: Blasse Farben
  wie Pastelltöne ändern sich stark, schon kräftige Farben kaum und reine Farben gar nicht. Über 1 bekommen Pastelle
  mehr Farbe, ohne dass alles grell wird. Unter 1 verblassen zuerst die blassen Farben, kräftige bleiben.
  Graue und weiße Bereiche bleiben immer grau und weiß.

- **Verstärkung ab Helligkeit** (Standard 0 = überall gleich, Bereich 0 bis 100 in Schritten von 5) lässt die drei Regler **im
  Dunkeln ausblenden**. Ein einfacher Faktor wie 3,0 macht aus Rauschen in dunklen Bildteilen das Dreifache und hebt den Boden
  mit an, sodass „Schwarz“ als schwaches Olivgrün leuchtet. Mit dieser Grenze wirken Farbverstärkung, Sättigung und Vibrance
  **voll erst ab dieser Helligkeit** (gemessen am größten Kanal) und darunter immer schwächer, bis sie fast nichts mehr tun. Kräftige
  Farben bleiben kräftig, Dunkles bleibt dunkel, der Farbton bleibt erhalten, und von dunkel nach hell geht es ohne Sprung. Als
  Anfang eignen sich **40 bis 60**. Das ist die Antwort auf „es muss kräftig sein, weil das Licht erst über die Wand wirkt“, ohne
  dass der Rauschboden mitverstärkt wird. In Home Assistant steht der Regler unter „Steuerung“.

Die Reihenfolge ist: Farbprofil (falls vorhanden), Farbverstärkung, Sättigung, Vibrance, **Farbtemperatur und Farbton**. Danach folgen
die Weichzeichnung und die zeitliche Glättung. In Home Assistant stehen alle diese Regler unter „Steuerung“.
Vibrance schaut nur darauf, **wie kräftig** eine Farbe ist, nicht auf den Farbton: Mittelkräftige Töne
wie Haut ändern sich also auch, nur weniger als Pastelle. Wirkt Haut zu rot, die Vibrance senken oder die Sättigung reduzieren.

### Farbtemperatur und Farbton (live in Home Assistant)

Zwei Regler zum **Verstellen der Farbstimmung, während du schaust**. Sie stehen in Home Assistant unter **„Steuerung“** und wirken sofort, ohne
Speichern oder Neustart (jeder Schritt wird gleich in die laufende Farbkette übernommen):

| Regler | Bereich | Wirkung |
|---|---|---|
| **Farbtemperatur** (blau–gelb) | −1 bis +1 in 100 Stufen (0,02) | −1 = bläulich (kühl), 0 = unverändert, +1 = gelblich (warm) |
| **Farbton** (rot–grün) | −1 bis +1 in 100 Stufen (0,02) | −1 = rötlich, 0 = unverändert, +1 = grünlich |

- **Der Bereich ist einstellbar** (Standard **3**, von 0,5 bis 8): Er sagt, wie weit die Enden gehen. An den Enden ist ein Farbkanal **1,8 hoch Bereich** mal so stark wie der andere:
  Bereich 1 = 1,8 : 1 (schwach), **3 = 6 : 1 (Standard)**, 5 = 20 : 1 (fast eine einzige Farbe). Einstellen in der Weboberfläche (Feld „Bereich der beiden Regler“) oder in Home Assistant unter
  „Konfiguration“ (Zahl **Farbtemperatur und Farbton: Bereich**, in halben Schritten); beides wirkt sofort. Der erste Stand hatte den Bereich fest auf 1, das war zu wenig.
- **Die Enden sind saubere Farben:** Gelb hebt Rot und Grün und senkt Blau, Blau hebt Blau und senkt Rot und Grün, Grün hebt Grün und senkt Rot und Blau, Rot hebt Rot und senkt Grün und Blau.
  Ein Grau von 100 wird beim Bereich 3 zu etwa (106, 106, 18) gelb, (73, 73, 255) blau, (22, 131, 22) grün und (255, 48, 48) rot.
- **Die Helligkeit bleibt weitgehend:** Beide Regler verschieben die Farbe, die Verstärkungen der Farbkanäle sind so gewählt, dass ein Grau gleich hell bleibt (exakt, solange kein Kanal an
  255 stößt). Beim kühlen Ende (Blau) stößt bei hellem Bild ein Kanal schnell an 255, weil Blau kaum zur Helligkeit beiträgt: Dort werden helle Farben dann etwas dunkler.
- **Sie wirken ganz am Ende der Farbkette**, nach Farbprofil, Farbverstärkung, Sättigung und Vibrance, also auch auf Farben, die vorher grau gemacht wurden. Bei 0 und 0 ändert sich nichts, auch kein Rundungsfehler.
- **Sehr helle Farben:** Ein Kanal, der durch den Regler über 255 käme, wird auf 255 begrenzt (Weiß wird damit zum warmen oder kühlen Weiß, ohne dunkler zu werden).
- **Gespeichert** werden sie wie alle Einstellungen (`color_temperature` und `color_tint` in `config.json`), in der Weboberfläche stehen sie im Abschnitt der Farben als zwei Zahlenfelder. Das **Farbprofil bleibt unberührt**:
  Es sagt, wie die Kamera den TV sieht, die Regler sind dein Geschmack für die Wandfarbe. Eine neue Kalibrierung ändert sie nicht.
- **Nicht ausprobiert** habe ich, wie die Stärke an deiner Wand aussieht. Der Standard 3 ist die Antwort auf „der Bereich ist zu klein“ (der erste Stand mit Bereich 1 wirkte zu schwach); stell ihn nach deinem Eindruck ein.

## Der TV bleibt, wie er war (Eckenerkennung)

Für **„Ecken automatisch erkennen“** zeigt AmbiCam das weiße Testbild **als Fenster über der laufenden App**, nicht als eigene Seite.
Die App darunter behält den Fokus und merkt nichts: **Netflix, Prime Video und YouTube spielen weiter**, ein **Bildschirmschoner läuft weiter**,
und danach verschwindet das Fenster einfach wieder. Weder der Startbildschirm noch irgendeine App wird neu gestartet.

| Vorher | Während der Eckenerkennung | Nachher |
|---|---|---|
| eine App läuft (Netflix, Prime, YouTube, …) | weißes Fenster darüber, die App läuft darunter weiter | die App läuft unverändert weiter |
| Bildschirmschoner | weißes Fenster darüber, der Bildschirmschoner läuft weiter | der Bildschirmschoner läuft unverändert weiter |
| Startbildschirm | weißes Fenster darüber | Startbildschirm |
| Standby | wird aufgeweckt, weißes Fenster | wieder Standby |

**Am TCL gemessen** (Bildschirmschoner, Startbildschirm): Der Bildschirmschoner lief zehn Sekunden lang weiter und war danach unverändert da.
Mit Netflix und Prime Video ist das **noch nicht an einem laufenden Film geprüft**. Dass sie weiterlaufen, folgt aus dem Prinzip (die App behält den Fokus), die
Sichtbarkeit über geschütztem Video habe ich nicht gesehen.

Die Grenzen, an denen ich das ausprobiert habe:

- **Das Fenster ist nur zu 80 % deckend.** Android begrenzt die Deckkraft eines Fensters über einer fremden App, solange es nicht berührbar ist: Weiß wird 204 statt 255
  (gemessen). Darunter scheint also noch ein Fünftel des Bildes durch. Zum **Finden des hellen Bildschirms** reicht das völlig, denn der Raum ist dunkler als das Panel.
  Zum Messen von Schwarz, Weißabgleich und Farben **reicht es nicht**: Diese Messungen (Schwarzwert, Weißabgleich, Einmessen, Optimieren, Farben kalibrieren,
  Klick auf eine Farbzeile) benutzen deshalb weiter das **Vollbild** (siehe unten).
- **Ein voll deckendes Fenster habe ich verworfen.** Als berührbares Fenster wäre es zwar 100 % deckend (255 gemessen), aber auf dem TCL ging damit ein laufender Bildschirmschoner aus.
- **Das Fenster ist weder bedienbar noch fokussierbar.** Die Fernbedienung wirkt weiter auf die App darunter. Damit der TV auch dann nicht
  weiß bleibt, wenn der Pi mitten in der Messung ausfällt, **entfernt sich das Fenster nach einer Minute von selbst**; solange gemessen wird,
  frischt der Pi es alle 20 Sekunden auf.
- **Die Test-App auf dem TV muss die neue Version sein.** Sie enthält den Overlay-Dienst. Auf dem PC mit angeschlossenem TV: `.\gradlew.bat :probe:assembleDebug`, dann
  `adb install -r probe\build\outputs\apk\debug\probe-debug.apk`. Die Berechtigung „Über anderen Apps anzeigen“ erteilt AmbiCam beim ersten Mal selbst per adb.
- **Der Pi prüft das Fenster.** Beim ersten Mal wird kontrolliert, dass es wirklich da ist. Fehlt die Berechtigung, ist die Test-App zu alt oder erscheint
  das Fenster nicht, nimmt AmbiCam automatisch das **Vollbild** und schreibt den Grund ins Protokoll. Mit dem Haken
  „Eckenerkennung als Fenster über der laufenden App zeigen“ (Weboberfläche, Ein-Knopf-Einmessen) lässt sich das Fenster auch abschalten.
- Erscheint das Fenster auf einem TV nicht **über** geschütztem Video, sieht die Kamera das Video statt Weiß, und die Erkennung meldet „Weiße Fläche nicht gefunden“.
  Dann den Haken abschalten.

### Vollbild (alle anderen Messungen, und der Rückfall)

Als eigene Seite übernimmt das Testbild den ganzen Bildschirm, und die App darunter wird angehalten. Danach stellt AmbiCam so viel wie möglich wieder her:

| Vorher | Nachher (Vollbild) |
|---|---|
| Standby | wird kurz aufgeweckt, danach wieder Standby |
| Bildschirmschoner | **Startbildschirm.** Ein Bildschirmschoner lässt sich ohne Root nicht neu starten (`cmd dreams` meldet „Must be root“, der Android-Starter `Somnambulator` tut nichts). Er kommt nach der Leerlaufzeit von selbst wieder. Der TV geht aber **nicht** in den Standby |
| eine App | die App wird wieder nach vorn geholt. **YouTube spielt weiter. Netflix und Prime Video starten auf ihrer Startseite und spielen nicht weiter**, weil sie im Hintergrund die Wiedergabe beenden |
| Startbildschirm, System-Oberfläche oder die Testbild-App | Startbildschirm |

Die Testbild-App wird danach beendet, damit sie nicht in den zuletzt benutzten Apps stehen bleibt. Ein **HDMI-Eingang** oder Live-TV lässt sich so
nicht sicher wiederherstellen. Das Aufwecken dauert die eingestellte „Wartezeit nach dem Einschalten des TV“.
**Tipp:** Die Messungen mit Vollbild (Schwarzwert, Farben) sind Einrichtungsschritte. Am besten macht man sie einmal, wenn nichts Wichtiges läuft.

## Kamera ausschalten (Schalter „AmbiCam“)

In **Home Assistant** gibt es **einen** Schalter, **AmbiCam** (unter „Steuerung“): die **Kamera** und die Bildauswertung, aus = die Kamera ist **ganz
abgeschaltet**. Der frühere Schalter „Ambilight“ ist dort entfallen: Der WLED-Streifen hat immer Strom, es gibt nichts einzuschalten.

In der **Weboberfläche** stehen weiter beide Schalter. Sie sind **unabhängig voneinander**:

| Schalter | Wirkung |
|---|---|
| **Ambilight** (nur Weboberfläche) | Ansteuerung des **WLED-Streifens**: aus = es wird nichts mehr an WLED gesendet, der Streifen kehrt zu seinem eigenen Effekt zurück. Die Kamera läuft dabei weiter. |
| **AmbiCam** (Weboberfläche und Home Assistant) | die **Kamera** und die Bildauswertung: aus = die Kamera ist **ganz abgeschaltet**. |

- **AmbiCam aus lässt Ambilight, wie es ist.** Ohne Kamera entstehen keine Farben, dann sendet AmbiCam nach 2 Sekunden nichts mehr, und WLED fällt auf
  seinen eigenen Effekt zurück. Beim Einschalten der Kamera geht es von selbst wieder los.
- **Ambilight an, während AmbiCam aus ist, schaltet die Kamera nicht ein.** Früher war das so; wer das Ambilight anschaltet, ohne die Kamera zu wollen, bekommt sie
  jetzt nicht mehr dazu.
- **Einmalige Umstellung:** Bis zu dieser Änderung war „Ambilight“ an „AmbiCam“ gekoppelt, ein gespeichertes „aus“ kann also nur ein Überbleibsel sein. Eine
  Einstellungsdatei ohne den Eintrag `switches_decoupled` (aus einer älteren Version) startet deshalb **einmal** mit „Ambilight an“ und merkt sich das. Danach gilt ein „aus“
  als deine Entscheidung. Ohne diese Umstellung hätte ein Pi, auf dem Ambilight zufällig aus gespeichert war, dauerhaft nichts gesendet und sich in Home Assistant nicht mehr einschalten lassen.
- **Der alte Eintrag verschwindet von selbst:** Beim Verbinden meldet AmbiCam den Schalter „Ambilight“ in Home Assistant ab (eine leere gespeicherte Nachricht auf den
  alten Themen). Bleibt er trotzdem als „nicht verfügbar“ stehen, lässt er sich unter Einstellungen → Geräte → MQTT → AmbiCam von Hand löschen. Wer eine Automation hat, die
  `ambicam/set/enabled` sendet, behält den Befehl: er wirkt weiter, es gibt nur keinen Schalter und keinen Zustand dazu mehr.

Ist **AmbiCam aus**, wird die Kamera nach etwa 3 Sekunden komplett freigegeben: kein Bild, keine Bildverarbeitung, die Pi-Kamera wird
geschlossen und die USB-Kamera losgelassen (bei den meisten Webcams geht dann auch die Leuchte aus). Das spart Strom und Wärme am Pi und macht die Kamera
für andere Programme frei. Da dann keine Farben mehr entstehen, sendet AmbiCam auch nichts an WLED, auch wenn „Ambilight“ an ist.
Die 3 Sekunden Schonfrist verhindern, dass ein kurzes Aus und Wieder-An die Kamera neu startet.

- **Einschalten:** Die Kamera startet mit den **aktuellen** Einstellungen (Belichtung, Verstärkung, Weißabgleich, Fokus). Bis
  das Licht wieder reagiert, vergehen ein bis zwei Sekunden, die Filmbalken-Erkennung beginnt neu.
- **Messungen:** Alles, was ein Bild braucht (Ecken erkennen, Schwarzwert, Weißabgleich, Einmessen, Optimieren, Farben
  kalibrieren), **schaltet die Kamera selbst ein**, solange es läuft, und danach wieder aus. Die Warnung „Kamera verschoben“
  wird bei ausgeschalteter Kamera nicht geprüft.
- **Vorschau:** Bei ausgeschalteter Kamera zeigt die Weboberfläche das letzte Bild und oben „Kamera aus (AmbiCam aus)“.
- **Anzeige:** In Home Assistant zeigt der Diagnosewert **„Kamera aktiv“**, ob die Kamera wirklich läuft; die Bildrate fällt auf 0.
- **Neustart:** Der Schalter wird gespeichert. Steht er beim Start auf „aus“, wird die Kamera nach der Schonfrist abgeschaltet.
- **Kein Ersatz für das Abschalten des Pi:** Der Pi selbst läuft weiter. Der Gewinn kommt vom Wegfall der Aufnahme
  und der Auswertung, nicht von einem ausgeschalteten Pi. Wie viel das ausmacht, habe ich nicht gemessen.
- **Grenzen:** Videodateien und die Simulation lassen sich nicht abschalten, sie werden nur nicht mehr gelesen.

## Weichzeichnung über die LEDs

Die Glättung macht die Farben **zeitlich** weich. Die **Weichzeichnung** macht sie **räumlich** weich:
Jede LED wird mit ihren Nachbarn entlang des Streifens gemischt (Gauß-Weichzeichner). Ein harter
Übergang zwischen einem hellen und einem dunklen Bildrand wird so zu einem sanften Verlauf, und das Licht
an der Wand wirkt gleichmäßiger, auch wenn die Kamera die einzelnen Zonen etwas unruhig sieht.

- **Einstellung:** „Weichzeichnung über die LEDs“ in der Weboberfläche (unter „Farben“) oder der Regler
  **„Weichzeichnung“** in Home Assistant (unter „Steuerung“). Es gibt **20 Stufen**, Stufe 0 ist aus (Standard).
- **Logarithmische Skala:** Jede Stufe ist etwa 23 % breiter als die davor. Bei einer gleichmäßigen Skala
  sieht man fast die ganze Wirkung in den ersten Stufen und kaum noch etwas zwischen 15 und 20 LEDs. Mit gleichen
  Verhältnissen fühlt sich jeder Schritt ähnlich an. Die Breite in LEDs je Stufe (Gauß-Breite):
  1: 0,4 | 2: 0,5 | 3: 0,6 | 4: 0,7 | 5: 0,9 | 6: 1,1 | 7: 1,4 | 8: 1,7 | 9: 2,1 | 10: 2,6 | 11: 3,1 | 12: 3,9 | 13: 4,7 | 14: 5,8 | 15: 7,1 | 16: 8,8 | 17: 10,8 | 18: 13,2 | 19: 16,3 | 20: 20,0.
  Bei etwa 200 LEDs um einen 55-Zoll-TV sind die Stufen 9 bis 12 (2 bis 4 LEDs) ein guter Anfang.
- **Helligkeit bleibt:** Die Farben werden verteilt, nicht gedämpft. Ein einfarbiger Streifen sieht mit
  und ohne Weichzeichnung gleich aus, und die Enden des Streifens werden nicht dunkler.
- **Der Streifen ist kein Ring:** Anfang und Ende des Streifens (meist unten in der Mitte) werden nicht
  miteinander vermischt. An den Ecken des TV läuft die Mischung dagegen um die Ecke, weil dort
  die LEDs aufeinanderfolgen.
- **Reihenfolge:** Erst Farbkorrektur und Weichzeichnung, danach die zeitliche Glättung. Beides lässt sich
  unabhängig voneinander einstellen und kombinieren.

## Home Assistant

AmbiCam meldet sich per **MQTT Discovery** selbst bei Home Assistant an.

1. In Home Assistant einen MQTT-Broker einrichten (z. B. das Add-on „Mosquitto broker“)
   und die MQTT-Integration hinzufügen.
2. In der AmbiCam-Weboberfläche unter **Home Assistant (MQTT)** „MQTT aktiv“ setzen.
   Dazu Broker-Adresse, Port (1883, mit TLS meist 8883), Benutzer und Passwort eintragen
   und speichern. Oben erscheint „Home Assistant verbunden“.
3. In Home Assistant taucht das Gerät **AmbiCam** auf, mit:
   - unter **Steuerung**: **AmbiCam** (Kamera an/aus, siehe unten; den Schalter „Ambilight“ gibt es hier nicht mehr), **WLED freigeben ohne TV-Bild** (an/aus), **Helligkeit** (0–100 %), **Glättung** (Verfahren),
     **Helligkeitsverteilung** (Regler −1 bis 1 in 100 Stufen, siehe „Helligkeitsverteilung oben und unten“),
     **Dunkelton-Stabilisierung** (Regler 0 bis 1 in 20 Stufen, siehe „Dunkelton-Stabilisierung“),
     **Glättungszeit**, **Weichzeichnung**, **Farbverstärkung** (Regler 0,5 bis 4 in 0,1er-Schritten),
     **Sättigung** und **Vibrance** (Regler 0,5 bis 2,5 in 0,1er-Schritten) und **Filmbalken erkennen**
     (die letzten drei standen früher unter „Konfiguration“)
   - unter **Konfiguration**: die Knöpfe **Ecken automatisch erkennen**, **Automatisch einmessen** und **Farben automatisch kalibrieren**.
     „Ecken automatisch erkennen“ läuft im Hintergrund (andere Regler bleiben bedienbar); ein Fehlschlag steht im Eintrag „Letzter Fehler“,
     das Ergebnis auch in der Weboberfläche. Er braucht wie der Knopf der Weboberfläche die TV-Adresse (adb)
   - der Sensor **TV Bild aktiv** (siehe „TV Bild aktiv“ unten) und unter **Konfiguration** die Zahl **TV Bild aktiv: Nachlaufzeit**
   - **LED-Seiten prüfen** (Knopf)
   - **Diagnose:** Kamera-Bildrate, Ausgaberate, Verarbeitungszeit, „WLED erreichbar“,
     „Kamera verschoben“ und „Letzter Fehler“

Änderungen wirken in beide Richtungen: Was man in Home Assistant einstellt, landet in
der Weboberfläche und in `config.json`, und umgekehrt. Fällt der Pi aus, zeigt Home
Assistant das Gerät als „nicht verfügbar“ (Last Will). Das MQTT-Passwort zeigt die
Weboberfläche nie an. Ein leeres Passwortfeld beim Speichern lässt es unverändert,
„Passwort löschen“ entfernt es.

Ein Automationsbeispiel für Home Assistant: AmbiCam (die Kamera) einschalten, wenn der Fernseher
angeht, und ausschalten, wenn er ausgeht. Die Entitätsnamen sind Beispiele; der
TV-Name hängt davon ab, wie der Fernseher in Home Assistant eingebunden ist, und der Schalter
heißt so wie das Gerät (meist `switch.ambicam`).

```yaml
alias: AmbiCam folgt dem Fernseher
triggers:
  - trigger: state
    entity_id: media_player.wohnzimmer_tv
actions:
  - action: >-
      switch.turn_{{ 'off' if trigger.to_state.state in ['off', 'standby', 'unavailable'] else 'on' }}
    target:
      entity_id: switch.ambicam
```

### TV Bild aktiv (Sensor für Automationen)

Der Sensor **„TV Bild aktiv“** ist **an, solange der Bildschirm etwas zeigt**, und geht erst **aus, wenn das Bild so lange dunkel war, wie die Nachlaufzeit angibt**.
Eine dunkle Szene, eine Pause oder ein kurzes Schwarz zählen bis dahin noch als aktiv. Das Einschalten geht ohne Verzögerung.

- **So wird entschieden:** AmbiCam nimmt die mittlere Helligkeit des entzerrten Bildschirms (0 bis 255), zieht den gemessenen Schwarzwert ab und
  vergleicht mit der **Schwelle** (Standard 3). Darüber zeigt der Bildschirm etwas. Ein schwarzer oder ausgeschalteter TV liegt bei etwa 0 bis 1, auch
  eine dunkle Filmszene bleibt meist darüber. Die Ecken müssen festgelegt sein, sonst gibt es kein Bild zu beurteilen.
- **Einstellbar:** die **Nachlaufzeit** (Standard **120 s**, 0 bis 3600; in Home Assistant unter „Konfiguration“ als Zahl **TV Bild aktiv: Nachlaufzeit**, in der Weboberfläche
  im Abschnitt „Home Assistant (MQTT)“) und die **Schwelle** (nur Weboberfläche). Dort steht auch eine Live-Zeile mit der aktuellen **Bildhelligkeit**,
  an der du die Schwelle abliest: Zeigt ein schwarzer Bildschirm zum Beispiel 2,5, setzt man die Schwelle auf etwa 5.
  Eine Nachlaufzeit von 0 schaltet mit dem ersten dunklen Bild aus.
- **Bildhelligkeit in Home Assistant:** Dieselbe Zahl gibt es als Sensor **„Bildhelligkeit“** (Diagnose, 0 bis 255, alle 10 Sekunden). In seinem Verlauf siehst du zum Beispiel, wie viel
  Tageslicht der ausgeschaltete TV spiegelt. Ohne Kamerabild ist er „unbekannt“.
- **Ohne Kamera zeigt er „aus“, sofort und ohne die Nachlaufzeit:** wenn der Schalter AmbiCam aus ist, und ebenso, wenn die Kamera wegen eines Fehlers keine Bilder mehr
  liefert (länger als 3 Sekunden kein Bild). Das ist für eine Automation das Einfachste: Ein Zustand „aus“ heißt „es gibt kein Bild“, gleich warum. „Nicht verfügbar“ wird er nur,
  wenn AmbiCam selbst nicht erreichbar ist (Pi aus, Dienst gestoppt).
- **Eine Änderung steht innerhalb von etwa einer Sekunde in Home Assistant** (die anderen Sensoren kommen alle 10 Sekunden).
- **Grenze:** Ein TV, der auf „kein Signal“ mit hellem Hintergrund steht, zählt als aktiv. Der Sensor sagt, ob der Bildschirm etwas zeigt, nicht, ob der TV an ist.

Ein Beispiel: die Kamera ausschalten, wenn der Bildschirm lange dunkel war (WLED kehrt dann nach 2 Sekunden zu seinem eigenen Effekt zurück).
Wieder **ein**schalten geht über diesen Sensor nicht, denn ohne Kamera bleibt er „aus“. Dafür nimmt man den Zustand des Fernsehers (Beispiel oben):

```yaml
alias: AmbiCam aus, wenn der Bildschirm lange dunkel ist
triggers:
  - trigger: state
    entity_id: binary_sensor.ambicam_tv_bild_aktiv
    to: "off"
actions:
  - action: switch.turn_off
    target:
      entity_id: switch.ambicam
```

### WLED freigeben, wenn der TV kein Bild zeigt

Mit dieser Option (Standard **aus**) bleibt AmbiCam immer an und gibt nur den LED-Streifen frei. Einschalten in der Weboberfläche unter „WLED“ oder mit dem Schalter
**WLED freigeben ohne TV-Bild** in Home Assistant.

- **Freigeben:** War der Bildschirm so lange dunkel, wie die Nachlaufzeit von „TV Bild aktiv“ angibt (Standard 120 s), sendet AmbiCam nichts mehr. WLED kehrt nach „Rückfall nach (s)“
  zu seinem **eigenen Zustand** zurück und lässt sich mit der WLED-App oder Home Assistant bedienen. War WLED dort an, geht dieses Licht an; soll es dunkel bleiben, WLED selbst ausschalten.
- **Übernehmen:** Ist das Bild eine halbe Sekunde lang heller als **„Wieder übernehmen ab Bildhelligkeit“** (Standard 8), sendet AmbiCam wieder, auch wenn WLED gerade von Hand bedient wird.
- **Zwei Schwellen:** Ein ausgeschalteter TV spiegelt Raumlicht und das Licht von WLED. Bleibt AmbiCam deshalb hängen, die Live-Anzeige der Bildhelligkeit bei ausgeschaltetem TV ablesen:
  Gibt es WLED nicht frei, die Schwelle von „TV Bild aktiv“ darüber setzen; übernimmt es von selbst, „Wieder übernehmen ab“ erhöhen.
- **Helligkeit in WLED:** Je nach WLED-Einstellung gilt die von außen eingestellte Helligkeit auch für das Ambilight. Für gleichbleibende Farben sollte sie dann wieder so stehen wie bei der LED-Kalibrierung.
- Nach einem Neustart mit dunklem Bildschirm ist WLED sofort frei. Messungen und „LED-Seiten prüfen“ steuern den Streifen auch während der Freigabe.

## Datenschutz

Alle Bilder bleiben auf dem Pi. Es wird nichts gespeichert und nichts ins Internet
geschickt. An Home Assistant gehen nur Einstellungen und Messwerte, keine Bilder. Die Weboberfläche zeigt das Kamerabild aber jedem im Heimnetz. Wer das
nicht möchte, setzt in `config.json` ein `web_token` und ruft die Seite dann mit
`http://<pi>:8080/?token=<token>` auf.

## Am PC ausprobieren (ohne Kamera)

Im Ordner `camera` ausführen:

```powershell
python -m ambicam --config demo.json --source sim --no-send --port 18765
```

`--source sim` simuliert das Wohnzimmer mit dem TV in 4 m Abstand.
`--source simday` zeigt den Raum bei Tageslicht mit ausgeschaltetem TV und dunklen Möbeln
(zum Ausprobieren von „Ecken automatisch erkennen“).
`--source sim:<bild.png>` zeigt ein eigenes Bild auf dem simulierten TV.
`--source 0` nimmt eine USB-Kamera, `--source video.mp4` eine Aufnahme.

Tests (Python mit numpy und OpenCV; die MQTT-Tests laufen nur, wenn paho-mqtt
installiert ist, und bringen ihren eigenen kleinen Test-Broker mit):

```powershell
python tests/run_all.py --paho PYTHON_MIT_PAHO_1_6 --paho PYTHON_MIT_PAHO_2_1   # die ganze Suite einmal, die MQTT-Tests je paho-Version
python -m unittest discover -s tests   # oder wie gewohnt, nur im aktuellen Python
```

## Aufbau

| Datei | Inhalt |
|---|---|
| `install.sh`, `update.sh` | Einrichtung und Update des Dienstes auf dem Pi (siehe „Raspberry Pi einrichten“); `deploy/apt-packages.txt` ist die Paketliste |
| `ambicam/__main__.py` | Programmstart (`python3 -m ambicam`), Weboberfläche, Home-Assistant-Anbindung |
| `ambicam/config.py` | alle Einstellungen, getrennt in `config.json` und `config.calibration.json` |
| `ambicam/layout.py` | LED-Kette um den TV, Zuordnung LED → Randzone |
| `ambicam/geometry.py` | Entzerrung über die vier Ecken; Erkennung des Bildschirms (TV aus, weiß, Differenzbild) |
| `ambicam/exposure.py` | Optimierung von Belichtung und Verstärkung, Pastell-Auswertung |
| `ambicam/calibration.py` | Ein-Knopf-Einmessen und Farbkalibrierung: TV-Steuerung per adb, Messung, Selbsttest |
| `ambicam/colorprofile.py` | Referenzfarben, Anpassung (Kennlinien + Farbmatrix), Fehlermessung mit Auslassen je einer Farbe |
| `ambicam/darktone.py` | Dunkelton-Stabilisierung: dunkle LEDs übernehmen den Farbton der Umgebung, langsam |
| `ambicam/whitebalance.py` | Weißabgleich der Kamera auf dem Bildschirm: rechnet die Rot-/Blau-Gains aus gemessenen Testschritten (Newton im Logarithmus) |
| `ambicam/profilecheck.py` | passt das Farbprofil noch zur Kamera-Einstellung? Vermerk, Warnung und Belichtungsausgleich |
| `ambicam/colors.py` | Zonenmittel, Schwarzwert, Weißabgleich, Farbverstärkung, Sättigung, Vibrance, Weichzeichnung über die LEDs |
| `ambicam/smoothing.py` | Glättung (Feder, adaptiv, exponentiell) und Flackerschutz |
| `ambicam/homeassistant.py` | Home Assistant per MQTT Discovery |
| `ambicam/letterbox.py` | Erkennung von Filmbalken (21:9), damit die LEDs dem sichtbaren Bild folgen |
| `ambicam/wled.py` | WLED-Echtzeitpakete (DRGB/DNRGB) und Abfrage von `/json/info` |
| `ambicam/sources.py` | Pi-Kamera (feste Belichtung, Weißabgleich, Fokus; ganz abschaltbar), Video, Simulation |
| `ambicam/sensorhdr.py` | Sensor-HDR der Camera Module 3 über `v4l2-ctl` schalten (vor dem Öffnen der Kamera, danach zurück), ohne je einen Fehler zu werfen |
| `ambicam/usbcam.py` | USB-Webcam mit festen Reglern über `v4l2-ctl` |
| `ambicam/stderrfilter.py` | blendet die JPEG-Warnung der Webcam aus der Fehlerausgabe aus und zählt sie |
| `ambicam/pipeline.py` | Kamera-Schleife (Zielfarben, Kamera ein/aus) und Ausgabetakt (Glättung → WLED) |
| `ambicam/web.py`, `static/index.html` | Weboberfläche |

## Stand

Alles Folgende gilt für den Stand dieses Repositorys; die Übersicht und die Grenzen stehen auch in der [Haupt-README](../README.md#stand-und-grenzen).

- **Automatische Tests (rund 630):** am PC ohne Kamera, ohne TV, ohne Pi, mit Python 3.12; die MQTT-Tests zusätzlich mit `paho-mqtt` 1.6 und 2.1 (siehe `tests/run_all.py` und die Hauptseite).
  - Ein Durchlauf von der simulierten Kamera bis zum UDP-Paket; Entzerrung, Randzonen, Farbpipeline und alle Glättungsverfahren.
  - Ecken-Erkennung (TV aus, Weiß, Differenzbild), Verschiebe-Warnung und Ein-Knopf-Einmessen mit simuliertem Raum und TV, mit Störobjekten und kopfüber hängender Kamera.
  - Farbkalibrierung: Im Simulator mit einer Kamera, die Farben mischt und Mitteltöne staucht, sinkt der mittlere Farbfehler von ΔE 7,1 auf 0,7 (bei Hauttönen von 6,9 auf 0,6),
    auch an fünf Farben, die nicht in der Kalibrierung vorkamen. Das ist ein Bestwert, weil die simulierte Kamera genau so verfälscht, wie das Modell es ausgleichen kann.
  - USB-Webcam gegen die echte Reglerliste einer Logitech C310 (aus `v4l2-ctl --list-ctrls`) mit einem Ersatz, der sich wie das Gerät verhält.
  - Das An- und Ausschalten der Kamera (Pi-Kamera und USB-Webcam werden freigegeben und mit den aktuellen Einstellungen wieder geöffnet), das Fenster über der laufenden App,
    die Wiederherstellung des TV-Zustands, Filmbalken-Erkennung mit Untertiteln, Blitzen und dunklen Szenen, Farbstufen, Weichzeichnung.
  - Die MQTT-Anbindung über einen Test-Broker, in dem ein zweiter Client die Rolle von Home Assistant spielt.
  - **`install.sh` und `update.sh`** laufen in einer Sandbox mit einem echten Git-Repository (nur `sudo`, `systemctl`, `apt-get`, `visudo` und Ähnliches sind Attrappen).
  - Zu den neueren Funktionen wurden **absichtlich Fehler eingebaut** (Mutationstest), um zu sehen, ob die Tests sie bemerken; gefundene Lücken wurden geschlossen.
- **An der echten Hardware bestätigt:**
  - Pi mit **Pi Camera Module 3**: läuft sehr gut, etwa 48 Bilder pro Sekunde (die Bildverarbeitung liegt bei etwa 16 ms je Bild, das begrenzt die Rate vermutlich eher als die Kamera).
  - Pi mit **USB-Webcam (Logitech C310)**: Weboberfläche, Home-Assistant-Anbindung mit allen Einträgen, Eckenerkennung.
  - **`install.sh`** auf einem echten Pi: durchgelaufen.
  - **`update.sh`** auf einem echten Pi: läuft per SSH ohne Eingabe eines sudo-Passworts durch (die sudo-Regel wirkt).
  - **Kamera-Weißabgleich nur auf dem Bildschirm** (an der echten Pi-Kamera): in 5 Messungen neutral (Rot/Grün 1,002, Blau/Grün 1,006, Gains 2,18 und 1,50, bei 700 µs); danach Farbprofil mit mittlerem Fehler ΔE 3,3 (Nacht 3,1).
  - **Farbkalibrierung und Kamera-Einstellung** (Camera Module 3, 2026-12-15): bester gemessener Stand ohne Sensor-HDR, 1/1000 s, Verstärkung 1,5 bis 1,75,
    mittlerer Fehler **ΔE 3,4 bis 3,5** bei etwa 43 Bildern pro Sekunde (bei Verstärkung 2,0: Pastell 5,3, Haut 4,6, Nacht 3,4); mit Sensor-HDR schlechter (ΔE 4,06 bis 6,28, Pastell bis 15,8,
    30 Bilder pro Sekunde), siehe „Sensor-HDR der Pi-Kamera“ und „Die Verstärkung“.
  - **Sicherungen der Kalibrierung:** Bei den Messreihen wurden am Pi acht datierte Sicherungen angelegt (Anlass, Fehler und Kamera-Einstellung stehen in der Liste); das
    Wiederherstellen eines Standes mit anderer Verstärkung und anderem HDR-Haken ist für die Anleitung vorgesehen, ein erster Versuch steht noch aus.
  - **Dienst nach dem Neustart des Pi:** `systemctl status ambicam` zeigt „enabled“ und „active (running)“ mit **Python 3.13** (am PC getestet ist mit 3.12).
  - **Ecken automatisch erkennen** über ein weißes Fenster auf einem **laufenden Netflix-Film**: Der Film läuft weiter, die Kamera findet den Bildschirm.
  - Das Lesen des TV-Zustands (Standby, Bildschirmschoner, App im Vordergrund), das Fenster über dem Bildschirmschoner (er läuft weiter) und die Wiederherstellung von Standby und YouTube.
- **Noch nicht an der echten Hardware geprüft:**
  - die **LED-Kalibrierung** (siehe „LEDs kalibrieren“): getestet nur in der Simulation
  - das Aus- und Wiedereinschalten der Pi-Kamera durch den Schalter „AmbiCam“
  - der Rückfall bei einem fehlgeschlagenen Update
  - Spiegelungen und Verzögerung im Wohnzimmer; die Farbtreue im Film (die Zahlen gelten für Vollbild-Referenzfarben, bei gemischtem Bildinhalt kann ein TV anders aussehen)
  - das Fenster über Prime Video und Disney+ (Netflix ist bestätigt)
  - wie viel Strom und Wärme das Abschalten der Kamera spart
