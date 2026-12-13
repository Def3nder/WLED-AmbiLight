#!/usr/bin/env bash
#
# Einrichtung von AmbiCam auf dem Raspberry Pi (einmalig, mehrfach aufrufbar):
#   1. Pakete installieren, die fehlen (deploy/apt-packages.txt: OpenCV, NumPy, picamera2, adb, v4l-utils, ...)
#   2. den Benutzer in die Gruppe "video" aufnehmen (Zugriff auf die Kamera)
#   3. /var/lib/ambicam anlegen (Einstellungen und Kalibrierung, außerhalb des Repositorys: ein Update überschreibt sie nie)
#      und vorhandene Dateien aus dem alten Handbetrieb (~/ambicam/config*.json) übernehmen
#   4. systemd-Dienst "ambicam" anlegen und für den Systemstart anmelden: nach jedem Neustart des Pi läuft AmbiCam von selbst
#   5. sudo-Regel /etc/sudoers.d/ambicam: der Benutzer darf NUR den Dienst ambicam ohne Passwort starten, stoppen und neu starten
#      - damit läuft ./update.sh auch per ssh ohne Passworteingabe
#   6. Dienst starten und prüfen, ob die Weboberfläche antwortet
#
# Das Skript ist mehrfach aufrufbar: vorhandene Einstellungen und Kalibrierung bleiben unverändert.
# Nach einem Update dieses Skripts:  cd /opt/ambicam/camera && git pull --ff-only && ./install.sh
#
# Vorher (als ralf auf dem Pi):
#   sudo install -d -o ralf -g ralf /opt/ambicam
#   git clone https://github.com/Def3nder/WLED-AmbiLight.git /opt/ambicam
#   cd /opt/ambicam/camera && ./install.sh          # oder: bash install.sh, falls das Skript nicht ausführbar ist
#
# Aufruf als normaler Benutzer (nicht root). Optional:
#   SUDOERS=0 ./install.sh      keine sudo-Regel anlegen (update.sh fragt dann nach dem sudo-Passwort)
#   SKIP_APT=1 ./install.sh     keine Pakete installieren (z. B. ohne Internet)
#   SERVICE=ambicam STATE_DIR=/var/lib/ambicam ./install.sh   (die Vorgaben)

set -Eeuo pipefail
IFS=$'\n\t'

readonly CAMERA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SERVICE="${SERVICE:-ambicam}"
readonly STATE_DIR="${STATE_DIR:-/var/lib/ambicam}"
readonly BACKUP_DIR="${BACKUP_DIR:-/var/backups/ambicam}"
readonly UNIT_FILE="${UNIT_DIR:-/etc/systemd/system}/${SERVICE}.service"
readonly SUDOERS_FILE="${SUDOERS_DIR:-/etc/sudoers.d}/${SERVICE}"
readonly SUDOERS="${SUDOERS:-1}"
readonly SKIP_APT="${SKIP_APT:-0}"
readonly LEGACY_DIR="${LEGACY_DIR:-$HOME/ambicam}"
readonly PACKAGES_FILE="$CAMERA_DIR/deploy/apt-packages.txt"
readonly DEFAULT_PORT=8080
readonly HEALTH_TRIES="${HEALTH_TRIES:-15}"
readonly HEALTH_INTERVAL="${HEALTH_INTERVAL:-2}"
# Einstellungen und Kalibrierung (siehe camera/README.md, "Wo AmbiCam seine Daten ablegt")
readonly CONFIG_FILES=(config.json config.calibration.json)

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

fail() {
  log "FEHLER: $*" >&2
  exit 1
}

on_error() {
  local exit_code=$?
  log "FEHLER: Schritt in Zeile ${BASH_LINENO[0]} fehlgeschlagen (Exit-Code ${exit_code})." >&2
  log 'Das Skript ist wiederholbar: nach der Korrektur einfach erneut aufrufen.' >&2
  exit "$exit_code"
}
trap on_error ERR

# Wert eines Schlüssels aus der JSON-Einstellung (Zahl oder Text, einfache Fälle genügen: die Datei schreibt AmbiCam selbst).
json_value() {
  [[ -r "$2" ]] || return 0   # noch keine Datei (frische Installation): kein Wert, aber auch kein Fehler
  { sed -n "s/^[[:space:]]*\"$1\":[[:space:]]*\"\{0,1\}\([^\",]*\)\"\{0,1\},\{0,1\}[[:space:]]*$/\1/p" "$2" | head -n 1; } || true
}

