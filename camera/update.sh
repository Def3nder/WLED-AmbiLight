#!/usr/bin/env bash
#
# Aktualisiert AmbiCam auf dem Raspberry Pi: holt den neuesten Stand aus Git (Branch main), prüft, dass er sich laden lässt,
# sichert die Einstellungen und die Kalibrierung, startet den Dienst neu und prüft, ob er antwortet. Startet der neue Stand
# nicht, wird automatisch auf den vorherigen zurückgegangen.
#
# Aufruf als normaler Benutzer (nicht root), auch aus der Ferne - ohne sudo-Passwort, wenn install.sh die sudo-Regel angelegt hat:
#   ssh ralf@ambicam.local "cd /opt/ambicam/camera && ./update.sh"
# Einstellbar über Umgebungsvariablen:
#   FORCE=1       auch neu starten, wenn es nichts Neues gibt
#   RUN_TESTS=1   vor dem Neustart die ganze Testsuite ausführen (dauert auf dem Pi mehrere Minuten)
#   SERVICE=ambicam STATE_DIR=/var/lib/ambicam BACKUP_DIR=/var/backups/ambicam

set -Eeuo pipefail
IFS=$'\n\t'

readonly CAMERA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly BRANCH="${BRANCH:-main}"
readonly SERVICE="${SERVICE:-ambicam}"
readonly STATE_DIR="${STATE_DIR:-/var/lib/ambicam}"
readonly BACKUP_DIR="${BACKUP_DIR:-/var/backups/ambicam}"
readonly BACKUPS_KEEP=10
readonly DEFAULT_PORT=8080
readonly HEALTH_TRIES="${HEALTH_TRIES:-15}"
readonly HEALTH_INTERVAL="${HEALTH_INTERVAL:-2}"
readonly FORCE="${FORCE:-0}"
readonly RUN_TESTS="${RUN_TESTS:-0}"

previous_commit=''
backup=''
service_stopped=0
repo_moved=0

# Farben nur im Terminal; in eine Datei oder per ssh ohne Terminal umgeleitet bleibt die Ausgabe ohne Steuerzeichen.
if [[ -t 1 && -t 2 ]]; then
  readonly RED=$'\e[31m' GREEN=$'\e[32m' YELLOW=$'\e[33m' RESET=$'\e[0m'
else
  readonly RED='' GREEN='' YELLOW='' RESET=''
fi

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

log_color() {
  local color=$1
  shift
  printf '%s[%s] %s%s\n' "$color" "$(date '+%Y-%m-%d %H:%M:%S')" "$*" "$RESET"
}
log_error() { log_color "$RED" "$@" >&2; }
log_warn() { log_color "$YELLOW" "$@"; }
log_ok() { log_color "$GREEN" "$@"; }

fail() {
  log_error "FEHLER: $*"
  exit 1
}

on_error() {
  local exit_code=$?
  log_error "FEHLER: Schritt in Zeile ${BASH_LINENO[0]} fehlgeschlagen (Exit-Code ${exit_code})."
  if (( service_stopped )); then
    log_error "Der Dienst $SERVICE ist gestoppt und wurde NICHT neu gestartet:  sudo systemctl start $SERVICE"
  fi
  if (( repo_moved )) && [[ -n "$previous_commit" ]]; then
    log_error "Vorheriger Stand: ${previous_commit:0:12}. Zurück mit:  cd $CAMERA_DIR && git reset --hard $previous_commit"
  fi
  if [[ -n "$backup" ]]; then
    log_error "Sicherung vor diesem Update: $backup"
    log_error "Wiederherstellung (Dienst gestoppt):  tar -C $(dirname "$STATE_DIR") -xzf $backup"
  fi
  exit "$exit_code"
}
trap on_error ERR

# Wert eines Schlüssels aus der JSON-Einstellung (einfache Fälle genügen: die Datei schreibt AmbiCam selbst).
json_value() {
  [[ -r "$2" ]] || return 0   # noch keine Datei (frische Installation): kein Wert, aber auch kein Fehler
  { sed -n "s/^[[:space:]]*\"$1\":[[:space:]]*\"\{0,1\}\([^\",]*\)\"\{0,1\},\{0,1\}[[:space:]]*$/\1/p" "$2" | head -n 1; } || true
}

