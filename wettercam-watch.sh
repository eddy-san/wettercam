#!/bin/bash
# wettercam-watch.sh - Monitor fuer YouTube-Stream-Stabilitaet
# Alle 5 Minuten: RSS, Load, FPS, Repeat%, USB-Reset-Counter
#
# WICHTIG: LC_ALL=C erzwingt Punkt als Dezimaltrennzeichen. Ohne das
# scheitert printf("%.2f") auf deutschen Locales an Werten wie "1.86".
#
# FIX 2026-12-09 (LEHRE VOM 08.12., STREAM TOT 13:00-20:44):
#   Der Stream war publikumsseitig ab ~13:00 tot (Bindung Session<->
#   Broadcast gerissen), waehrend INGEST-SENSOR (443 steht) und
#   EMPFANGSSENSOR (Event titelaufloesbar) 7,75 Stunden lang GRUEN
#   blieben. Die Broken pipe um 20:44 war nur die spaete Leichen-
#   bergung, nicht die Ursache. Kein einziger Sensor schaute, ob beim
#   ZUSCHAUER neue Segmente ankommen.
#   NEU: SENSOR 3 - SEGMENT-FRISCHE. Bewegt sich die hoechste HLS-
#   Segment-Nummer (/sq/<n>) des Zuschauer-Manifests zwischen zwei
#   Zyklen nicht -> publikumsseitig tot -> Strike -> Reviver nach
#   3 Strikes (~10-15 min bei 3-5-min-Cron). Dieser eine Messwert
#   haette gestern um 13:05 gemeckert statt um 20:44.
#   Zustaende: FRESH (bewegt sich), STALE (eingefroren!), BASE
#   (Erstmessung), RESET (Event neu angelegt, kleinere Seq-Nr -> neue
#   Baseline, kein Strike), NA (Playlist nicht holbar, z.B. geo-
#   plantes Event noch nicht gestartet -> kein Strike; bei totalem
#   Event greift weiterhin SENSOR 2).
#   Nebenbei: 'fresh='-Feld in der Log-Zeile, LIVE_URL/YTDLP sind
#   jetzt zentrale Variablen, STALE-Alert mit Seq-Nummer im Log.
#
# FIX 2026-12-03 (nach Forensik-Auswertung, 3 gefundene Bugs):
#   1) INGEST-SENSOR: Verglich frisch aufgeloeste DNS-IPs von
#      a.rtmps.youtube.com mit den ESTABLISHED-Sockets. Da die IP-
#      Adressen per DNS-Round-Robin bei jeder Abfrage wechseln,
#      ffmpeg aber die IP vom Prozessstart haelt, schlug der Sensor seit dem
#      03:30-Boot DAUERHAFT falsch an (>130 Strikes/Tag bei laufendem
#      Stream). Neu: Wir pruefen, ob der FFmpeg-Prozess des Streams
#      selbst eine ESTABLISHED-Verbindung mit Remote-Port 443 haelt -
#      gemessen AM PROZESS, nicht am DNS.
#   2) REVIVER-UPTIME: ActiveEnterTimestampMonotonic ist in
#      MIKROSEKUNDEN, /proc/uptime in Sekunden. Die Differenz war ein
#      riesiger NEGATIVER Wert (Log: "Uptime -20230412143s"), damit war
#      die Schutzbedingung UPTIME>=180 nie erfuellt und der Reviver
#      hat trotz Strike-Zahlen >100 NIE eingegriffen.
#      Neu: ps etimes des Python-Prozesses (Sekunden, simpel, korrekt).
#   3) Duplikat des YT-Empfangssensor-Blocks entfernt (lief yt-dlp
#      zweimal pro Zyklus) + Reviver killt beim kalten Start jetzt
#      zuerst Zombie-FFmpegs, bevor er den Dienst startet.
#
# FIX 2026-12-04 (Forensik-Sonde nach D-State-Zombie um 09:07):
#   Der Zombie-ffmpeg ueberlebte SIGKILL von systemd UND ExecStopPost
#   (klassisches D-State-Muster). Bisher war das im Nachhinein nur
#   schwer sichtbar. NEU: YT-ffmpeg-Anzahl, Prozess-State, Alter
#   (etimes) und WCHAN jetzt JEDEN Zyklus in der Log-Zeile protokolliert
#   + eigene Alerts bei ff>=2 und bei D-State. Damit laesst sich spaeter
#   timestamp-genau klaeren, ob Zombies mit den Broken-Pipes
#   zusammenhaengen.
#
# FIX 2026-12-05 (ABSTIMMUNG AUF INTERNEN YT-SLAVE-CHECK IN youtube.py):
#   youtube.py erkennt seit Rev. 2026-12-04 'Slave muxer #0 failed'
#   selbst per FfmpegStderrReader und restartet intern MIT blockierendem
#   wait_for_ingest() (Neustart erst, wenn TCP zum Ingress wieder geht).
#   WAHREND dieser Wartephase melden beide Sensoren hier zurecht rote
#   Struktur (Leg tot, Event tot) - aber ein Revive-Restart waere jetzt
#   KONTRAPRODUKTIV: Er wuerde die intern wartende, sauber getimte
#   Wiederanbindung abschiessen. NEU: Sensor 0 (Wait-Guard) prueft das
#   Journal auf den 30-s-Marker 'YouTube-Ingest nicht erreichbar'.
#   Aktuell gewartet -> Strikes werden NICHT erhoeht, Alarme laufen
#   weiter (Diagnose!), Reviver bleibt ruhig.
#   BUGFIX daneben: usb_reset-Zaehler stand auf 'dmsg' (Kommando
#   existiert nicht) statt 'dmesg' -> Zaehler war seit jeher immer 0.
#
# Logik-Vorteil Prozess-Check: Faellt nur der YouTube-Leg der tee-Kette
# (Szenario 14:13, onfail=ignore), bleibt die Pipe zum Writer heile,
# youtube.py merkt nichts - aber dem ffmpeg FEHLT dann die 443-
# Verbindung und der Sensor schlaegt SOFORT an.

