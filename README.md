# TCL-WLED-AmbiLight

Ziel: ein Ambilight für den TCL Q7C (Google TV), das die Farben am Bildrand an ein
externes [WLED](https://kno.wled.ge/) schickt. Die Idee stammt aus
[quiet-ambilight](https://github.com/charlyschulte/quiet-ambilight) (Samsung Tizen).

Dort liest ein Dienst das Videobild über private Samsung-Bibliotheken. Unter Android
gibt es das nicht. Vor dem eigentlichen Projekt klärt dieses Repository deshalb eine
Frage: **Über welchen Weg kommt eine App auf diesem Fernseher an das Bild, vor allem
an das des HDMI-Eingangs?**

> **Ergebnis:** Auf dem TCL kommt keine App an HDMI- oder DRM-Video (Netflix, Prime
> Video, Disney+). Details stehen weiter unten unter „Ergebnis auf dem Q7C“. Der weitere
> Weg ist deshalb ein **Kamera-Ambilight**: eine Kamera an der gegenüberliegenden Wand,
> ein Raspberry Pi und WLED. Siehe [camera/README.md](camera/README.md). Die Test-App
> unten liefert dafür die Testbilder (Weiß, Schwarz, farbige Ränder).

## Was getestet wird

| Weg | Wie | Wer nimmt auf |
|---|---|---|
| `screencap` | Bildschirmfoto der Android-Shell | adb-Skript |
| `screenrecord` | Bildschirmvideo der Android-Shell (läuft über den Video-Encoder) | adb-Skript |
| **Standard** | Bildschirmaufnahme (MediaProjection) → ImageReader RGBA | Test-App |
| **Enc-RGBA** | wie Standard, Puffer zusätzlich als „für Video-Encoder“ markiert | Test-App |
| **Enc-YUV** | wie Enc-RGBA, aber im YUV-Format | Test-App |
| **Codec** | Bildschirmaufnahme → H.264-Encoder → Decoder → YUV | Test-App |

Viele Fernseher legen Video auf eine eigene Hardware-Ebene, die die normale
Bildschirmaufnahme nicht sieht. Die Varianten mit Encoder-Markierung und der
Codec-Weg können den Compositor dazu bringen, diese Ebene trotzdem mitzunehmen.
Ob das beim Q7C klappt, zeigt nur der Test.

Getestet wird je Quelle: **Startbildschirm**, **HDMI-Eingang**, **App-Video**
(YouTube, ohne DRM). Netflix und andere DRM-Apps lassen sich in der Test-App
manuell prüfen. Dort ist ein schwarzes Bild zu erwarten.

Während des Tests schickt die App die Randfarben live an WLED. Leuchtet die LED-Kette
passend zum Bild, sieht der gerade aktive Modus das Bild.

## Vorbereitung am Fernseher

1. **Entwickleroptionen einschalten:** Einstellungen → System → Info →
   „Android TV-Betriebssystem-Build“ siebenmal anklicken.
2. **Debugging einschalten:** Einstellungen → System → Entwickleroptionen →
   „USB-Debugging“. TCL-Google-TVs nehmen adb dann übers Netzwerk auf Port 5555 an.
3. **IP-Adresse notieren:** Einstellungen → Netzwerk und Internet → aktives Netzwerk.
4. Eine **HDMI-Quelle** anschließen und ein farbiges, bewegtes Bild abspielen
   (kein Standby, kein schwarzer Bildschirm).
5. WLED läuft im selben Netz. Unter *Config → Sync Interfaces* muss
   „Realtime → Receive UDP realtime“ aktiv sein (Standard).

## Automatischer Test (empfohlen)

```powershell
.\tools\probe.ps1 -Tv 192.168.1.80
```

Beim ersten Verbinden fragt der Fernseher „USB-Debugging zulassen?“. Das bitte mit
„Immer zulassen“ bestätigen. Der Durchlauf dauert etwa drei Minuten und schaltet
dabei selbst zwischen Startbildschirm, HDMI und YouTube um.

| Parameter | Bedeutung |
|---|---|
| `-HdmiPort 1` | HDMI-Anschluss; das Skript ruft ihn über die TV-Input-Adresse auf (Tastencodes ignoriert der TCL) |
| `-WledHost 192.168.1.50` | WLED-Adresse, damit die LED-Kette während des Tests mitläuft |
| `-Leds 30,50,30,50` | LEDs oben, rechts, unten, links |
| `-Step inventory\|shell\|app` | nur einen Teil ausführen |
| `-SecondsPerSource 25` | Testdauer je Quelle (alle 5 s wechselt der Modus) |

Ergebnisse landen in `results\<Zeitstempel>\`:

- `inventory.csv`, `getprop.txt`, `services.txt`, `tv_input.txt`: Chip, Firmware, Dienste
- `<quelle>-screencap.png`, `<quelle>-screenrecord.png`: was die Shell sieht
- `<quelle>-surfaceflinger.txt`: Ebenen des Compositors (HDMI als `SIDEBAND`? als sicher markiert?)
- `files\summary.json`, `files\samples.csv`, `files\thumbs\`: Ergebnisse der Test-App

## Manueller Test in der App

```powershell
adb connect 192.168.1.80:5555
```
```powershell
adb install -r -g probe\build\outputs\apk\debug\probe-debug.apk
```
```powershell
adb shell appops set dev.ambilight.probe PROJECT_MEDIA allow
```

Die dritte Zeile erlaubt die Bildschirmaufnahme ohne Dialog, den manche
TCL-Firmwares nicht anzeigen. Danach am TV unter Apps **AmbiLight-Test** öffnen:

1. WLED-Adresse und LED-Anzahl eintragen und mit **LED-Seiten prüfen** die Zuordnung
   kontrollieren: oben rot, rechts grün, unten blau, links gelb, LED 1–3 weiß.
2. „Ich teste gerade“ auf die Quelle stellen, z. B. *HDMI-Eingang*.
3. **Test starten**, zur Quelle wechseln, 30 s warten, zurück in die App.
4. Die Tabelle zeigt je Quelle und Modus das Ergebnis, darunter das hellste
   Vorschaubild je Modus.

Bilder, die entstehen, solange die Test-App selbst sichtbar ist, werden als
„App-UI“ erfasst und nicht gewertet.

## Ergebnisse deuten

| Ergebnis | Bedeutung |
|---|---|
| BILD SICHTBAR | mindestens die Hälfte der Bilder hatte sichtbaren Inhalt |
| TEILWEISE | nur einzelne Bilder, oft nur Einblendungen wie Lautstärke oder Eingangsname |
| SCHWARZ | Bilder kommen an, sind aber schwarz: Die Ebene wird ausgeblendet |
| KEINE BILDER | der Compositor liefert gar nichts, typisch für eine Hardware-Ebene |

Was daraus folgt:

- **HDMI in einem App-Modus sichtbar:** Ein Android-Ambilight auf dem TV ist machbar.
  Dieser Modus wird die Grundlage der richtigen App.
- **HDMI nur bei `screenrecord` sichtbar:** Der Encoder-Weg funktioniert grundsätzlich.
  Dann am Codec-Modus weiterarbeiten.
- **HDMI überall schwarz:** Auf dem TV selbst ist HDMI nicht abgreifbar. Für HDMI-Quellen
  bleibt der externe Weg: HDMI-Splitter → USB-Grabber → Raspberry Pi mit HyperHDR → WLED.

## Ergebnis auf dem Q7C (08.12.2026)

Gerät: TCL Smart TV Pro `G08`, MediaTek MT9689 (Plattform `merak`), Android 14,
Firmware AU02. Quelle an HDMI 1: Apple TV über einen AV-Receiver.

| Quelle | screencap | screencap `-s 1/2` | screenrecord | Standard | Enc-RGBA | Enc-YUV | Codec |
|---|---|---|---|---|---|---|---|
| Startbildschirm | sichtbar | leer | sichtbar | sichtbar | sichtbar | – | sichtbar |
| HDMI 1 | leer | leer | schwarz | schwarz | nur TCL-Einblendung | – | nur TCL-Einblendung |
| YouTube | sichtbar | leer | sichtbar | sichtbar | sichtbar | – | sichtbar |
| Netflix | leer | – | – | Video schwarz | Video schwarz | – | Video schwarz |
| Prime Video | Menü sichtbar, Video schwarz | – | – | Menü sichtbar, Video schwarz | Menü sichtbar, Video schwarz | – | Menü sichtbar, Video schwarz |
| Disney+ | Startbild sichtbar, Video leer | – | – | Startbild sichtbar, Video schwarz | Startbild sichtbar, Video schwarz | – | Startbild sichtbar, Video schwarz |

- **Das HDMI-Bild ist für Apps nicht erreichbar.** SurfaceFlinger führt es als
  `SIDEBAND`-Ebene (3840×2160), die an jeder Bildschirmaufnahme vorbeiläuft.
- Die TCL-eigene Option `screencap -s 1` (Video-Ebene) blockt der Dienst
  `tcl-screencontrol-cap` mit `PERMISSION_DENIED`, auch für die adb-Shell und auch
  auf dem Startbildschirm.
- Es gibt einen MediaTek-Capture-Dienst (`vendor.mediatek.hardware.capture.ICapture`).
  Er ist aber nur für Systemprozesse gedacht.
- **Video aus TV-Apps ohne DRM** (YouTube) sieht schon der Standard-Modus. Gemessen
  wurden nur 1–9 Bilder/s; das müsste eine richtige App noch verbessern.
- Enc-YUV ist unbrauchbar: Der Compositor liefert RGBA statt YUV.
- **Video aus Netflix, Prime Video und Disney+ ist in jedem Modus schwarz.** Sichtbar
  sind nur Menüs und Startbilder. Die Apps spielen über den geschützten Videopfad ab
  (Widevine L1). SurfaceFlinger markiert die Videoebenen als sicher, bei Netflix
  zusätzlich als `SIDEBAND`. `screencap` liefert bei laufendem DRM-Video keine Datei.
  Eine App auf dem Fernseher kann diese Inhalte nicht für ein Ambilight auswerten.

Rohdaten: `results\run1` (Inventur und Shell-Tests), `results\run2` (Test-App),
`results\run4` (Netflix, Prime Video, Disney+).

### Messwerte der Bildverarbeitung (ohne Root)

Gesucht waren zusammengefasste Messwerte nach der Entschlüsselung, wie sie Samsung
(PPI) oder Philips (Ambilight) nutzen. Der Kopierschutz wurde dabei nicht angetastet.

| Quelle | Erreichbar über adb-Shell | Ergebnis |
|---|---|---|
| TCL-Dienst `tcl_tv_display`: `getLocalDimmingRow/Col/Data` (Transaktion 132/133/134) | ja | 36 × 20 = 720 Zonen, aber alle Werte 0 (Startbildschirm und YouTube) |
| MediaTek-Treiber `/sys/devices/platform/mediatek-drm-tv-kms/Localdimming/*` | nein | SELinux verweigert das Lesen |
| MediaTek `vendor.mediatek.hardware.pq.IPq` (`dumpsys --dump`) | ja | keine Werte, nur Kopfzeile |
| MediaTek `vendor.mediatek.hardware.capture.ICapture` (`screencap -s 1`) | nein | TCL `screencontrol` blockt mit `PERMISSION_DENIED` |

Selbst gefüllte Local-Dimming-Daten wären nur Helligkeiten der Hintergrundbeleuchtung,
keine Farben. Ohne Root gibt dieser TV keine nutzbaren Bildmesswerte heraus.
Rohdaten: `results\pq`.

## Bauen

Benötigt werden JDK 17 oder neuer sowie das Android SDK. Den Pfad zum SDK trägt man in
`local.properties` ein (`sdk.dir=C\:/Users/<name>/AppData/Local/Android/Sdk`).

```powershell
.\gradlew.bat :probe:assembleDebug :probe:testDebugUnitTest
```

Die APK liegt danach unter `probe\build\outputs\apk\debug\probe-debug.apk`.

## Aufbau

```
probe/src/main/kotlin/dev/ambilight/probe/
  core/            plattformunabhängig, mit Unit-Tests: Randzonen, LED-Zuordnung,
                   Bildanalyse, YUV→RGB, WLED-Pakete (DRGB/DNRGB)
  CaptureModes.kt  die vier Aufnahmewege
  ProbeService.kt  Vordergrunddienst: eine VirtualDisplay, Modi im Wechsel
  ResultStore.kt   summary.json, samples.csv, Vorschaubilder
  MainActivity.kt  Bedienung per Fernbedienung, Steuerung per adb
tools/probe.ps1    automatischer Test per adb
```

Die Teile in `core/` sind so geschrieben, dass sie in die spätere Ambilight-App
übernommen werden können.

## Datenschutz

Die App sendet nur Farbwerte per UDP an die eingetragene WLED-Adresse. Vorschaubilder
und Messwerte bleiben im App-Ordner auf dem Fernseher bzw. in `results\` auf dem PC.
`results\` ist in `.gitignore` eingetragen.

## Herkunft

Das Konzept (Randzonen, Letterbox-Erkennung, WLED-Realtime) ist an
[quiet-ambilight](https://github.com/charlyschulte/quiet-ambilight) (MIT) angelehnt.
Der Code hier ist neu geschrieben.