# Wartet, bis die Weboberfläche antwortet. 401/403: der Server läuft, verlangt aber das Zugangs-Token (web_token).
wait_healthy() {
  local code
  command -v curl >/dev/null 2>&1 || return 0   # ohne curl lässt sich das nicht prüfen: nur der Dienststatus zählt
  for _ in $(seq 1 "$HEALTH_TRIES"); do
    systemctl is-active --quiet "$SERVICE" || return 1
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:${port}/api/status" || true)
    if [[ "$code" == 200 || "$code" == 401 || "$code" == 403 ]]; then return 0; fi
    sleep "$HEALTH_INTERVAL"
  done
  return 1
}

for command in git python3 sudo systemctl tar; do
  command -v "$command" >/dev/null 2>&1 || fail "Benötigtes Programm fehlt: $command"
done

[[ ${EUID} -ne 0 ]] || fail 'Bitte als normaler Benutzer (z. B. ralf) starten, nicht als root.'
[[ "$FORCE" =~ ^[01]$ ]] || fail 'FORCE muss 0 oder 1 sein.'
[[ "$RUN_TESTS" =~ ^[01]$ ]] || fail 'RUN_TESTS muss 0 oder 1 sein.'
[[ -f "$CAMERA_DIR/ambicam/__main__.py" ]] || fail "$CAMERA_DIR/ambicam/__main__.py fehlt – liegt dieses Skript im Ordner camera/ des Repositorys?"

cd "$CAMERA_DIR"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || fail "$CAMERA_DIR liegt in keinem Git-Repository."
[[ -d "$STATE_DIR" ]] || fail "Das Verzeichnis $STATE_DIR fehlt (./install.sh ausführen)."
port=$(json_value web_port "$STATE_DIR/config.json")
port="${port:-$DEFAULT_PORT}"
[[ "$port" =~ ^[0-9]+$ ]] || port="$DEFAULT_PORT"

current_branch=$(git branch --show-current)
[[ "$current_branch" == "$BRANCH" ]] || fail "Aktiver Branch ist '$current_branch', erwartet wird '$BRANCH'."

# Nur Änderungen an verfolgten Dateien blockieren; Unverfolgtes (z. B. __pycache__) stört nicht.
if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
  git status --short --untracked-files=no >&2
  fail 'Das Arbeitsverzeichnis enthält lokale Änderungen. Update wurde nicht gestartet.'
fi

# sudo: Hat install.sh die Regel /etc/sudoers.d/ambicam angelegt, darf der Dienst ohne Passwort gestoppt, gestartet und
# neu gestartet werden - dann wird nichts abgefragt (Update aus der Ferne möglich). Sonst das Passwort jetzt abfragen.
if sudo -n -l systemctl stop "$SERVICE" >/dev/null 2>&1 && sudo -n -l systemctl start "$SERVICE" >/dev/null 2>&1; then
  log "sudo ohne Passwort für $SERVICE (sudo-Regel aus install.sh)."
else
  log "Hinweis: keine sudo-Regel für $SERVICE - bitte das sudo-Passwort eingeben (einrichten: ./install.sh)."
  sudo -v
fi

previous_commit=$(git rev-parse HEAD)

log "Hole $BRANCH von GitHub ..."
# Scheitert das, läuft der Dienst unverändert weiter.
git fetch --quiet origin "$BRANCH" \
  || fail "git fetch fehlgeschlagen ($(git remote get-url origin)). Netzwerk bzw. Zugang zu GitHub prüfen."
remote_commit=$(git rev-parse "origin/$BRANCH")

if [[ "$remote_commit" == "$previous_commit" && "$FORCE" != 1 ]]; then
  log_ok "AmbiCam ist schon aktuell (Commit ${previous_commit:0:12}). Nichts zu tun (FORCE=1 startet trotzdem neu)."
  exit 0
fi

if [[ "$remote_commit" != "$previous_commit" ]]; then
  git merge-base --is-ancestor "$previous_commit" "$remote_commit" \
    || fail "Der lokale Stand (${previous_commit:0:12}) ist nicht in origin/$BRANCH enthalten: kein Fast-Forward-Update möglich."
  log "Neu seit ${previous_commit:0:12}:"
  git log --oneline -n 15 "${previous_commit}..${remote_commit}" | sed 's/^/  /'
  git pull --ff-only --quiet origin "$BRANCH" || fail 'git pull fehlgeschlagen.'
  repo_moved=1
  log "Git-Stand bestätigt: $(git rev-parse --short=12 HEAD) (vorher ${previous_commit:0:12})"
  # Wurde update.sh selbst aktualisiert, läuft ab hier noch die alte Fassung; die neue wirkt beim nächsten Aufruf.
  if git diff --name-only "$previous_commit" HEAD | grep -qE '(^|/)(install\.sh|deploy/)'; then
    log_warn 'Hinweis: install.sh oder die Paketliste haben sich geändert. Bitte danach einmal ./install.sh ausführen (neue Pakete, Dienstdatei).'
  fi