for command in git python3 sudo systemctl; do
  command -v "$command" >/dev/null 2>&1 || fail "Benötigtes Programm fehlt: $command"
done

[[ ${EUID} -ne 0 ]] || fail 'Bitte als normaler Benutzer (z. B. ralf) starten, nicht als root.'
[[ "$SUDOERS" =~ ^[01]$ ]] || fail 'SUDOERS muss 0 oder 1 sein.'
[[ "$SKIP_APT" =~ ^[01]$ ]] || fail 'SKIP_APT muss 0 oder 1 sein.'
[[ -f "$CAMERA_DIR/ambicam/__main__.py" ]] || fail "$CAMERA_DIR/ambicam/__main__.py fehlt – liegt dieses Skript im Ordner camera/ des Repositorys?"
APP_DIR="$(git -C "$CAMERA_DIR" rev-parse --show-toplevel 2>/dev/null)" || fail "$CAMERA_DIR liegt in keinem Git-Repository (siehe Kopf dieses Skripts)."
readonly APP_DIR
[[ -d /run/systemd/system || -n "${ALLOW_NO_SYSTEMD:-}" ]] || fail 'systemd ist auf diesem System nicht aktiv.'

run_user=$(id -un)
run_group=$(id -gn)
python_bin=$(readlink -f "$(command -v python3)")

# Der Dienst läuft als dieser Benutzer: Updates per git pull brauchen dessen Schreibrechte am Repository.
[[ -w "$APP_DIR/.git" ]] || fail "$APP_DIR/.git ist für $run_user nicht beschreibbar (sudo chown -R $run_user:$run_group $APP_DIR)."
# Eine geänderte Ausführungsrechte-Markierung (Windows, chmod) soll update.sh nicht als lokale Änderung stören.
git -C "$APP_DIR" config core.fileMode false

# Sudo-Passwort jetzt abfragen, nicht mitten im Ablauf.
sudo -v

# --- Pakete ---------------------------------------------------------------
if [[ "$SKIP_APT" == 1 ]]; then
  log 'Pakete werden nicht installiert (SKIP_APT=1).'
