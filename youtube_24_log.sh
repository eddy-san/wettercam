#!/bin/bash
# ================================================================
# yt-forensik.sh - Sammelt alle relevanten Logs der letzten 24h
# fuer die Stream-Fehlersuche in EINE Datei: youtube_24h_log.txt
# Aufruf: sudo bash yt-forensik.sh
# Danach einfach den Inhalt der Datei hier reinpasten.
#
# UPDATE 2026-12-10 (Lehre vom 08:21-Stall, Reviver-Blindflug):
#   - ABSCHNITT 8 KAPUTT GEFAUNDEN: Alt wurde 'journalctl -t
#     yt-watchdog' abgefragt - diesen Syslog-Tag schreibt NIEMAND.
#     Der Reviver loggt per echo nach /var/log/wettercam_watch.log,
#     watch.sh laeuft ueber cron. Die Rubrik war also IMMER leer,
#     egal ob der Reviver eingriff oder nicht (am 10.12. hat er um
#     08:35 selbst gerettet, Forensik suggerierte 'kein Eingriff').
#     Neu: Reviver-/Strike-/Wait-Mode-/Zombie-Zeilen direkt aus dem
#     Logfile, sauber auf 24h gefiltert.
#   - ABSCHNITT 3: grept jetzt auch Spawn/[Forensik]/Slave-Zeilen.
#     Der 08:21-Befund war die ABWESENHEIT einer Spawn-Zeile nach
#     'Neustart #2' - kuenftig direkt in Rubrik 3 sichtbar.
#   - ABSCHNITT 4: head 40 -> 70 (Warnungsflut bei DSL-Drops frass
#     sonst die Rubrik komplett auf).
#   - NEU: Doppler-Check systemd-Watchdog-Timer vs. cron (zwei
#     Instanzen ohne Locking = Rennen ums Strike-Counter-File).
#   - NEU: MediaMTX-Probe. Beim 05:38-Drop meldete ffmpeg 'ALLE tee-
#     Ziele tot' inkl. 127.0.0.1:1935 - ob MTX da war, war nie
#     nachtraeglich pruefbar.
#   - VPN-Check entsorgt (Mullvad ist von der Kiste), oeffentliche
#     IP jetzt neutral ueber ipify.
# ================================================================

set -u
export LC_ALL=C
export LANG=C

OUT="/var/www/html/webcam/youtube_24h_log.txt"

# Zeitrahmen
NOW=$(date '+%F %T')
SINCE="24 hours ago"
# Sortierbarer Zeitstempel fuer Logfile-Filter (Format im Watch-Log:
# '2026-12-10 20:30:01 ...' -> String-Vergleich deckt volle 24h ab,
# nicht nur den Kalendertag).
SINCE_DT=$(date -d "$SINCE" '+%F %T')

# Zeitfenster-Filter fuer /var/log/wettercam_watch.log: nur Zeilen,
# die mit 'YYYY-MM-DD HH:MM:SS' beginnen, und nur die letzten 24h.
filter_24h() {
    grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}' "$1" 2>/dev/null \
      | awk -v s="$SINCE_DT" 'substr($0,1,19) >= s'
}