export LC_ALL=C
export LANG=C

LOGFILE="/var/log/wettercam_watch.log"
CNT_FILE="/var/run/yt-dead.count"
SERVICE="youtube-stream.service"

# --- Zentrale Variablen fuer alle YT-Abfragen (seit 2026-12-09) ---
YTDLP="/var/www/html/webcam/venv/bin/yt-dlp"
LIVE_URL="https://www.youtube.com/@krumelmonster3781/live"
# Zustandsspeicher der Segment-Frische: letzte bekannte /sq/<n>-Nummer.
# /var/run liegt im tmpfs -> naechtlicher Reboot setzt sauber auf BASE.
SEG_FILE="/var/run/yt-seq.last"

# 1. Process ID & RSS-Speicher
PID=$(pgrep -f "python.*youtube\.py" | head -1)
if [ -n "$PID" ]; then
    RSS=$(ps -o rss= -p "$PID" 2>/dev/null | tr -d ' ')
else
    PID="NA"
    RSS="NA"
fi

# 2. System Load (1 Minute)
LOAD=$(cut -d' ' -f1 /proc/loadavg)

# 3. FPS & Repeat% aus dem letzten `[Perf]`-Journal-Eintrag (letzte 5 Minuten)
PERF_LINE=$(journalctl -u $SERVICE --since "-5 min" --no-pager 2>/dev/null | \
            grep -m1 "capture .* fps" || true)
if [ -n "$PERF_LINE" ]; then
    CAPTURE_FPS=$(echo "$PERF_LINE" | grep -oP 'capture \K[0-9.]+')
    SENT_FPS=$(echo "$PERF_LINE" | grep -oP 'sent \K[0-9.]+')
    REPEAT_PCT=$(echo "$PERF_LINE" | grep -oP 'repeat \K[0-9]+')
    CAPTURE_FPS="${CAPTURE_FPS:-NA}"
    SENT_FPS="${SENT_FPS:-NA}"
    REPEAT_PCT="${REPEAT_PCT:-NA}"
else
    # Kein Perf-Eintrag gefunden (z.B. direkt nach einem Neustart)
    CAPTURE_FPS="NA"
    SENT_FPS="NA"
    REPEAT_PCT="NA"
fi

# 4. USB-Reset-Counter aus dmesg (kumulativ seit Boot)
USB_RESETS=$(dmesg 2>/dev/null | grep -ciE "usb.*reset")
[ -z "$USB_RESETS" ] && USB_RESETS=0

# 5. Python-Prozess am Leben?
if [ -n "$PID" ] && [ "$PID" != "NA" ] && ps -p "$PID" > /dev/null 2>&1; then
    PROC_STATUS="ALIVE"