else
  [[ -r "$PACKAGES_FILE" ]] || fail "Paketliste fehlt: $PACKAGES_FILE"
  required=()
  optional=()
  while IFS= read -r line; do
    line="${line%%#*}"                     # Kommentar
    line="${line//[[:space:]]/}"           # Leerzeichen
    [[ -n "$line" ]] || continue
    if [[ "$line" == \?* ]]; then optional+=("${line#\?}"); else required+=("$line"); fi
  done < "$PACKAGES_FILE"

  missing_required=()
  for package in "${required[@]}"; do
    dpkg -s "$package" >/dev/null 2>&1 || missing_required+=("$package")
  done
  missing_optional=()
  for package in "${optional[@]}"; do
    dpkg -s "$package" >/dev/null 2>&1 || missing_optional+=("$package")
  done

  if (( ${#missing_required[@]} + ${#missing_optional[@]} )); then
    log 'Aktualisiere die Paketlisten ...'
    sudo apt-get update -qq
  fi
  if (( ${#missing_required[@]} )); then
    log "Installiere: ${missing_required[*]}"
    sudo apt-get install -y "${missing_required[@]}"
  fi
  # Optionale einzeln: ein Paket, das es auf diesem System nicht gibt (z. B. picamera2 ohne Pi), bricht nichts ab.
  for package in "${missing_optional[@]}"; do
    log "Installiere (optional): $package"
    sudo apt-get install -y "$package" || log "Hinweis: $package ließ sich nicht installieren – die zugehörige Funktion fehlt dann."
  done
  (( ${#missing_required[@]} + ${#missing_optional[@]} )) || log 'Alle Pakete sind schon installiert.'
fi

"$python_bin" -c 'import cv2, numpy' >/dev/null 2>&1 \
  || fail 'Python findet OpenCV/NumPy nicht (sudo apt install python3-opencv python3-numpy). Kein Python aus einer venv ohne --system-site-packages verwenden.'
if ! "$python_bin" -c 'import picamera2' >/dev/null 2>&1; then
  log 'Hinweis: picamera2 fehlt. Mit der Pi-Kamera nötig (sudo apt install python3-picamera2); eine USB-Webcam geht auch ohne.'
fi
if ! "$python_bin" -c 'import paho.mqtt.client' >/dev/null 2>&1; then
  log 'Hinweis: paho-mqtt fehlt. Für Home Assistant nötig (sudo apt install python3-paho-mqtt).'
fi

# --- Kamerazugriff ----------------------------------------------------------
if id -nG "$run_user" | tr ' ' '\n' | grep -qx video; then
  log "$run_user ist schon in der Gruppe video."
else
  log "Nehme $run_user in die Gruppe video auf (Zugriff auf die Kamera) ..."
  sudo usermod -aG video "$run_user"
fi

# --- Verzeichnisse und Einstellungen ------------------------------------------
log "Lege $STATE_DIR und $BACKUP_DIR an ..."
sudo install -d -o "$run_user" -g "$run_group" -m 750 "$STATE_DIR"
sudo install -d -o "$run_user" -g "$run_group" -m 700 "$BACKUP_DIR"

if [[ -e "$STATE_DIR/config.json" ]]; then
  log "$STATE_DIR/config.json existiert bereits (bleibt unverändert)."
elif [[ -f "$LEGACY_DIR/config.json" ]]; then
  log "Übernehme die Einstellungen aus dem alten Handbetrieb ($LEGACY_DIR) nach $STATE_DIR ..."
  for name in "${CONFIG_FILES[@]}"; do
    if [[ -f "$LEGACY_DIR/$name" ]]; then
      install -m 640 -- "$LEGACY_DIR/$name" "$STATE_DIR/$name"
      log "  übernommen: $name"
    fi
  done
else
  log 'Noch keine Einstellungen: AmbiCam legt beim ersten Start eine Standarddatei an (Weboberfläche -> Einstellungen).'
fi

# --- systemd-Dienst -----------------------------------------------------------
log "Schreibe $UNIT_FILE ..."
unit=$(cat <<EOF
[Unit]
Description=AmbiCam - Kamera-Ambilight für WLED
After=network-online.target
Wants=network-online.target
# Fehlt die Kamera, versucht der Dienst es einige Male und gibt dann auf (statt ewig zu starten und zu scheitern).
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
User=${run_user}
Group=${run_group}
SupplementaryGroups=video
WorkingDirectory=${CAMERA_DIR}
Environment=PYTHONUNBUFFERED=1
ExecStart=${python_bin} -m ambicam --config ${STATE_DIR}/config.json
Restart=on-failure
RestartSec=5
TimeoutStopSec=20

# Einschränkungen: kein Rechtezuwachs, eigenes /tmp, /usr und /etc schreibgeschützt.
# (Das Home-Verzeichnis bleibt beschreibbar: adb legt dort seinen Schlüssel für die TV-Freigabe ab.)
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF
)
if [[ -f "$UNIT_FILE" ]] && [[ "$(cat "$UNIT_FILE")" == "$unit" ]]; then
  log 'Die Dienstdatei ist bereits aktuell.'
else
  printf '%s\n' "$unit" | sudo tee "$UNIT_FILE" >/dev/null
  sudo chmod 644 "$UNIT_FILE"
fi
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE"
log "Dienst $SERVICE ist für den Systemstart angemeldet."

# --- sudo ohne Passwort, nur für den Dienst -----------------------------------
# update.sh muss den Dienst stoppen und starten. Diese Regel erlaubt genau das (und nichts sonst)
# ohne Passwort, damit Updates auch aus der Ferne ohne Eingabe durchlaufen.
if [[ "$SUDOERS" == 1 ]]; then
  systemctl_bin=$(readlink -f "$(command -v systemctl)")
  # Debian (usrmerge): /bin/systemctl und /usr/bin/systemctl sind dieselbe Datei; sudo meldet sie
  # über secure_path als /usr/bin/systemctl. Beide Pfade erlauben, damit die Regel sicher greift.
  sudoers_bins=()
  for bin in "$systemctl_bin" /usr/bin/systemctl /bin/systemctl; do
    [[ -x "$bin" ]] || continue
    seen=0
    for known in "${sudoers_bins[@]:-}"; do
      if [[ "$known" == "$bin" ]]; then seen=1; fi
    done
    if (( ! seen )); then sudoers_bins+=("$bin"); fi
  done
  sudoers_cmds=()
  for bin in "${sudoers_bins[@]}"; do
    for action in start stop restart; do
      sudoers_cmds+=("${bin} ${action} ${SERVICE}")
    done
  done
  (( ${#sudoers_cmds[@]} )) || fail 'systemctl nicht gefunden – sudo-Regel kann nicht angelegt werden.'
  sudoers_content="# Von install.sh erzeugt: ${run_user} darf den Dienst ${SERVICE} ohne Passwort steuern (für update.sh).
# Entfernen:  sudo rm ${SUDOERS_FILE}
${run_user} ALL=(root) NOPASSWD: $(IFS=','; printf '%s' "${sudoers_cmds[*]}" | sed 's/,/, /g')"
  if sudo test -f "$SUDOERS_FILE" && [[ "$(sudo cat "$SUDOERS_FILE")" == "$sudoers_content" ]]; then
    log "sudo-Regel $SUDOERS_FILE ist bereits aktuell."
  else
    sudoers_tmp=$(mktemp)
    printf '%s\n' "$sudoers_content" > "$sudoers_tmp"
    # Erst prüfen, dann installieren: eine fehlerhafte Datei in sudoers.d würde sudo komplett sperren.
    if ! sudo visudo -cqf "$sudoers_tmp"; then
      rm -f -- "$sudoers_tmp"
      fail 'Die erzeugte sudo-Regel ist ungültig und wurde NICHT installiert.'
    fi
    sudo install -o root -g root -m 440 "$sudoers_tmp" "$SUDOERS_FILE"
    rm -f -- "$sudoers_tmp"
    log "sudo-Regel angelegt: $SUDOERS_FILE ($run_user darf $SERVICE ohne Passwort starten, stoppen und neu starten)."
  fi
else
  log "Keine sudo-Regel (SUDOERS=0): update.sh fragt nach dem sudo-Passwort."
fi

# --- Start und Prüfung ------------------------------------------------------------
log "Starte den Dienst $SERVICE ..."
sudo systemctl restart "$SERVICE"

port=$(json_value web_port "$STATE_DIR/config.json")
port="${port:-$DEFAULT_PORT}"
[[ "$port" =~ ^[0-9]+$ ]] || port="$DEFAULT_PORT"

healthy=0
if command -v curl >/dev/null 2>&1; then
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:${port}/api/status" || true)
    # 401/403: der Server läuft, verlangt aber das Zugangs-Token (web_token)
    if [[ "$code" == 200 || "$code" == 401 || "$code" == 403 ]]; then healthy=1; break; fi
    systemctl is-active --quiet "$SERVICE" || break
    sleep "$HEALTH_INTERVAL"
  done
fi

if (( healthy )); then
  log "Die Weboberfläche antwortet auf Port $port."
else
  systemctl status "$SERVICE" --no-pager --lines=15 >&2 || true
  log "WARNUNG: Die Weboberfläche antwortet nicht (Port $port). Protokoll:  journalctl -u $SERVICE -n 50" >&2
  log 'Häufigste Ursache: keine Kamera gefunden (Kabel prüfen, rpicam-hello --list-cameras) oder eine falsche Kamera-Quelle in den Einstellungen.' >&2
fi

host=$(hostname 2>/dev/null || echo ambicam)
cat <<EOF

Einrichtung abgeschlossen. AmbiCam läuft als Dienst "${SERVICE}" und startet nach jedem Neustart des Pi von selbst.

Weboberfläche:     http://${host}.local:${port}/
Einstellungen:     ${STATE_DIR}/config.json   (und config.calibration.json; das Update überschreibt sie nie)
Sicherungen:       ${BACKUP_DIR}
Spätere Updates:   ${CAMERA_DIR}/update.sh   (auch per ssh, ohne sudo-Passwort)
Neustart:          sudo systemctl restart ${SERVICE}
Status:            systemctl status ${SERVICE}
Protokoll:         journalctl -u ${SERVICE} -f
Ausschalten:       sudo systemctl disable --now ${SERVICE}
EOF