{
echo "============================================================"
echo " YT-STREAM FORENSIK  - erstellt $NOW (Zeitraum: letzte 24h)"
echo "============================================================"
echo ""

# ----------------------------------------------------------
echo "=== 1. BOOT-HISTORIE (Wann neu gestartet? Geplant oder Crash?) ==="
echo "--- last -x ---"
last -x reboot shutdown 2>/dev/null | head -15
echo "--- uptime ---"
uptime
echo ""

# ----------------------------------------------------------
echo "=== 2. DIENST-STATUS (laeuft er jetzt?) ==="
systemctl status youtube-stream.service --no-pager 2>/dev/null | head -20
echo ""
echo "--- Unit-Status (NRestarts, Startzeit) ---"
systemctl show youtube-stream -p ActiveState -p SubState -p NRestarts -p ExecMainStartTimestamp 2>/dev/null
echo ""

# ----------------------------------------------------------
echo "=== 3. STREAM-JOURNAL: STOPS/STARTS & INTERNE NEUSTARTS ==="
echo "--- Lifecycle + interne Recovery-Chains (Neustart->Spawn!) ---"
# Wichtig: 'Spawn' und '[Forensik]' sind seit 2026-12-10 drin. Eine
# 'Neustart #N'-Zeile OHNE nachfolgende 'Spawn pid='-Zeile = interna
# Recovery gestallt (Muster vom 10.12. 08:21) -> sieht man hier direkt.
journalctl -u youtube-stream --since "$SINCE" --no-pager 2>/dev/null \
  | grep -E "Stopping|Stopped|Started|Deactivated|remains running|Killing|Neustart|Spawn|\[Forensik\]|Slave muxer|tee outputs|failed"
echo ""

# ----------------------------------------------------------
echo "=== 4. STREAM-JOURNAL: NETZ-EREIGNISSE & WARNUNGEN ==="
journalctl -u youtube-stream --since "$SINCE" --no-pager 2>/dev/null \
  | grep -E "\[Netz\]|ERROR|WARNING|Warning|nicht erreichbar|warte" | head -70
echo ""

# ----------------------------------------------------------
echo "=== 5. LETZTE PERF-ZEILEN (FPS, Encoder gesund?) ==="
journalctl -u youtube-stream --since "$SINCE" --no-pager 2>/dev/null \
  | grep "Perf" | tail -15
echo ""

# ----------------------------------------------------------
echo "=== 6. BOOT-DETAILS UM 03:30 (Startprobleme nach Reboot?) ==="
journalctl -b 0 --since "03:30" --until "04:00" --no-pager 2>/dev/null \
  | grep -E "youtube|Kamera|Netz|FFmpeg|Neustart|Stopping|Started" | head -30
echo ""

# ----------------------------------------------------------
echo "=== 7. WATCHDOG-LOG: METRIKEN & ALERTS (letzte 24h) ==="
filter_24h /var/log/wettercam_watch.log | tail -60
echo ""
echo "--- nur ALERTs (letzte 24h) ---"
filter_24h /var/log/wettercam_watch.log | grep ALERT | tail -25
echo ""
echo "--- YT-Event-Alerts (letzte 24h) ---"
filter_24h /var/log/wettercam_watch.log | grep -E "YT-Event|YT-Playback" | tail -20
echo ""

# ----------------------------------------------------------
echo "=== 8. REVIVER & WATCHDOG-EINGRIFFE (aus wettercam_watch.log) ==="
# FIX 2026-12-10: Vorher wurde 'journalctl -t yt-watchdog' abgefragt -
# diesen Tag schreibt niemand, watch.sh laeuft via cron und loggt per
# echo ins Logfile. Die Rubrik war PERMANENT leer. Neu: Logfile-Auswertung.
echo "--- Reviver-Entscheidungen / Strikes / Wait-Mode / Zombies ---"
filter_24h /var/log/wettercam_watch.log \
  | grep -E "REVIVER|WATCH:|Zombie|Segment-Seq zurueckgesetzt" | tail -40
echo ""
echo "--- Doppler-Check: laeuft der Watchdog doppelt (Timer + Cron)? ---"
# Der Boot-Log zeigte 'youtube-stream-watchdog.timer (15 Min)' PLUS den
# */5-cron. Zwei Instanzen ohne Locking = Rennen um /var/run/yt-dead.count
# bis hin zu doppeltem Revive. Muss hier sichtbar sein, nicht ueberraschen.
if systemctl list-timers --no-pager 2>/dev/null | grep -q "youtube-stream-watchdog"; then
    systemctl list-timers "youtube-stream-watchdog*" --no-pager 2>/dev/null
    echo "WARNUNG-PRUEFEN: Watchdog-Timer aktiv UND */5-cron -> doppelte Ausfuehrung?"
else
    echo "OK: kein youtube-stream-watchdog-Timer aktiv (Watchdog laeuft nur via cron)"
fi
echo ""

# ----------------------------------------------------------
echo "=== 9. AKTUELLE PROZESSLAGE (Zombie-Check) ==="
echo "--- YouTube-FFmpegs (muss genau 1 sein) ---"
pgrep -af "ffmpeg.*rtmps" 2>/dev/null
echo ""
echo "--- alle ffmpeg im System ---"
ps aux | grep ffmpeg | grep -v grep
echo ""

# ----------------------------------------------------------
echo "=== 10. NETZ, INGEST & LOKALER MTX-LEG ==="
echo "--- Ingest erreichbar? ---"
timeout 10 bash -c '</dev/tcp/a.rtmps.youtube.com/443' 2>/dev/null \
  && echo "a.rtmps.youtube.com:443 ERREICHBAR" \
  || echo "a.rtmps.youtube.com:443 NICHT erreichbar"
echo ""
echo "--- MediaMTX (lokaler RTMP/HLS-Leg, Ziel von tee-Slave #1) ---"
# Lehre vom 10.12. 05:38: 'ALLE tee-Ziele tot' inkl. 127.0.0.1:1935 -
# ob MTX da war, war nicht rekonstruierbar. Jetzt feste Rubrik.
if pgrep -x mediamtx > /dev/null 2>&1; then
    echo "mediamtx laeuft (pid: $(pgrep -x mediamtx | tr '\n' ' '))"
    systemctl is-active mediamtx 2>/dev/null
else
    echo "WARNUNG: kein mediamtx-Prozess gefunden - lokaler Leg haette kein Ziel!"
fi
echo ""
echo "--- oeffentliche IP ---"
timeout 10 curl -s https://api.ipify.org 2>/dev/null && echo "" \
  || echo "IP-Abfrage fehlgeschlagen (Netz weg?)"
echo ""

# ----------------------------------------------------------
echo "=== 11. YT-EMPfangsSENSOR: LEBT DAS EVENT JETZT? ==="
/var/www/html/webcam/venv/bin/yt-dlp -e --no-warnings \
  "https://www.youtube.com/@krumelmonster3781/live" 2>/dev/null \
  || echo "Event nicht aufloesbar oder yt-dlp fehlgeschlagen"
echo ""

# ----------------------------------------------------------
echo "=== 12. CRONTAB (Aktive Jobs) ==="
sudo crontab -l 2>/dev/null
echo ""

# ----------------------------------------------------------
echo "=== 13. KERNEL-MELDUNGEN: USB/KAMERA (letzte 24h) ==="
journalctl -k --since "$SINCE" --no-pager 2>/dev/null \
  | grep -iE "usb|uvc|camera|disconnect|reset" | tail -25
echo ""

# ----------------------------------------------------------
echo "=== 14. SYSTEMWEITE AUFFAELLIGKEITEN (OOM, Cron, DSL) ==="
journalctl --since "$SINCE" --no-pager 2>/dev/null \
  | grep -iE "oom|out of memory|CRON|NetworkManager.*disc|pppd|dsl" | tail -30
echo ""

echo "============================================================"
echo " ENDE FORENSIK - $NOW"
echo "============================================================"

} > "$OUT" 2>&1

chmod 644 "$OUT"
echo ""
echo "FERTIG. Die Datei liegt hier:"
echo "  $OUT"
echo ""
echo "Anzeigen/pasten:"
echo "  cat $OUT"