else
    PROC_STATUS="MISSING"
fi


# ================================================================
# FORENSIK-SONDE (seit 2026-12-04): YT-FFmpeg-Prozesse vermessen
# Anzahl / State / Alter / WCHAN - jeden Zyklus, in die Log-Zeile.
#   ff      = Anzahl YT-ffmpegs (Muss: 1)
#   stat    = Prozess-State je PID (S=sleeping, R=running, D=uninterruptible!)
#   age     = Prozessalter in Sekunden je PID (zum Zombie-Zeitpunkt-Matchen)
#   wchan   = Kernel-Funktion, in der der Prozess ggf. haengt
# ================================================================
FF_PATTERN="ffmpeg.*rtmps.*youtube"
FF_PIDS=$(pgrep -f "$FF_PATTERN" 2>/dev/null | sort -n)
FF_COUNT=0
FF_STAT="-"
FF_AGE="-"
FF_WCHAN="-"
if [ -n "$FF_PIDS" ]; then
    FF_COUNT=$(echo "$FF_PIDS" | grep -c . || true)
    FF_STAT=""; FF_AGE=""; FF_WCHAN=""
    for _fp in $FF_PIDS; do
        FF_STAT="${FF_STAT}$(ps -o stat= -p "$_fp" 2>/dev/null | tr -d ' ')/"
        FF_AGE="${FF_AGE}$(ps -o etimes= -p "$_fp" 2>/dev/null | tr -d ' '),"
        FF_WCHAN="${FF_WCHAN}$(cat "/proc/$_fp/wchan" 2>/dev/null),"
    done
fi


# ================================================================
# SENSOR 3 - SEGMENT-FRISCHE (NEU 2026-12-09, Lehre vom 08.12.):
# Fragt NICHT die Sendeseite, sondern den ZUSCHAUERPFAD ab.
#   1. yt-dlp -g loest die Live-URL zu direkten HLS-Format-URLs auf.
#   2. curl holt die Media-Playlist (Manifest des Publikums).
#   3. Wir ziehen die hoechste YT-Segment-Nummer (/sq/<n>) und
#      vergleichen sie mit dem letzten Zyklus (SEG_FILE).
# Bewegt sie sich nicht -> das Manifest friert ein -> der Zuschauer
# sieht Schwarzbild, egal wie gesund der lokale Stack ist. Genau
# das gestrige Szenario 13:00-20:44, gegen das Sensor 1 (443-Verbdg.
# existiert) und Sensor 2 (Event titelaufloesbar) beide blind sind.
# Lebenszeichen alle paar Sekunden -> bei 3-5-min-Cron bewegt sich
# eine LIVE-Playlist garantiert zwischen zwei Zyklen.
# ================================================================
FRESH_STATE="NA"
CUR_SEQ=""

# Bis zu 2 Format-URLs probieren (die erste Zeile kann ein Format
# ohne /sq/-Segmente sein, z.B. reines Audioformat).
SEG_URLS=$("$YTDLP" -g --no-warnings "$LIVE_URL" 2>/dev/null | head -2)
for _su in $SEG_URLS; do
    [ -z "$_su" ] && continue
    CUR_SEQ=$(curl -s --max-time 20 "$_su" 2>/dev/null \
              | grep -oE '/sq/[0-9]+' | grep -oE '[0-9]+' | sort -n | tail -1)
    [ -n "$CUR_SEQ" ] && break
done

if [ -n "$CUR_SEQ" ]; then
    LAST_SEQ=$(cat "$SEG_FILE" 2>/dev/null)
    if [ -z "$LAST_SEQ" ]; then
        # Erstmessung (nach Boot / nach Script-Deploy): Baseline setzen,
        # noch keine Aussagekraft -> kein Strike (Schonfrist).
        FRESH_STATE="BASE"
        echo "$CUR_SEQ" > "$SEG_FILE"
    elif [ "$CUR_SEQ" -gt "$LAST_SEQ" ]; then
        # Segmente ruecken vor -> beim Publikum kommt Live-Bild an.
        FRESH_STATE="FRESH"
        echo "$CUR_SEQ" > "$SEG_FILE"
    elif [ "$CUR_SEQ" -lt "$LAST_SEQ" ]; then
        # Kleinere Nummer als letzte Messung = neues Event / neue
        # Ingest-Session (z.B. Studio-Recreate wie am 09.12.). Alte
        # Baseline ist Muell -> neu setzen, KEIN Strike.
        FRESH_STATE="RESET"
        echo "$(date '+%F %T') WATCH: Segment-Seq zurueckgesetzt (${LAST_SEQ} -> ${CUR_SEQ}) - Event vermutlich neu angelegt" >> "$LOGFILE"
        echo "$CUR_SEQ" > "$SEG_FILE"
    else
        # Gleiche Nummer wie letzter Zyklus: Manifest EINGEFROREN.
        # Baseline NICHT ueberschreiben, damit der Zustand als STALE
        # erhalten bleibt, bis sich was bewegt oder der Reviver neu startet.
        FRESH_STATE="STALE"
    fi
