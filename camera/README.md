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

## WLED vorbereiten

- **LED-Anzahl:** Unter *Config → LED Preferences* die Zahl auf 200 stellen.
- **Echtzeit-Empfang:** Unter *Config → Sync Interfaces → Realtime* muss „Receive UDP
  realtime“ aktiv sein (Standard). Die Software sendet DRGB auf Port 21324; 200 LEDs
  passen in ein einziges Paket.
- **Feste Adresse:** Dem ESP32 im Router eine feste IP-Adresse geben.

## Raspberry Pi einrichten

1. Raspberry Pi OS Lite (64 Bit) mit dem Raspberry Pi Imager auf die Karte schreiben.
   Dabei gleich WLAN, Benutzer und SSH einrichten.
2. Kamera anschließen und prüfen:
   ```sh
   rpicam-hello --list-cameras
   ```
3. Pakete installieren (alles aus Raspberry Pi OS, kein pip nötig):
   ```sh
   sudo apt update && sudo apt install -y python3-picamera2 python3-opencv python3-numpy python3-paho-mqtt adb
   ```
   `python3-paho-mqtt` wird nur für Home Assistant gebraucht, `adb` nur für das
   Ein-Knopf-Einmessen.
4. Den Ordner `camera/` aus diesem Projekt nach `~/ambicam` kopieren, zum Beispiel vom PC aus:
   ```powershell
   scp -r camera pi@ambicam.local:ambicam
   ```
5. Erster Start von Hand:
   ```sh
   cd ~/ambicam && python3 -m ambicam --config ~/ambicam/config.json
   ```
   Die Weboberfläche ist dann unter `http://<pi-adresse>:8080/` erreichbar.
6. Autostart einrichten:
   ```sh
   sudo cp ~/ambicam/deploy/ambicam@.service /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now ambicam@$USER
   ```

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
3. Schwarzwert und Weißabgleich aus denselben beiden Bildern bestimmen.
4. Selbsttest mit den farbigen Rändern. Hängt die Kamera kopfüber, korrigiert AmbiCam
   die Ecken selbst.
5. TV zurück auf den Startbildschirm, bzw. wieder in den Standby, wenn er aus war.

Einrichtung:
- Am TV unter *Entwickleroptionen* „USB-Debugging“ einschalten (wie für die Tests).
- In der Weboberfläche unter **Ein-Knopf-Einmessen** die TV-Adresse eintragen
  (z. B. `192.168.1.77`).
- **„Alles automatisch einmessen“** drücken. Beim ersten Mal fragt der TV
  „USB-Debugging zulassen?“. Mit **„Immer von diesem Computer zulassen“** bestätigen und
  noch einmal starten.

Die Test-App „AmbiLight-Test“ muss auf dem TV installiert sein; sie zeigt die Testbilder.
Den Knopf gibt es auch in Home Assistant („Automatisch einmessen“).

**Zur Sicherheit:** Mit dieser Freigabe kann der Pi den Fernseher vollständig fernsteuern.
Der Schlüssel dafür liegt auf dem Pi unter `~/.android/`. Wer das nicht möchte, misst
von Hand ein (siehe unten) und lässt die TV-Adresse leer.

### Farben automatisch kalibrieren

Der einfache Weiß-/Schwarzabgleich stellt nur zwei Punkte ein. Bei Pastelltönen und
Hauttönen, auf die das Auge besonders achtet, liegt eine Kamera damit oft daneben:
Sie mischt Farben (ein Rot enthält etwas Grün), staucht die Mitteltöne und hat andere
Farbprimärwerte als der TV. **„Farben automatisch kalibrieren (per adb)“** misst das aus:

1. Der Pi zeigt per adb nacheinander **36 einfarbige Referenzfarben** auf dem TV:
   - 11 Graustufen von Schwarz bis Weiß
   - die 6 Grund- und Mischfarben (Rot, Grün, Blau, Cyan, Magenta, Gelb)
   - 4 dunkle bzw. kräftige Farben (Dunkelrot, Dunkelgrün, Dunkelblau, Orange)
   - 2 Naturfarben (Himmelblau, Blattgrün)
   - **6 Pastelltöne** (Rosa, Hellblau, Mint, Flieder, Pfirsich, Gelb)
   - **7 Hauttöne** von sehr hell bis sehr dunkel
2. Die Kamera misst jede Farbe (Mittelwert aus mehreren Bildern). Das dauert etwa 1 Minute.
3. Aus den Paaren „gesendet / gemessen“ entsteht eine **Umrechnung**: eine Kennlinie je
   Farbkanal (aus den Graustufen) und eine 3×3-Farbmatrix (aus allen Farben, Haut- und
   Pastelltöne stärker gewichtet). Sie rechnet „was die Kamera sieht“ in „was der TV
   gesendet hat“ um. Zum Schluss wird noch einmal Weiß gemessen, um zu prüfen, dass
   sich währenddessen die Helligkeit nicht verändert hat.