fi

# Läuft der neue Stand überhaupt? Vor dem Stoppen prüfen: Scheitert das, läuft der Dienst mit dem alten Code weiter
# (Python hat ihn schon geladen) und der Stand wird zurückgesetzt.
rollback_repo() {
  if (( repo_moved )); then
    git reset --hard --quiet "$previous_commit"
    repo_moved=0
    log_warn "Zurückgesetzt auf ${previous_commit:0:12}."
  fi
}

log 'Prüfe, ob sich der neue Stand laden lässt ...'
if ! smoke=$(PYTHONDONTWRITEBYTECODE=1 python3 -c 'import ambicam.__main__, ambicam.web, ambicam.pipeline, ambicam.calibration' 2>&1); then
  printf '%s\n' "$smoke" | tail -n 8 >&2
  rollback_repo
  fail 'Der neue Stand lässt sich nicht laden (fehlendes Paket? Dann ./install.sh ausführen). Der Dienst läuft unverändert weiter.'
fi
log_ok 'Der neue Stand lässt sich laden.'

if [[ "$RUN_TESTS" == 1 ]]; then
  log 'Führe die Testsuite aus (das dauert) ...'
  if ! PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests; then
    rollback_repo
    fail 'Die Tests sind fehlgeschlagen. Der Dienst läuft unverändert weiter.'
  fi
  log_ok 'Tests bestanden.'
fi

# Der Dienst wird vor der Sicherung gestoppt: So sind die Dateien in einem konsistenten Zustand, und die Kamera ist freigegeben.
if systemctl is-active --quiet "$SERVICE"; then
  log "Stoppe den Dienst $SERVICE ..."
  sudo systemctl stop "$SERVICE"
fi
service_stopped=1

if [[ -n $(ls -A -- "$STATE_DIR") ]]; then
  if [[ ! -w "$BACKUP_DIR" ]]; then
    sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 700 "$BACKUP_DIR"
  fi
  state_name=$(basename "$STATE_DIR")
  backup="$BACKUP_DIR/ambicam-$(date '+%Y%m%d-%H%M%S')-${previous_commit:0:7}.tar.gz"
  tar -C "$(dirname "$STATE_DIR")" -czf "$backup" "$state_name"
  chmod 600 -- "$backup"
  log "Einstellungen gesichert: $backup ($(du -h -- "$backup" | cut -f1))"
  # Nur die neuesten Sicherungen behalten.
  ls -1t -- "$BACKUP_DIR"/ambicam-[0-9]*.tar.gz | tail -n +"$((BACKUPS_KEEP + 1))" | xargs -r rm --
else
  log "Hinweis: $STATE_DIR ist noch leer, keine Sicherung nötig."
fi

log "Starte den Dienst $SERVICE ..."
sudo systemctl start "$SERVICE"
service_stopped=0

if wait_healthy; then
  log_ok "Die Weboberfläche antwortet auf Port $port."
else
  log_error "Der Dienst antwortet nach dem Update nicht (Port $port)."
  systemctl status "$SERVICE" --no-pager --lines=10 >&2 || true
  if (( repo_moved )); then
    log_warn "Gehe automatisch auf den vorherigen Stand ${previous_commit:0:12} zurück ..."
    rollback_repo
    sudo systemctl restart "$SERVICE"
    if wait_healthy; then
      fail "Das Update ist fehlgeschlagen und wurde zurückgenommen: AmbiCam läuft wieder mit ${previous_commit:0:12}. Ursache:  journalctl -u $SERVICE -n 50"
    fi
    fail "Auch der vorherige Stand startet nicht. Wahrscheinlich liegt es nicht am Update (Kamera? journalctl -u $SERVICE -n 50)."
  fi
  fail "Der Dienst startet nicht (journalctl -u $SERVICE -n 50). Wahrscheinlich liegt es nicht am Update (Kamera angeschlossen? rpicam-hello --list-cameras)."
fi

systemctl status "$SERVICE" --no-pager --lines=5 || true
log_ok "Update erfolgreich abgeschlossen. $SERVICE läuft mit Commit $(git rev-parse --short=12 HEAD)."