else
    # Playlist nicht aufloesbar (Event beendet/geloescht, geplantes
    # Event noch nicht gestartet, yt/curl-Panne). Kein Strike hier:
    # Bei totalem Event meldet SENSOR 2 zurecht rote Struktur; wir
    # wollen bewusst KEINE Strikes auf "Event noch gar nicht live".
    FRESH_STATE="NA"
    # Vorsichtshalber Baseline verwerfen, damit nach einem Event-
    # Wechsel keine alte Nummer als STALE-Falle liegen bleibt.
    rm -f "$SEG_FILE" 2>/dev/null
fi


# ==================== LOGGING ====================
# Format: TIMESTAMP | pid | rss | load | capture | sent | repeat% | usb_reset | status | fresh | ff | stat | age | wchan
# fresh   = Sensor-3-Zustand: FRESH / STALE / BASE / RESET / NA
# Alle FPS-Felder als %s, weil sie "NA" sein koennen (printf %.1f wuerde daran scheitern).
TIMESTAMP=$(date '+%F %T')
printf "%s | pid=%s | rss=%s | load=%s | capture=%s | sent=%s | repeat=%s%% | usb_reset=%s | status=%s | fresh=%s | ff=%s | stat=%s | age=%s | wchan=%s\n" \
    "$TIMESTAMP" "$PID" "$RSS" "$LOAD" "$CAPTURE_FPS" "$SENT_FPS" "$REPEAT_PCT" "$USB_RESETS" "$PROC_STATUS" \
    "$FRESH_STATE" \
    "$FF_COUNT" "$FF_STAT" "$FF_AGE" "$FF_WCHAN" \
    >> "$LOGFILE"

# ==================== ALARME ====================
# repeat% hoch -> Kamera liefert nicht mehr genug Frames
if [ "$REPEAT_PCT" != "NA" ] && [ "$REPEAT_PCT" -gt 50 ] 2>/dev/null; then
    echo "$(date '+%F %T') ALERT: repeat_pct ${REPEAT_PCT}% > 50%" >> "$LOGFILE"
fi

# RSS hoch -> moeglicher Speicher-Leak
if [ "$RSS" != "NA" ] && [ "$RSS" -gt 300000 ] 2>/dev/null; then
    echo "$(date '+%F %T') ALERT: RSS ${RSS} KB > 293 MB" >> "$LOGFILE"
fi

# D-State erkannt -> SIGKILL wirkungslos, nur Diagnose!
# (Kein Revive-Versuch: gegen D-State hilft nur warten oder Reboot.
#  Protokolliert WCHAN, damit spaeter klar ist, worin er festhing.)
case "$FF_STAT" in
    *D*) echo "$(date '+%F %T') ALERT: ffmpeg im D-State (stat=${FF_STAT} wchan=${FF_WCHAN}) - SIGKILL wirkungslos, nur Diagnose" >> "$LOGFILE" ;;
esac

# SEGMENT-FRISCHE STALE (NEU 2026-12-09) -> HLS eingefroren, der
# Zuschauer sieht Schwarzbild, obwohl Sender evtl. "gesund" sendet.
# Strike-Verarbeitung unten im Sensoren-Teil, hier nur das Alert-Logging,
# damit die Alarmchronologie im Log beisammen bleibt.
if [ "$FRESH_STATE" = "STALE" ]; then
    echo "$(date '+%F %T') ALERT: Segment-Frische STALE - HLS-Manifest eingefroren bei sq=${CUR_SEQ} (Send-to-nothing?)" >> "$LOGFILE"