**Wie gut es ist, steht in der Weboberfläche:** Dort erscheint die Tabelle aller
Farben mit Farbfeldern (gesendet / Kamera roh / korrigiert) und dem Farbabstand **ΔE**
vorher und nachher (unter 3 ist kaum sichtbar, unter 6 gut). „Nachher“ ist ein ehrlicher
Wert: Jede Farbe wird einmal weggelassen, das Profil wird aus den übrigen berechnet und
muss die weggelassene vorhersagen. So fällt ein Profil auf, das nur die Messfarben
auswendig gelernt hat. Bringt das Profil keinen spürbaren Gewinn (weniger als 10 % weniger
Fehler), wird es nicht übernommen.

Nach der Kalibrierung setzt AmbiCam die **Sättigung auf 1,0** (vorher 1,25). Die
Anhebung gleicht eine verwaschene Kamera aus, das erledigt das Profil jetzt genauer.
Wer die Farben kräftiger möchte, kann sie wieder erhöhen. Mit **„Farbprofil verwenden“**
lässt sich das Profil ausschalten, **„Farbprofil löschen“** entfernt es. Dann gilt
wieder der einfache Weiß-/Schwarzabgleich.

Voraussetzungen und Hinweise:
- **Ecken zuerst:** Die Ecken werden dabei gleich mit eingemessen (Weiß/Schwarz-Bild).
- **TV-Bildmodus festlegen:** Am TV einen festen Bildmodus wählen und den
  **Helligkeitssensor** sowie den **dynamischen Kontrast** ausschalten. Sonst ändert der
  TV die Helligkeit während der Messung. Das Profil gilt für den eingestellten Modus.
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

### Ecken automatisch erkennen (ohne adb)

**„Ecken automatisch erkennen“** findet den Bildschirm auf zwei Wegen:
- **TV ausgeschaltet, Raum hell:** Der TV ist die schwarze 16:9-Fläche vor der hellen
  Wand. Lautsprecher, Bilderrahmen, Fenster und Möbel fallen durch die Prüfung auf
  Seitenverhältnis und rechte Winkel.
- **TV zeigt das weiße Testbild:** Das klappt auch abends im dunklen Raum.

### Warnung „Kamera verschoben“

Alle 30 Sekunden prüft AmbiCam, ob der TV noch dort ist, wo die gespeicherten Ecken
liegen. Das geht, solange der TV aus und der Raum hell ist. Weichen die Ecken zweimal
hintereinander um mehr als 2 % der TV-Breite ab, erscheinen „Kamera verschoben?“ in der
Weboberfläche und „Kamera verschoben“ in Home Assistant. Dann einfach neu einmessen.
Abschalten lässt sich die Prüfung unter **Ein-Knopf-Einmessen und Überwachung**.

### Von Hand

Die Testbilder zeigt die Test-App auf dem TV: **AmbiLight-Test → „Testbilder für die
Kamera“**, mit ◀ ▶ blättern. Per adb geht es auch:
`adb shell am start -n dev.ambilight.probe/.PatternActivity --ei pattern 0`
(0 = Weiß, 1 = Schwarz, 2 = farbige Ränder). Eine einzelne Farbe zeigt
`--ei color 16744448` (die Zahl ist `R·65536 + G·256 + B`, hier Orange 255/128/0).

1. **LEDs:** wie oben.
2. **Bildschirmecken:** **„Ecken automatisch erkennen“**, oder die vier Ecken anklicken,
   auf **„Zoom auf Bildschirm“** gehen, die Punkte genau auf die Ecken ziehen und
   **„Ecken übernehmen“** drücken.
3. **Belichtung:** Bei weißem Bild die Verstärkung so wählen, dass das entzerrte Bild
   hell, aber nicht überstrahlt ist. Die Belichtungszeit bleibt bei 8333 µs (1/120 s).
   Das passt zur Bildfrequenz des TV und vermeidet Streifen.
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

## Home Assistant

AmbiCam meldet sich per **MQTT Discovery** selbst bei Home Assistant an.

1. In Home Assistant einen MQTT-Broker einrichten (z. B. das Add-on „Mosquitto broker“)
   und die MQTT-Integration hinzufügen.
2. In der AmbiCam-Weboberfläche unter **Home Assistant (MQTT)** „MQTT aktiv“ setzen.
   Dazu Broker-Adresse, Port (1883, mit TLS meist 8883), Benutzer und Passwort eintragen
   und speichern. Oben erscheint „Home Assistant verbunden“.
3. In Home Assistant taucht das Gerät **AmbiCam** auf, mit:
   - **Ambilight** (an/aus) und **Helligkeit** (0–100 %)
   - **Glättung** (Verfahren) und **Glättungszeit**
   - **Sättigung** und **Filmbalken erkennen** (unter Konfiguration)
   - **LED-Seiten prüfen** und **Automatisch einmessen** (Knöpfe)
   - **Diagnose:** Kamera-Bildrate, Ausgaberate, Verarbeitungszeit, „WLED erreichbar“,
     „Kamera verschoben“ und „Letzter Fehler“

