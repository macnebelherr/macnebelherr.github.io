#!/bin/bash
# deploy.sh – Portfolio macnebelherr.eu vom Mac aus zu Hostinger hochladen.
#
# Warum vom Mac? Hostinger lässt GitHub Actions nicht an SSH ("Operation timed out",
# 13.12.2026), vom Mac aus geht es. Die GitHub Action startet deshalb nur noch von Hand.
#
# Aufruf:
#   ./deploy.sh              bauen, Probelauf zeigen, nachfragen, hochladen, prüfen
#   ./deploy.sh --dry-run    nur bauen + Probelauf, nichts hochladen
#   ./deploy.sh --ja         ohne Rückfrage hochladen (nach geprüftem Probelauf)
#   ./deploy.sh --ohne-build dist/ so nehmen, wie es ist (zusätzlich zu den obigen)
#
# Sicherheitsregeln:
#   - public_html wird NIE gespiegelt (dort liegen fremde Ordner wie pfand/, bilder/ …).
#   - Gelöscht wird nur innerhalb von fotos/ und portfolio/ – und nur, wenn dist/ dort
#     wirklich Dateien hat (ein leerer Build würde sonst alles wegwischen).
#   - Verbindung über den SSH-Alias "hostinger" aus ~/.ssh/config (Schlüssel, kein Passwort).

set -euo pipefail

ZIEL_HOST="hostinger"
ZIEL_DIR="domains/macnebelherr.eu/public_html"   # relativ zum Home des SSH-Benutzers
LIVE_URL="https://macnebelherr.eu/"
LOESCH_ORDNER=(fotos portfolio)                    # nur hier darf rsync --delete

NUR_PROBE=0; OHNE_FRAGE=0; BAUEN=1
for arg in "$@"; do
  case "$arg" in
    --dry-run)    NUR_PROBE=1 ;;
    --ja)         OHNE_FRAGE=1 ;;
    --ohne-build) BAUEN=0 ;;
    *) echo "Unbekannte Option: $arg" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")"

# --- 1. Bauen -------------------------------------------------------------
if [ "$BAUEN" = 1 ]; then
  echo "== Baue die Seite (astro build) …"
  npx astro build >/dev/null
fi
[ -f dist/index.html ] || { echo "FEHLER: dist/index.html fehlt – Build kaputt?" >&2; exit 1; }
for o in "${LOESCH_ORDNER[@]}"; do
  n=$(find "dist/$o" -type f 2>/dev/null | wc -l | tr -d ' ')
  if [ "$n" -lt 1 ]; then
    echo "FEHLER: dist/$o/ ist leer oder fehlt – breche ab, sonst würde online alles gelöscht." >&2
    exit 1
  fi
  echo "   dist/$o/: $n Dateien"
done

# --- 2. Verbindung prüfen -------------------------------------------------
echo "== Prüfe SSH-Verbindung zu $ZIEL_HOST …"
ssh -o ConnectTimeout=15 -o BatchMode=yes "$ZIEL_HOST" "test -d $ZIEL_DIR" \
  || { echo "FEHLER: keine Verbindung oder $ZIEL_DIR fehlt auf dem Server." >&2; exit 1; }

# --- rsync-Läufe (gemeinsam für Probelauf und echten Upload) -------------
# $1 = zusätzliche Option ("-n" für Probelauf oder leer)
# -c = per Prüfsumme vergleichen: astro build setzt jedes Mal neue Zeitstempel,
#      ohne -c ginge bei jedem Lauf alles neu hoch.
uebertragen() {
  local probe="$1"
  # a) alles außer den Löschordnern – OHNE --delete
  local excl=()
  for o in "${LOESCH_ORDNER[@]}"; do excl+=(--exclude "/$o/"); done
  echo "-- Hauptebene (ohne Löschen):"
  rsync -azc -i $probe "${excl[@]}" --exclude ".DS_Store" dist/ "$ZIEL_HOST:$ZIEL_DIR/"
  # b) jeder Löschordner einzeln MIT --delete, aber nur innerhalb dieses Ordners
  for o in "${LOESCH_ORDNER[@]}"; do
    echo "-- $o/ (mit Löschen veralteter Dateien):"
    rsync -azc -i $probe --delete --exclude ".DS_Store" "dist/$o/" "$ZIEL_HOST:$ZIEL_DIR/$o/"
  done
}

# --- 3. Probelauf ---------------------------------------------------------
echo "== Probelauf (es wird nichts verändert):"
PROBE=$(uebertragen -n)
# nur echte Änderungen zeigen (<f = Datei hochladen, *deleting = löschen);
# Zeilen wie ".f..t" sind bloß Zeitstempel und kosten keine Übertragung.
echo "$PROBE" | grep -E '^(<f|\*deleting)' | head -40 || true
neu=$(echo "$PROBE" | grep -c '^<f+++' || true)
geaendert=$(echo "$PROBE" | grep '^<f' | grep -vc '^<f+++' || true)
geloescht=$(echo "$PROBE" | grep -c '^\*deleting' || true)
echo
echo "   Zusammenfassung: $neu neu, $geaendert geändert, $geloescht gelöscht (nur in ${LOESCH_ORDNER[*]})"

if [ "$neu" = 0 ] && [ "$geaendert" = 0 ] && [ "$geloescht" = 0 ]; then
  echo "== Online ist schon alles aktuell. Nichts zu tun."
  exit 0
fi
if [ "$NUR_PROBE" = 1 ]; then
  echo "== Nur Probelauf (--dry-run). Echter Upload: ./deploy.sh --ohne-build"
  exit 0
fi

# --- 4. Rückfrage + echter Upload ----------------------------------------
if [ "$OHNE_FRAGE" = 0 ]; then
  read -r -p "Jetzt wirklich hochladen? (j/N) " antwort
  [ "$antwort" = "j" ] || [ "$antwort" = "J" ] || { echo "Abgebrochen."; exit 0; }
fi
echo "== Lade hoch …"
n=$(uebertragen "" | grep -c '^<f' || true)
echo "   $n Dateien übertragen"

# --- 5. Live-Prüfung ------------------------------------------------------
code=$(curl -s -o /dev/null -w '%{http_code}' "$LIVE_URL")
echo "== $LIVE_URL antwortet mit HTTP $code"
[ "$code" = 200 ] || { echo "WARNUNG: Startseite nicht 200 – bitte nachsehen." >&2; exit 1; }
echo "== Fertig."
