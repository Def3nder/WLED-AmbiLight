# AmbiCam – Kamera-Ambilight für den TCL Q7C

Ein Ambilight für den **TCL Q7C (Google TV)**: Eine Kamera filmt den Fernseher, ein Raspberry Pi macht daraus die
Farben der Bildränder und schickt sie per WLAN an ein [WLED](https://kno.wled.ge/) mit LED-Streifen hinter dem TV.
Das funktioniert mit **jedem** Inhalt, auch mit Netflix, Prime Video und Disney+, weil die Kamera nur sieht, was auf dem Panel leuchtet.

Die Idee (Randzonen, WLED-Echtzeit, Filmbalken-Erkennung) stammt aus
[quiet-ambilight](https://github.com/charlyschulte/quiet-ambilight) für Samsung-TVs. Der Code hier ist neu geschrieben.

```
 Kamera (Pi Camera Module 3 oder USB-Webcam, an der Wand gegenüber)
   │  Bild
   ▼
 Raspberry Pi: AmbiCam (Python, OpenCV)
   │  entzerren → Randzonen mitteln → Farbkorrektur → Weichzeichnung → Glättung
   ├──────────► WLED (ESP32) per WLAN, UDP-Echtzeitprotokoll ──► LED-Streifen hinter dem TV
   ├──────────► Home Assistant per MQTT (Schalter, Regler, Diagnose)
   └──────────► Weboberfläche (Einrichtung, Kalibrierung, Vorschau)
   │  adb (nur beim Einmessen)
   ▼
 TCL-TV: kleine Test-App „AmbiLight-Test“ (Testbilder, auch als Fenster über der laufenden App)
```

## Inhalt

1. [Warum eine Kamera?](#warum-eine-kamera)
2. [Hardware](#hardware)
3. [Schnellstart](#schnellstart)
4. [Funktionen](#funktionen)
5. [Home Assistant](#home-assistant)
6. [Betrieb: Dienst, Updates, Sicherungen](#betrieb-dienst-updates-sicherungen)
7. [Die Test-App auf dem TV](#die-test-app-auf-dem-tv)
8. [Fehlersuche](#fehlersuche)
9. [Tests](#tests)
10. [Aufbau des Repositorys](#aufbau-des-repositorys)
11. [Sicherheit und Datenschutz](#sicherheit-und-datenschutz)
12. [Stand und Grenzen](#stand-und-grenzen)

Die ausführliche Anleitung zur Software (alle Einstellungen, jede Kalibrierung, Glättung, Home Assistant) steht in
**[camera/README.md](camera/README.md)**. Diese Seite ist der Überblick und der Einstieg.

## Warum eine Kamera?

Bei Samsung liest quiet-ambilight das Videobild über private Systembibliotheken. Auf Android gibt es das nicht. Vor dem
eigentlichen Projekt war deshalb zu klären: **Kommt eine App auf dem TCL an das Bild, vor allem an HDMI und an DRM-Video?**
Dafür wurde am 08.12.2026 eine Test-App mit mehreren Aufnahmewegen gebaut und am echten Fernseher ausprobiert.

Gerät: TCL Smart TV Pro `G08`, MediaTek MT9689 (Plattform `merak`), Android 14, Firmware AU02. HDMI 1: Apple TV über einen AV-Receiver.

| Quelle | `screencap` | `screencap -s 1/2` | `screenrecord` | App: Standard | App: Encoder-RGBA | App: Codec |
|---|---|---|---|---|---|---|
| Startbildschirm | sichtbar | leer | sichtbar | sichtbar | sichtbar | sichtbar |
| HDMI 1 | leer | leer | schwarz | schwarz | nur TCL-Einblendung | nur TCL-Einblendung |
| YouTube (ohne DRM) | sichtbar | leer | sichtbar | sichtbar | sichtbar | sichtbar |
| Netflix | leer | – | – | Video schwarz | Video schwarz | Video schwarz |
| Prime Video | Menü sichtbar, Video schwarz | – | – | Menü sichtbar, Video schwarz | Menü sichtbar, Video schwarz | Menü sichtbar, Video schwarz |
| Disney+ | Startbild sichtbar, Video leer | – | – | Startbild sichtbar, Video schwarz | Startbild sichtbar, Video schwarz | Startbild sichtbar, Video schwarz |

- **Das HDMI-Bild ist für Apps nicht erreichbar.** SurfaceFlinger führt es als `SIDEBAND`-Ebene (3840 × 2160), die an jeder Bildschirmaufnahme vorbeiläuft.
  Die TCL-eigene Option `screencap -s 1` (Video-Ebene) blockt der Dienst `tcl-screencontrol-cap` mit `PERMISSION_DENIED`, auch für die adb-Shell.
  Der MediaTek-Capture-Dienst (`vendor.mediatek.hardware.capture.ICapture`) ist nur für Systemprozesse gedacht.
- **Netflix, Prime Video und Disney+ sind in jedem Modus schwarz.** Sie spielen über den geschützten Videopfad ab (Widevine L1), und SurfaceFlinger markiert die
  Videoebenen als sicher. Eine App auf dem Fernseher kann diese Inhalte nicht auswerten. **Eine Umgehung des Kopierschutzes ist ausdrücklich nicht Teil dieses Projekts.**
- **YouTube (ohne DRM)** sieht schon die normale Bildschirmaufnahme, aber nur mit 1 bis 9 Bildern pro Sekunde.
- **Bildmesswerte ohne Root** (so wie es Samsung oder Philips mit ihrer Bildverarbeitung machen) gibt der TV nicht heraus:

| Quelle | Über die adb-Shell erreichbar | Ergebnis |
|---|---|---|
| TCL-Dienst `tcl_tv_display`: Local-Dimming-Daten | ja | 36 × 20 = 720 Zonen, aber alle Werte 0 |
| MediaTek-Treiber `Localdimming/*` im sysfs | nein | SELinux verweigert das Lesen |
| MediaTek `vendor.mediatek.hardware.pq.IPq` | ja | keine Werte |
| MediaTek `ICapture` (`screencap -s 1`) | nein | `PERMISSION_DENIED` |

Selbst gefüllte Local-Dimming-Daten wären nur Helligkeiten der Hintergrundbeleuchtung, keine Farben.

**Folgerung:** Auf dem TV selbst ist ein Ambilight für Netflix, Prime und Disney+ nicht möglich. Was bleibt, ist der Blick von außen:
eine **Kamera**. Sie sieht, was das Panel zeigt, unabhängig vom Kopierschutz und vom Eingang. Der Code der Aufnahme-Versuche ist aus dem Projekt entfernt;
er steht im Git-Verlauf (zuletzt in Commit `21d285f`: `probe/…` und `tools/probe.ps1`). Die Test-App auf dem TV ist nur noch die kleine Hilfe für die Kalibrierung.

## Hardware

| Teil | Beispiel / Hinweis |
|---|---|
| Raspberry Pi | 4 oder 5, Raspberry Pi OS Lite 64 Bit; LAN-Kabel empfohlen, WLAN reicht |
| Kamera | **Raspberry Pi Camera Module 3** (im Einsatz, etwa 48 Bilder/s; die NoIR-Version geht auch, spiegelt aber Infrarot aus dem Raum mit). Beim Pi 5 das 22→15-Pin-Kabel. Alternativ eine **USB-Webcam** (getestet: Logitech C310) |
| LED-Streifen und WLED | z. B. ESP32 mit ca. 200 LEDs; WLED mit aktivem „Receive UDP realtime“ |
| Aufstellung | Kamera auf Höhe der TV-Oberkante an der gegenüberliegenden Wand, etwa 4 m bei einem 55-Zoll-TV |
| Gehäuse | 3D-Druck-Dateien für Pi-Gehäuse und Kamerahalter liegen im Ordner `Raspberry Pi Gehäuse/` |

Einkaufsliste, Bildausschnitt und Entfernung im Detail: [camera/README.md](camera/README.md#passt-das-zu-deinem-raum).

## Schnellstart

**1. WLED vorbereiten:** LED-Anzahl in *Config → LED Preferences* einstellen, unter *Sync Interfaces → Realtime* „Receive UDP realtime“ aktivieren (Port 21324),
dem ESP32 im Router eine feste IP geben.

**2. TV vorbereiten** (für das Einmessen per Knopf; ohne diesen Schritt geht auch die Kalibrierung von Hand):

1. Entwickleroptionen einschalten: *Einstellungen → System → Info → „Android TV-Betriebssystem-Build“* siebenmal anklicken.
2. *Entwickleroptionen → USB-Debugging* einschalten. Der TCL nimmt adb dann im Netzwerk auf Port 5555 an. IP-Adresse des TV notieren.
3. Die Test-App bauen und installieren (siehe [Die Test-App auf dem TV](#die-test-app-auf-dem-tv)).
4. Der Pi fragt beim ersten Mal, ob er per adb zugreifen darf: am TV „Immer zulassen“ bestätigen.

**3. Pi einrichten** (einmalig, als Benutzer `ralf` auf dem Pi). Der Stand muss auf GitHub liegen:

```sh
sudo install -d -o ralf -g ralf /opt/ambicam
git clone https://github.com/Def3nder/WLED-AmbiLight.git /opt/ambicam
cd /opt/ambicam/camera && ./install.sh
```

`install.sh` installiert die fehlenden Pakete, übernimmt alte Einstellungen, richtet den **Dienst `ambicam`** ein (Start beim Booten) und legt eine **eng gefasste
sudo-Regel** an, damit Updates ohne Passwort laufen. Danach ist die Weboberfläche erreichbar: **`http://ambicam.local:8080/`**.
(Läuft AmbiCam noch von Hand, vorher beenden: Die Kamera lässt sich nur einmal öffnen.)

**4. Einmessen** in der Weboberfläche: LED-Anzahl und Startecke eintragen, „LED-Seiten prüfen“ (oben rot, rechts grün, unten blau, links gelb),
dann **„Ecken automatisch erkennen“** und **„Automatisch einmessen“**, bei Bedarf **„Farben automatisch kalibrieren“**.
Das Einmessen ist in [camera/README.md](camera/README.md#einmessen) beschrieben.

**5. Home Assistant (optional):** In der Weboberfläche „MQTT aktiv“ setzen, Broker eintragen, speichern. Das Gerät **AmbiCam** erscheint von selbst.

## Funktionen

| Funktion | Kurz | Details |
|---|---|---|
| Entzerrung | Vier Ecken des Bildschirms im Kamerabild → ein flaches 16:9-Bild, aus dem die Randzonen der LEDs gemittelt werden | [camera/README.md](camera/README.md#einmessen) |
| Ecken automatisch erkennen | Der TV zeigt Weiß (als **Fenster über der laufenden App**, der Film läuft weiter), die Kamera sucht die helle Fläche bei kurzer Belichtung; **braucht die TV-Adresse (adb)** | [Eckenerkennung](camera/README.md#der-tv-bleibt-wie-er-war-eckenerkennung) |
| Warnung „Kamera verschoben“ | Prüft alle 30 s, ob der TV noch dort ist, wo die Ecken liegen | [camera/README.md](camera/README.md#warnung-kamera-verschoben) |
| Ein-Knopf-Einmessen | Schwarzwert, Weißabgleich und Selbsttest mit farbigen Rändern über adb; erkennt auch eine kopfüber hängende Kamera | [camera/README.md](camera/README.md#ein-knopf-alles-automatisch-empfohlen) |
| Farben automatisch kalibrieren | 46 Referenzfarben (Graustufen, Primärfarben, Pastelle, Hauttöne, dunkle Farben für dunkle Szenen) werden gezeigt, gemessen und zu einer Korrektur aus Kennlinien und Farbmatrix zusammengesetzt; der Restfehler wird ehrlich mit Auslassen je einer Farbe geschätzt | [camera/README.md](camera/README.md#farben-automatisch-kalibrieren) |
| Belichtung und Verstärkung optimieren | Sucht Belichtungszeit und Verstärkung so, dass die Kamera ausgenutzt wird und Pastellfarben nicht in der Sättigung untergehen (per Knopf, nie von selbst) | [camera/README.md](camera/README.md#belichtung-und-verstärkung-optimieren-knopf) |
| LEDs kalibrieren | Die Kamera misst das Licht des Streifens auf der Wand um den TV (46 Farben, Prüfmessung mit Korrektur); aus Gamma und einer 3×3-Matrix wird eine Korrektur, die das Weiß neutral macht und Mischfarben stimmig. **In der Simulation geprüft, an echter Hardware noch nicht.** | [camera/README.md](camera/README.md#leds-kalibrieren-korrektur-der-led-farben) |
| Farbstufen | **Farbverstärkung** (0,5 bis 4), **Sättigung** und **Vibrance** (je 0,5 bis 2,5) und die Live-Regler **Farbtemperatur** (blau–gelb) und **Farbton** (rot–grün, −1 bis 1): rein in der Software, die Kamera wird nicht verstellt | [camera/README.md](camera/README.md#farbverstärkung-sättigung-und-vibrance) |
| Farbprofil-Prüfung | Das Profil merkt sich Belichtung und Kamera-Gains der Kalibrierung und warnt, wenn sie abweichen; der Schwarzwert wird vor dem Profil abgezogen (gegen einen grünlichen Boden in dunklen Bildteilen), optional gleicht ein Faktor die Belichtung aus | [camera/README.md](camera/README.md#das-farbprofil-und-die-kamera-einstellung-warnung-schwarzwert-ausgleich) |
| Verstärkung ab Helligkeit | Farbverstärkung, Sättigung und Vibrance blenden im Dunkeln aus: kräftige Farben bleiben kräftig, der Rauschboden wird nicht mitverstärkt | [camera/README.md](camera/README.md#farbverstärkung-sättigung-und-vibrance) |
| Dunkelton-Stabilisierung | Sehr dunkle LEDs übernehmen den Farbton ihrer helleren Umgebung (und der Stimmung des ganzen Bildes) und ändern ihn nur langsam; Helligkeit und helle LEDs bleiben unberührt. Gegen bläuliche Töne in dunklen Bildteilen | [camera/README.md](camera/README.md#dunkelton-stabilisierung) |
| Helligkeitsverteilung | Regler von −1 bis 1 in 100 Stufen: gleicht aus, wenn z. B. über dem TV Licht an ist und die oberen LEDs heller scheinen müssen (0 = oben und unten gleich) | [camera/README.md](camera/README.md#helligkeitsverteilung-oben-und-unten) |
| Weichzeichnung | Mischt jede LED mit ihren Nachbarn entlang des Streifens; 20 logarithmische Stufen (0 = aus) | [camera/README.md](camera/README.md#weichzeichnung-über-die-leds) |
| Glättung | Feder (wie HyperHDR), adaptiv, exponentiell oder aus; Flackerschutz; läuft in eigenem Takt | [camera/README.md](camera/README.md#glättung) |
| Filmbalken-Erkennung | Folgt dem sichtbaren Bild bei 21:9-Filmen; Median über mehrere Sekunden, beide Seiten müssen übereinstimmen, Untertitel springen nicht | [camera/README.md](camera/README.md#filmbalken-erkennung) |
| Schalter „AmbiCam“ | Schaltet die Kamera **ganz** ab (Strom und Wärme); Messungen schalten sie kurz selbst ein | [camera/README.md](camera/README.md#kamera-ausschalten-schalter-ambicam) |
| Bildausrichtung | Kamera kopfüber oder gespiegelt: Haken in der Weboberfläche, die Ecken drehen sich mit | [camera/README.md](camera/README.md#kamera-über-kopf-oder-spiegelverkehrt) |
| Der TV bleibt, wie er war | Nach dem Einmessen wird Standby, die laufende App oder der Startbildschirm wiederhergestellt | [camera/README.md](camera/README.md#der-tv-bleibt-wie-er-war-eckenerkennung) |
| Live-Vorschau | MJPEG-Stream des Kamerabilds mit Ecken und LED-Farben, Anzeige der Bildrate und von Aussetzern | Weboberfläche |

## Home Assistant

Per MQTT Discovery erscheint ein Gerät **AmbiCam** (Mosquitto-Add-on oder ein anderer Broker; `python3-paho-mqtt` ist Teil der Installation):

| Bereich | Einträge |
|---|---|
| **Steuerung** | **AmbiCam** (Kamera an/aus; einen Schalter „Ambilight“ gibt es hier nicht mehr), WLED freigeben ohne TV-Bild, Helligkeit, Glättung (Verfahren), Helligkeitsverteilung (−1 bis 1), Dunkelton-Stabilisierung (0 bis 1), Verstärkung ab Helligkeit (0 bis 100), Glättungszeit, Weichzeichnung (Stufe 0 bis 20), Farbverstärkung, Sättigung, Vibrance, **Farbtemperatur** (blau–gelb) und **Farbton** (rot–grün, beide −1 bis 1, wirken live), **LED-Korrektur** (Schalter), Filmbalken erkennen |
| **Konfiguration** | Knöpfe „Ecken automatisch erkennen“, „Automatisch einmessen“, „Farben automatisch kalibrieren“ und **„LEDs kalibrieren“**, Zahlen „TV Bild aktiv: Nachlaufzeit“ und „Farbtemperatur und Farbton: Bereich“ |
| **Sensor** | **TV Bild aktiv** (an, solange der Bildschirm etwas zeigt; geht erst nach einer einstellbaren Nachlaufzeit aus, ohne Kamera sofort „aus“), Zahl für die Nachlaufzeit unter „Konfiguration“ |
| **Diagnose** | Kamera-Bildrate, Bildhelligkeit, Ausgaberate, Verarbeitungszeit, Kamera aktiv, Kamera verschoben, Farbprofil passt nicht, WLED erreichbar, Letzter Fehler, Knopf „LED-Seiten prüfen“ |

In Home Assistant gibt es **einen** Schalter, **AmbiCam**: Er schaltet die Kamera und die Bildauswertung ganz ab. Den früheren Schalter „Ambilight“ gibt es dort nicht mehr
(der WLED-Streifen hat immer Strom). In der Weboberfläche steht „Ambilight“ (nur das Senden an WLED) weiter neben „AmbiCam“, beide sind **unabhängig**: Das Einschalten
des einen schaltet den anderen nicht mit. Änderungen wirken in beide Richtungen (Weboberfläche, `config.json`, Home Assistant).
Fällt der Pi aus, zeigt Home Assistant das Gerät als „nicht verfügbar“.

## Betrieb: Dienst, Updates, Sicherungen

AmbiCam läuft als systemd-Dienst `ambicam` unter dem Benutzer `ralf` und startet nach jedem Neustart des Pi von selbst.

| Was | Wo |
|---|---|
| Programm (Git-Klon) | `/opt/ambicam` (Code im Unterordner `camera/`) |
| Einstellungen und Kalibrierung | `/var/lib/ambicam/config.json` und `config.calibration.json` (außerhalb des Repositorys: ein Update überschreibt sie **nie**) |
| Sicherungen der Kalibrierung | `/var/lib/ambicam/config.backups/` (je Änderung eine Datei mit Datum und Uhrzeit, die letzten 60; auf der Seite „Wiederherstellen“) |
| Sicherungen vor jedem Update | `/var/backups/ambicam/` (die letzten 10) |
| Dienstdatei | `/etc/systemd/system/ambicam.service` (von `install.sh` erzeugt) |
| sudo-Regel | `/etc/sudoers.d/ambicam` |

**Update, auch aus der Ferne und ohne Passwort** (vom PC aus, nachdem du nach GitHub gepusht hast):

```powershell
ssh ralf@ambicam.local "cd /opt/ambicam/camera && ./update.sh"
```

`update.sh` prüft, dass nichts Lokales im Weg ist, holt `main` per Fast-Forward, **prüft den neuen Stand, bevor der Dienst angefasst wird**, sichert die
Einstellungen, startet neu, prüft die Weboberfläche und **geht bei einem Fehlstart automatisch auf den vorherigen Stand zurück**.
Optionen: `FORCE=1` (auch ohne Neues neu starten), `RUN_TESTS=1` (vorher die Testsuite laufen lassen, dauert auf dem Pi mehrere Minuten).
Hat sich `install.sh` oder die Paketliste geändert, weist das Update darauf hin: dann einmal `./install.sh` (mit sudo-Passwort).

**Die sudo-Regel** erlaubt `ralf` ausschließlich diese drei Befehle ohne Passwort:

```
ralf ALL=(root) NOPASSWD: /usr/bin/systemctl start ambicam, /usr/bin/systemctl stop ambicam, /usr/bin/systemctl restart ambicam
```

Kein `ALL`, keine Jokerzeichen, kein `apt`, keine Shell. Sie wird vor dem Einspielen mit `visudo -c` geprüft. Pakete installieren darf `ralf` ohne Passwort bewusst
nicht (das wäre gleichbedeutend mit root). Weglassen: `SUDOERS=0 ./install.sh`; entfernen: `sudo rm /etc/sudoers.d/ambicam`.

Nützliche Befehle:

```sh
systemctl status ambicam            # läuft er?
journalctl -u ambicam -f            # Protokoll mitlesen
sudo systemctl restart ambicam      # neu starten
sudo systemctl disable --now ambicam   # nicht mehr beim Start, und jetzt stoppen
```

Mehr dazu (Wiederherstellung, Handbetrieb zum Ausprobieren): [camera/README.md](camera/README.md#raspberry-pi-einrichten-installsh-und-updatesh).

## Die Test-App auf dem TV

Ordner `probe/` (Paketname `dev.ambilight.probe`, App-Name „AmbiLight-Test“, Version 0.2.0). Die App hat **keine eigene Oberfläche, keinen Netzwerkzugriff und keine Aufnahme-Rechte**.
Sie zeigt nur Testbilder, und der Pi startet sie per adb:

| Aufruf (adb) | Wirkung |
|---|---|
| `am start -n dev.ambilight.probe/.PatternActivity --ei pattern 0 --ez caption false` | Vollbild: 0 weiß, 1 schwarz, 2 farbige Ränder (oben rot, rechts grün, unten blau, links gelb) |
| `am start -n dev.ambilight.probe/.PatternActivity --ei color 16711680` | Vollbild in einer Farbe (`0xRRGGBB` als Dezimalzahl; hier Rot) |
| `am start-foreground-service -n dev.ambilight.probe/.OverlayService --ei pattern 0` | dasselbe als **Fenster über der laufenden App** (optional `--ei timeout <s>`, Standard 60) |
| `am start-foreground-service -n dev.ambilight.probe/.OverlayService --ez hide true` | Fenster entfernen |

Von Hand mit der Fernbedienung: Das Vollbild-Testbild wechselt mit ◀ ▶, „Zurück“ beendet es.

**Fenster über der App.** Es bleibt weder fokussiert noch bedienbar; die App darunter (Netflix, YouTube, auch ein Bildschirmschoner) läuft einfach weiter. Gemessen am TCL:
Das Fenster ist zu höchstens **80 % deckend** (Android begrenzt die Deckkraft solcher Fenster; Weiß wird 204 statt 255). Das genügt zum **Finden des hellen Bildschirms**
(Ecken erkennen, an einem laufenden Netflix-Film bestätigt), nicht zum Messen von Schwarz und Farben: Diese Messungen benutzen das deckende Vollbild. Ein berührbares,
voll deckendes Fenster beendete auf diesem TV einen laufenden Bildschirmschoner und wurde deshalb verworfen. Das Fenster entfernt sich nach einer Minute von selbst,
falls der Pi mitten in der Messung ausfällt; solange gemessen wird, frischt der Pi es alle 20 Sekunden auf.
Die Berechtigung „Über anderen Apps anzeigen“ erteilt AmbiCam beim ersten Mal selbst (`appops set dev.ambilight.probe SYSTEM_ALERT_WINDOW allow`).

**Was der TV nicht kann:** Ein **Bildschirmschoner lässt sich ohne Root nicht neu starten** (`cmd dreams` meldet „Must be root“). Im Vollbild-Rückfall bleibt der TV deshalb auf dem
Startbildschirm; der Bildschirmschoner kommt nach der Leerlaufzeit von selbst. **Netflix und Prime Video** starten nach dem Vollbild auf ihrer Startseite und spielen nicht weiter,
YouTube schon. Das Fenster vermeidet das für die Eckenerkennung.

**Bauen und installieren** (JDK 17 oder neuer, Android SDK; den Pfad trägt man in `local.properties` ein: `sdk.dir=C\:/Users/<name>/AppData/Local/Android/Sdk`):

```powershell
.\gradlew.bat :probe:assembleDebug
adb connect 192.168.1.77:5555
adb install -r probe\build\outputs\apk\debug\probe-debug.apk
```

Da die App keinen Starter hat, erscheint sie nicht im Launcher; der Pi findet sie über den Paketnamen. Sie wird nur gebraucht, wenn das Einmessen per adb genutzt wird.

## Fehlersuche

| Beobachtung | Ursache und Abhilfe |
|---|---|
| Dienst startet nicht, „Keine Raspberry-Pi-Kamera gefunden“ | Kamerakabel an beiden Enden prüfen (Pi 5: 22-Pin-Adapter), Pi stromlos stecken; `rpicam-hello --list-cameras`. Der Dienst probiert es 10-mal und gibt dann auf |
| Dienst läuft, aber die Weboberfläche antwortet nicht | `journalctl -u ambicam -n 50`; Läuft noch ein Handstart? Die Kamera lässt sich nur einmal öffnen |
| „Corrupt JPEG data“ im Protokoll (USB-Webcam) | gestörte USB-Verbindung: direkt am Pi, kurzes Kabel, kleinere Auflösung, Format YUYV; AmbiCam filtert die Zeile und zählt sie in der Weboberfläche |
| Weboberfläche über `ambicam.local` zäh, Bilder kommen verspätet | früher hörte der Server nur auf IPv4, der Name hat aber auch eine IPv6-Adresse: der Browser wartete bei jedem Abruf etwa 300 ms, bevor er auf IPv4 auswich (gemessen: 315 ms statt 5 ms). Jetzt hört der Server auf beides; bei einer festen `web_bind`-Adresse (z. B. `127.0.0.1`) bleibt es bei IPv4 |
| Vorschau ruckelt | die Kopfzeile zeigt Bildrate und Aussetzer: „Kamera ruckelt“ = Kamera oder USB-Verbindung; gleichmäßige Rate = Netzwerk zum Browser |
| Einmessen: „TV per adb nicht erreichbar“ / „unauthorized“ | USB-Debugging am TV, IP-Adresse in den Einstellungen; die Abfrage „USB-Debugging zulassen?“ am TV mit „Immer zulassen“ bestätigen (Dienst läuft als `ralf`, der Schlüssel liegt in `~ralf/.android`) |
| „Die Test-App … ist nicht installiert“ | APK installieren (siehe oben) |
| Eckenerkennung: „Weiße Fläche nicht gefunden“ | im Log steht der Grund; im Zweifel in den Einstellungen den Haken „Eckenerkennung als Fenster über der laufenden App“ ausschalten (dann Vollbild) |
| LEDs sitzen auf der falschen Seite | „LED-Seiten prüfen“ und Startecke, Richtung, Versatz einstellen; bei kopfüber hängender Kamera „Kamera hängt kopfüber“ |
| Update schlägt fehl | `update.sh` sagt, ob zurückgenommen wurde und wo die Sicherung liegt; Ursache `journalctl -u ambicam -n 50` |

## Tests

Rund 630 automatische Python-Tests (ohne Kamera, ohne TV, ohne Pi) und der Build der Test-App. Aufruf im Ordner `camera/`:

```powershell
python tests/run_all.py --paho C:\pfad\venv-paho16\Scripts\python.exe --paho C:\pfad\venv-paho21\Scripts\python.exe
```

**Die komplette Suite läuft einmal**, nicht je paho-Version: `tests/run_all.py` startet sie im aktuellen Python und **versteckt dabei `paho-mqtt`**
(auch wenn es installiert ist). So zeigt derselbe Lauf, dass AmbiCam ohne die Bibliothek funktioniert, und alle Tests, die sie brauchen (die
Home-Assistant-Tests), melden sich als übersprungen. Genau diese Tests, die das Skript selbst aus dem Lauf ermittelt (keine Liste zu pflegen),
laufen danach noch einmal in jeder mit `--paho` angegebenen Python-Umgebung. Dort läuft **nur** diese kleine Auswahl, nicht die ganze Suite.
Gebraucht werden zwei Umgebungen, je eine pro unterstützter `paho-mqtt`-Version, weil 1.6 und 2.x sich im Aufruf der Bibliothek unterscheiden
(Raspberry Pi OS bringt je nach Version die eine oder die andere mit):

```powershell
python -m venv venv-paho16; venv-paho16\Scripts\pip install "paho-mqtt==1.6.1"
python -m venv venv-paho21; venv-paho21\Scripts\pip install "paho-mqtt==2.1.0"
```

Weitere Optionen: `--skip-deploy` lässt die langsamen Skript-Tests für `install.sh` und `update.sh` weg (wie `AMBICAM_SKIP_DEPLOY_TESTS=1`),
`--only test_dark_tone ...` führt nur diese Testmodule aus, `--list` zeigt die Tests, die `paho-mqtt` brauchen. Ohne `--paho` laufen die MQTT-Tests
nicht, das Skript weist darauf hin. Der Rückgabewert ist nur 0, wenn alles bestanden hat. Einzelne Dateien lassen sich weiter wie gewohnt
starten (`python -m unittest tests.test_dark_tone`). Worauf die Tests sich stützen:

- **Simulation statt Hardware:** ein simulierter Raum mit TV (Perspektive, Rauschen, Störobjekte), eine Kamera, die Farben verfälscht, ein Ersatz-TV, ein Ersatz-`adb`, ein Test-MQTT-Broker.
- **Die Skripte laufen echt:** `install.sh` und `update.sh` werden in einer Sandbox mit einem echten Git-Repository ausgeführt; `sudo`, `systemctl`, `apt-get`, `visudo` sind Attrappen, die protokollieren.
- **Mutationstest:** Zu den neueren Funktionen wurden absichtlich Fehler eingebaut (z. B. „sudo-Regel erlaubt alles“, „Update ohne Rückfall“), um zu sehen, ob die Tests sie bemerken; Lücken wurden danach geschlossen.
- **Am echten TV geprüft:** das Lesen des Zustands (Standby, Bildschirmschoner, App im Vordergrund), das Fenster über dem Bildschirmschoner und die Messung der Deckkraft aller Testbilder.

```powershell
.\gradlew.bat :probe:assembleDebug :probe:lintDebug
```

## Aufbau des Repositorys

```
camera/                     AmbiCam (Python): läuft auf dem Raspberry Pi
  ambicam/                  das Programm (Pipeline, Kamera-Quellen, Kalibrierung, Weboberfläche, Home Assistant)
  deploy/apt-packages.txt   Paketliste für install.sh
  install.sh, update.sh     Einrichtung und Update des Dienstes auf dem Pi
  tests/                    automatische Tests
  config.example.json       alle Einstellungen mit Vorgaben
  README.md                 ausführliche Anleitung
probe/                      Test-App für den TV (Kotlin): PatternActivity, OverlayService
gradle/, gradlew*, *.kts    Gradle-Wrapper und Build der Test-App
Raspberry Pi Gehäuse/       3D-Druck-Dateien (Pi-Gehäuse, Kamerahalter)
.gitattributes              Shell-Skripte immer mit LF
```

Nicht im Repository: `camera/config.json`, `camera/config.calibration.json` (enthalten Adressen und eventuell Zugangsdaten), `results/` (frühere Messungen mit Bildschirmfotos).

## Sicherheit und Datenschutz

- **Alles bleibt im Haus.** Die Kamera zeigt auf die TV-Wand; Bilder werden weder gespeichert noch verschickt. Nach außen gehen nur Farbwerte an WLED und Messwerte an Home Assistant.
- **Weboberfläche:** lauscht auf Port 8080 im Heimnetz. Mit `web_token` in den Einstellungen verlangt sie ein Zugangs-Token. Nicht ins Internet freigeben.
- **MQTT-Passwort:** steht nur auf dem Pi in `config.json`; die Weboberfläche zeigt es nie an (leeres Feld beim Speichern lässt es unverändert).
- **adb:** Mit der Freigabe am TV kann der Pi den Fernseher fernsteuern. Ohne TV-Adresse in den Einstellungen bleibt die Funktion aus.
- **sudo:** nur die drei Dienst-Befehle (siehe oben). Der Dienst läuft als normaler Benutzer mit `NoNewPrivileges`.
- **Kopierschutz:** Es wird nichts umgangen. Die Kamera filmt das Panel, nicht das Videosignal.

## Stand und Grenzen

**An der echten Hardware bestätigt:**

- **Pi Camera Module 3** am Pi: läuft sehr gut, etwa **48 Bilder pro Sekunde** (Angabe aus dem Betrieb). Die Grenze liegt vermutlich nicht an der Kamera, sondern an der Bildverarbeitung auf dem Pi (rund 16 ms je Bild bei einer Einstellung von 60).
- Kamera-Weg mit **USB-Webcam (Logitech C310)** am Pi: Betrieb von Hand, Weboberfläche, Home-Assistant-Anbindung mit allen Einträgen.
- **`install.sh` auf einem echten Pi:** Die Installation ist durchgelaufen (Dienst, Pakete, sudo-Regel).
- **`update.sh` auf einem echten Pi:** Das Update läuft per SSH ohne Eingabe eines sudo-Passworts durch, die sudo-Regel wirkt also wie vorgesehen.
- **Kamera-Weißabgleich nur auf dem Bildschirm** (an der echten Pi-Kamera, 2026-12-15): Bei 700 µs in 5 Messungen neutral, Rot/Grün 1,002 und Blau/Grün 1,006, Gains 2,18 und 1,50 (vorher 1,53 und 2,80). Das rohe Weiß der Kamera ist 128/127/129 statt vorher 81/166/246. Die Kamera reagiert fast linear auf ihre Gains (ein Gain 16 % höher macht das Verhältnis 17 % höher); das feste Schrittverfahren davor nahm eine Kennlinie mit Gamma 2,2 an und hätte über das Ziel hinausgeschossen. Danach neue Farbkalibrierung: mittlerer Fehler **ΔE 3,3** (vorher 10,1; Nacht 3,1, Dunkel 3,2, Haut 4,5, Pastell 5,2, Natur 6,8).
- **Sensor-HDR der Camera Module 3** (an der echten Kamera, 2026-12-15, Belichtungsreihe von 700 bis 16600 µs und Kalibrierungen bei 1/60, 1/500 und 1/1000 s): **bringt nichts, bleibt aus.** Bei 1/60 s war der Fehler ΔE 21,3 (Rot und Blau am Anschlag), bei 1/500 s 7,85, bei 1/1000 s 4,06; ohne HDR bei 1/1000 s **3,47** und 43 statt 30 Bildern pro Sekunde. Mit mehr Verstärkung wird HDR schlechter (2,0: ΔE 6,28, Pastell 15,8, „Grau 224“ und „Weiß“ messen 163 und 164). Die Option bleibt, Standard ist aus; die Kalibrierung warnt bei HDR und hohem Fehler, ein zweites Farbmodell (Helligkeits-Verstärkung) wird bei Bedarf automatisch gewählt.
- **Verstärkung ohne HDR** (1/1000 s, 2026-12-15, jeweils neu kalibriert): 1,12 bis 2,0 geben denselben Fehler (ΔE 3,42 bis 3,51), mehr Verstärkung bringt aber doppelt so viel Signal im Dunkeln (Grau 32: 8 → 16), dafür liegt Weiß bei 2,0 schon bei 205 von 255. Empfehlung **1,5 bis 1,75**. Ein reicheres Farbmodell war an denselben Messungen schlechter (ΔE 3,95 bis 4,50), die Grenze sind satte Randfarben (Rot ΔE etwa 10).
- **Sicherungen der Kalibrierung** mit Datum und Uhrzeit (`config.backups/`, Liste und „Wiederherstellen“ auf der Seite): bei den Messreihen am Pi angelegt; sie machen den Vergleich verschiedener Einstellungen ohne neue Messung möglich.
- **TV-Bildverarbeitung:** Der TCL hellt dunkle Vollbild-Referenzfarben sichtbar auf, obwohl die Test-App genau die gesendeten Werte malt (adb-Screenshot stimmt). Vor der Kalibrierung KI-Bildqualität, Lichtsensor, dynamischen Kontrast und Local Dimming ausschalten (siehe [camera/README.md](camera/README.md#farben-automatisch-kalibrieren)).
- **Dienst und Python auf dem Pi:** `systemctl status ambicam` zeigt „enabled“ und „active (running)“ mit **Python 3.13**, auch nach einem Neustart des Pi (am PC getestet ist mit 3.12). Verbindungen, die ein Browser zurücksetzt, schrieben früher einen langen Traceback ins Journal; das ist jetzt still.
- **Ecken automatisch erkennen** über ein weißes Fenster auf einem **laufenden Netflix-Film**: Der Film läuft weiter, die Kamera findet den Bildschirm („TV zeigt Weiß, kurze Belichtung 1/2000 s“).
- Lesen des TV-Zustands, Fenster über dem Bildschirmschoner (er läuft weiter), Wiederherstellung von Standby und YouTube im Vollbild.

**Noch nicht an der echten Hardware geprüft:**

- die **LED-Kalibrierung** (Wandlicht um den TV, Korrektur der LED-Farben): nur in der Simulation mit einem bläulichen, nichtlinearen Streifen und Kamerarauschen getestet; ob die Wand bei dir genug Licht bekommt, zeigt die erste Messung

- das Aus- und Wiedereinschalten der Pi-Kamera durch den Schalter „AmbiCam“ (im Betrieb noch nicht ausprobiert)
- vom Pi-Betrieb nur grob bestätigt: `install.sh` „hat geklappt“ und `update.sh` läuft ohne Passwortabfrage; nicht einzeln geprüft ist der Rückfall bei einem fehlgeschlagenen Update
- Spiegelungen und Verzögerung im Wohnzimmer; die Farbtreue im Film (an der echten Kamera sinkt der Farbfehler bei Vollbild-Referenzfarben von etwa ΔE 7,2 auf 3,5; bei gemischtem Bildinhalt kann ein TV anders aussehen)
- das Fenster über **Prime Video und Disney+** (Netflix ist bestätigt) und die verschlankte Test-App 0.2.0 auf dem TV (installiert ist noch die Vorgängerversion mit denselben Testbildern)
- wie viel Strom und Wärme das Abschalten der Kamera spart (nicht gemessen)

**Bekannte Grenzen:** Reflexe im Bildschirm (Lampen, Fenster) verfälschen dunkle Szenen etwas; die Kette Kamera → Pi → WLAN → LED hat eine Verzögerung, die ich nicht gemessen habe (geschätzt 60 bis 120 ms);
Netflix und Prime starten nach den Vollbild-Messungen neu, das Fenster der Eckenerkennung vermeidet das; ein Bildschirmschoner kommt nach einem Vollbild-Test erst nach der Leerlaufzeit zurück.

## Herkunft

Das Konzept (Randzonen, Filmbalken-Erkennung, WLED-Realtime) ist an [quiet-ambilight](https://github.com/charlyschulte/quiet-ambilight) (MIT) angelehnt;
als Vergleich für Glättung und Home-Assistant-Anbindung diente [HyperHDR](https://github.com/awawa-dev/HyperHDR). Der Code hier ist neu geschrieben.