Änderungen wirken in beide Richtungen: Was man in Home Assistant einstellt, landet in
der Weboberfläche und in `config.json`, und umgekehrt. Fällt der Pi aus, zeigt Home
Assistant das Gerät als „nicht verfügbar“ (Last Will). Das MQTT-Passwort zeigt die
Weboberfläche nie an. Ein leeres Passwortfeld beim Speichern lässt es unverändert,
„Passwort löschen“ entfernt es.

Ein Automationsbeispiel für Home Assistant: Ambilight einschalten, wenn der Fernseher
angeht, und ausschalten, wenn er ausgeht. Die Entitätsnamen sind Beispiele; der
TV-Name hängt davon ab, wie der Fernseher in Home Assistant eingebunden ist.

```yaml
alias: Ambilight folgt dem Fernseher
triggers:
  - trigger: state
    entity_id: media_player.wohnzimmer_tv
actions:
  - action: >-
      switch.turn_{{ 'off' if trigger.to_state.state in ['off', 'standby', 'unavailable'] else 'on' }}
    target:
      entity_id: switch.ambicam_ambilight
```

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
python -m unittest discover -s tests
```

## Aufbau

| Datei | Inhalt |
|---|---|
| `ambicam/layout.py` | LED-Kette um den TV, Zuordnung LED → Randzone |
| `ambicam/geometry.py` | Entzerrung über die vier Ecken; Erkennung des Bildschirms (TV aus, weiß, Differenzbild) |
| `ambicam/calibration.py` | Ein-Knopf-Einmessen und Farbkalibrierung: TV-Steuerung per adb, Messung, Selbsttest |
| `ambicam/colorprofile.py` | Referenzfarben, Anpassung (Kennlinien + Farbmatrix), Fehlermessung mit Auslassen je einer Farbe |
| `ambicam/colors.py` | Zonenmittel, Schwarzwert, Weißabgleich, Sättigung |
| `ambicam/smoothing.py` | Glättung (Feder, adaptiv, exponentiell) und Flackerschutz |
| `ambicam/homeassistant.py` | Home Assistant per MQTT Discovery |
| `ambicam/letterbox.py` | Erkennung von Filmbalken (21:9), damit die LEDs dem sichtbaren Bild folgen |
| `ambicam/wled.py` | WLED-Echtzeitpakete (DRGB/DNRGB) und Abfrage von `/json/info` |
| `ambicam/sources.py` | Pi-Kamera (feste Belichtung, Weißabgleich, Fokus), USB/Video, Simulation |
| `ambicam/pipeline.py` | Kamera-Schleife (Zielfarben) und Ausgabetakt (Glättung → WLED) |
| `ambicam/web.py`, `static/index.html` | Weboberfläche |

## Stand

- **Am PC getestet:**
  - 78 automatische Tests, darunter ein Durchlauf von der simulierten Kamera bis zum
    UDP-Paket.
  - Farbkalibrierung: Im Simulator mit einer Kamera, die Farben mischt und Mitteltöne
    staucht, sinkt der mittlere Farbfehler von ΔE 7,1 auf 0,7, bei Hauttönen von 6,9 auf
    0,6. Das wurde auch an fünf Farben geprüft, die nicht in der Kalibrierung vorkamen.
    Das ist ein Bestwert, weil die simulierte Kamera genau so verfälscht, wie das Modell es
    ausgleichen kann. Eine echte Kamera ist unordentlicher.
  - Ecken-Erkennung, Verschiebe-Warnung und Ein-Knopf-Einmessen: mit simuliertem Raum
    und TV, mit Störobjekten (schwarzer Lautsprecher, dunkles Bild, Sideboard, Kabel)
    und mit kopfüber hängender Kamera. Die adb-Steuerung ist mit einem Ersatzprogramm
    statt echtem adb getestet.
  - Die Erkennung „TV aus“ an einem Handyfoto des echten Wohnzimmers aus Sicht der
    späteren Kamera: Sie fand den TV als einzigen Kandidaten. Das Foto ist nicht Teil
    des Projekts.
  - Alle Glättungsverfahren, Flackerschutz, Lebenszeichen und das Abschalten ohne
    Kamerabild.
  - Die MQTT-Anbindung mit paho-mqtt 1.6 und 2.1, wie sie die beiden aktuellen Raspberry
    Pi OS mitbringen, über einen Test-Broker. Ein zweiter Client übernimmt dabei die
    Rolle von Home Assistant.
  - Die Weboberfläche im Browser: Die Kalibrierung per Klicken und Ziehen trifft die Ecken
    auf etwa 1 Pixel. Eine Verarbeitung dauert unter 1 ms je Bild.
- **Noch nicht getestet:**
  - die echte Pi-Kamera (`PiCameraSource`)
  - Farbtreue, Spiegelungen und Verzögerung im echten Raum
  - eine echte Home-Assistant-Installation mit Mosquitto
  - das Ein-Knopf-Einmessen und die Farbkalibrierung mit echtem adb und echtem TV
    (die TV-App mit den einfarbigen Referenzfarben ist gebaut und installiert, aber die
    Farben habe ich auf dem Bildschirm noch nicht angesehen)
  - wie groß der Gewinn bei einer echten Pi-Kamera wird

  Das geht erst mit der Hardware.