fi


# Prozess weg -> zwischen den Cron-Zyklen gecrasht
# AUSNAHME: Reboot-Fenster 03:28-03:38 -> geplanter Neustart, kein Alert.
# (10# erzwingt dekadische Interpretation, sonst frisst Octal uns den Vergleich.)
if [ "$PROC_STATUS" = "MISSING" ]; then
    HM=$((10#$(date '+%H%M')))
    if [ "$HM" -ge 328 ] && [ "$HM" -le 338 ]; then
        : # geplanter Reboot, Ruhe bewahren
    else
        echo "$(date '+%F %T') ALERT: youtube.py Prozess nicht gefunden" >> "$LOGFILE"
    fi
fi

# capture-fps eingebrochen -> Kamera/Stream haengt oder stottert
if [ "$CAPTURE_FPS" != "NA" ]; then
    FPS_INT=${CAPTURE_FPS%%.*}
    if [ "$FPS_INT" -lt 15 ] 2>/dev/null; then
        echo "$(date '+%F %T') ALERT: capture ${CAPTURE_FPS} fps < 15" >> "$LOGFILE"
    fi
fi

# ================================================================
# ZOMBIE-WAECHTER: Mehr als ein YouTube-FFmpeg bedeutet, dass eine
# alte/haengende Session den Stream-Key festhaelt. YouTube nimmt nur
# EINE Session -> toete alle ausser dem JUENGSTEN ffmpeg-Prozess.
# NEU 2026-12-04: loggt jetzt auch Alter, State und WCHAN der Zombies
# (Forensik: D-state-Zombies ueberleben das kill -9 - das wollen wir
# im Log SEHEN, nicht nur ahnen).
# ================================================================
if [ "$FF_COUNT" -ge 2 ]; then
    ZOMBIES=$(echo "$FF_PIDS" | head -n -1)
    for ZPID in $ZOMBIES; do
        ZSTAT=$(ps -o stat= -p "$ZPID" 2>/dev/null | tr -d ' ')
        ZAGE=$(ps -o etimes= -p "$ZPID" 2>/dev/null | tr -d ' ')
        ZWCHAN=$(cat "/proc/$ZPID/wchan" 2>/dev/null)
        echo "$(date '+%F %T') WATCHDOG: Zombie-FFmpeg ${ZPID} toeten (${FF_COUNT} YT-FFmpegs | stat=${ZSTAT} age=${ZAGE}s wchan=${ZWCHAN})" >> "$LOGFILE"
        kill -9 "$ZPID" 2>/dev/null
    done
fi

# ================================================================
# SENSOR 1 - INGEST-LEG (GEFIXT): Haelt der FFmpeg-Prozess des
# Streams selbst eine ESTABLISHED-Verbindung mit Remote-Port 443?
# Wir fragen NICHT mehr das DNS ab (Round-Robin liefert jedes Mal
# andere IPs als die, die ffmpeg seit dem Start haelt -> Dauer-
# Strikes seit 03:30 trotz laufendem Stream). Wir schauen direkt
# in die Socket-Tabelle des Prozesses. Zeigt youtube.py aufgrund
# eines internen Neustarts (Restart-Pause) gerade KEINEN ffmpeg,
# zaehlen wir das als Strike: drei Strikes in Serie bedeuten dann
# ohnehin, dass etwas ernsthaft haengt - kurzer Encoder-Neustart
# allein erzeugt keinen Revive.
# ================================================================

INGEST_OK=0
if [ "$PROC_STATUS" = "ALIVE" ]; then
    if [ "$FF_COUNT" -ge 1 ]; then
        FF_PID=$(echo "$FF_PIDS" | tail -1)
        # ESTABLISHED-Verbindungen mit Zielport 443, gehoeren sie dem FFmpeg?
        if ss -Htnp state established '( dport = :443 )' 2>/dev/null | grep -q "pid=${FF_PID},"; then
            INGEST_OK=1
        fi
    else
        # ffmpeg fehlt, python lebt -> entweder Writer-Neustart (harmlos)
        # oder Writer haengt ohne ffmpeg (krank). Strike ist hier die
        # richtige Entscheidung: 3x in Serie = Revive greift zu Recht.
        echo "$(date '+%F %T') WARNUNG: kein ffmpeg-Prozess gefunden, python laeuft weiter" >> "$LOGFILE"
    fi
fi


# ================================================================
# SENSOR 2 - YT-EMPFANGSSENSOR (Playback-Seite, unveraendert):
# Lief yt-dlp den Event-Titel zurueck, lebt das Event. Kein
# Publish-Konflikt, wir schauen nur zu.
# LEHRE VOM 08.12.: "titelaufloesbar" heisst NICHT "Live-Bild kommt
# an" - genau diesen blinden Fleck schliesst jetzt SENSOR 3 oben.
# LIVE_URL/YTDLP kommen jetzt aus dem zentralen Variablenblock oben.
# ================================================================
PLAYBACK_OK=0
TITLE=$("$YTDLP" -e --no-warnings "$LIVE_URL" 2>/dev/null | head -1)
if [ -n "$TITLE" ]; then
    PLAYBACK_OK=1
fi

# ================================================================
# SENSOR 0 - WAIT-GUARD (NEU 2026-12-05):
# Wartet youtube.py SELBST gerade im internen wait_for_ingest() auf
# die Leitung (Marker 'YouTube-Ingest nicht erreichbar' im 30-s-
# Rhythmus im Journal), dann ist der "tote" Stream BEKANNT und wird
# intern mit Backoff gemanagt. In dieser Phase:
#   - Alarme laufen weiter (Diagnose-Quelle im Log),
#   - aber der Strike-Zaehler wird GEFROREN -> der Reviver schiesst
#     die intern wartende Wiederanbindung nicht ab.
# Der Marker verschwindet, sobald wait_for_ingest() durch ist;
# laeuft der Stream danach trotzdem weiter nicht, zaehlt das Script
# wieder normal Strikes und der Reviver greift nach 3 Zyklen.
# Suchfenster: 10 Minuten (deckt bis zu 20 Marker-Intervalle ab).
# ================================================================
WAIT_MODE=0
if journalctl -u "$SERVICE" --since "10 min ago" --no-pager 2>/dev/null \
   | grep -q "YouTube-Ingest nicht erreichbar"; then
    WAIT_MODE=1
    echo "$(date '+%F %T') WATCH: Wait-Mode aktiv - youtube.py wartet selbst auf Ingest (intern gemanagt, keine Strikes)" >> "$LOGFILE"
fi

# ================================================================
# STRIKE-ZAEHLER & REVIVER
# Ein Strike pro 5-Min-Zyklus, wenn einer der Sensoren rot ist.
# Nach 3 Strikes in Serie (~15 Min sicherer Tot) -> Revive-Restart.
# Zaehler wird genullt, sobald alle Sensoren gruen sind.
# /var/run liegt im tmpfs -> naechtlicher Reboot setzt sauber auf 0.
# NEU 2026-12-09: SENSOR 3 (Segment-Frische STALE) zaehlt ebenfalls
# als Strike - das ist der Fall, den die Sensoren 1+2 gestern 7,75 h
# lang uebersehen haben.
# NEU 2026-12-05: Bei aktivem Wait-Mode (Sensor 0) KEINE Strike-
# Erhoehung - youtube.py kuemmert sich selbst, extern nur beobachten.
# ================================================================
STRIKES=0


# -- Sensor-Auswertung & Strikes --
if [ "$PROC_STATUS" = "ALIVE" ] && [ "$INGEST_OK" -eq 0 ]; then
    echo "$(date '+%F %T') ALERT: Ingest-Leg tot - ffmpeg ohne 443-Verbindung zu YouTube (Strike)" >> "$LOGFILE"
    STRIKES=1
fi

if [ "$PLAYBACK_OK" -eq 0 ]; then
    echo "$(date '+%F %T') ALERT: YT-Event nicht aufloesbar - Event tot oder Netz weg (Strike)" >> "$LOGFILE"
    STRIKES=1
fi

# SEGMENT-FRISCHE STALE -> Send-to-nothing (NEU 2026-12-09):
# Sender mag gesund sein, Publikum sieht aber nichts mehr. Genau
# das gestrige 13:00-Szenario - hier haette der Reviver um ~13:15
# gerettet statt erst um 20:44/21:00 (per Broken pipe/manuell).
if [ "$FRESH_STATE" = "STALE" ]; then
    echo "$(date '+%F %T') ALERT: Segment-Frische STALE (sq=${CUR_SEQ} unbewegt seit letztem Zyklus) - Strike" >> "$LOGFILE"
    STRIKES=1
fi

if [ "$WAIT_MODE" -eq 1 ]; then
    # Internes Warten erkannt -> Strikes unterdruecken, Zaehlerstand
    # einfrieren (NICHT nullen: danach normal weiterzaehlen, falls der
    # Stream auch nach Ende des Wait-Modes tot bleibt).
    if [ "$STRIKES" -eq 0 ]; then
        : # alles gut, Zaehler wie gehabt nullen (unten)
    else
        echo "$(date '+%F %T') WATCH: Strikes unterdrueckt (Wait-Mode), Zaehler bleibt bei $(cat "$CNT_FILE" 2>/dev/null || echo 0)" >> "$LOGFILE"
        STRIKES=0
    fi
fi

if [ "$STRIKES" -eq 0 ] && [ "$WAIT_MODE" -eq 0 ]; then
    # Alles gut -> Zaehler genullt halten (idempotent, kostet nichts)
    rm -f "$CNT_FILE"
elif [ "$STRIKES" -eq 0 ] && [ "$WAIT_MODE" -eq 1 ]; then
    # Wait-Mode: Zaehlerstand GEFROREN lassen (kein rm, kein increment)
    :
else

    CNT=$(( $(cat "$CNT_FILE" 2>/dev/null || echo 0) + 1 ))
    echo "$CNT" > "$CNT_FILE"

    # -- Revive-Entscheidung --
    ACTIVE=$(systemctl is-active "$SERVICE" 2>/dev/null)

    # UPTIME GEFIXT: ActiveEnterTimestampMonotonic ist Mikrosekunden,
    # /proc/uptime Sekunden -> alte Berechnung lieferte einen gigantischen
    # NEGATIVEN Wert (Log: -20230412143s), die Schutzbedingung war nie
    # erfuellt und der Reviver griff NIE ein. Jetzt simpel und korrekt:
    # Prozess-Laufzeit des Python-Main-Prozesses in Sekunden.
    if [ "$PID" != "NA" ]; then
        UPTIME_SEC=$(ps -o etimes= -p "$PID" 2>/dev/null | tr -d ' ')
    else
        UPTIME_SEC=""
    fi
    UPTIME_SEC=${UPTIME_SEC:-999999}
    # Uptime des Dienstes < 180s -> gerade erst gestartet (Ventilations-,
    # Reboot- oder Revive-Restart): YouTube braucht einen Moment, bis die
    # Ingest-Verbindung steht und das Event live geht. Kein Revive, sonst
    # Endlosschleife direkt nach dem Start.
    if [ "$CNT" -ge 3 ] && [ "$ACTIVE" = "active" ] && [ "$UPTIME_SEC" -ge 180 ]; then
        echo "$(date '+%F %T') REVIVER: 3 Strikes -> Revive-Restart von $SERVICE (Service lief ${UPTIME_SEC}s)" >> "$LOGFILE"
        systemctl stop "$SERVICE"
        sleep 20
        # Zombie-ffmpeg abschiessen, die den Stream-Key festhalten koennten
        pkill -9 -f "ffmpeg.*rtmps.*youtube" 2>/dev/null
        rm -f "$CNT_FILE"
        # Segment-Baseline verwerfen: nach dem Neustart ist die erste
        # Frische-Messung wieder BASE (Schonfrist), kein Fake-STALE.
        rm -f "$SEG_FILE"
        systemctl start "$SERVICE"
        echo "$(date '+%F %T') REVIVER: $SERVICE neu gestartet, Zaehler genullt, Segment-Baseline zurueckgesetzt." >> "$LOGFILE"
    elif [ "$CNT" -ge 3 ] && [ "$ACTIVE" != "active" ]; then
        # Dienst haengt im Stopp/dead -> Zombies weg, dann frisch starten
        echo "$(date '+%F %T') REVIVER: 3 Strikes und Dienst '$ACTIVE' -> Neustart erzwungen" >> "$LOGFILE"
        pkill -9 -f "ffmpeg.*rtmps.*youtube" 2>/dev/null
        rm -f "$CNT_FILE"
        rm -f "$SEG_FILE"
        systemctl start "$SERVICE"
    else
        echo "$(date '+%F %T') REVIVER: Strike $CNT/3 registriert (Uptime ${UPTIME_SEC}s)" >> "$LOGFILE"
    fi
fi
