#!/usr/bin/env python3
"""
cam_status.py - Ampel-Statusseite fuer die Wettercam, Push per SFTP zu WordPress.

Laeuft auf der Stream-Kiste, liest alle lokalen Sensoren:
  - systemctl youtube-stream.service
  - Python-Prozess (pgrep youtube.py)
  - YT-ffmpeg (Anzahl, State, D-State-Check)
  - Ingest-Leg (443-Verbindung des ffmpeg-Prozesses)
  - mtx/HLS (HTTP GET auf die Playlist - HEAD wird von mediamtx mit 405 abgelehnt)
  - Wait-Mode (youtube.py wartet intern auf Ingest?)
  - Perf: capture/sent fps, repeat%, Load, RSS
  - Letzte Events aus /var/log/wettercam_watch.log (ALERT/REVIVER/WATCH)
  - NEU: YT-Empfangssensor, Ingest-Leg-Alerts, Reviver-Strikes,
    USB-Resets, Watchdog-Heartbeat (siehe UPDATE 2026-12-09)

FIX 2026-12-05 R1 (nach erster Feuerprobe als User noname):
  1) PGREP-SELBSTTREFFER: Der Aufruf lief ueber eine Shell
     (sh -c "for p in $(pgrep -f 'ffmpeg.*rtmps.*youtube') ...").
     Die Zwischen-Shell trug den Suchstring in ihrer EIGENEN
     Kommandozeile -> pgrep -f matchte die Shell selbst -> Phantom-
     PID -> "2x ffmpeg" obwohl nur 1 laeuft. Neu: pgrep wird als
     direkte Argumentenliste OHNE Shell aufgerufen (pgrep schliesst
     sich selbst aus, der Python-Parent traegt das Pattern nicht in
     seiner Cmdline).
  2) INGEST-CHECK: Prueft jetzt gegen ALLE echten ffmpeg-PIDs statt
     nur gegen die vermeintlich juengste (die vorher die Phantom-
     Shell war). Laeuft als root oder als Eigentumer des ffmpeg
     (noname), zeigt ss -p die PIDs an.
  3) HLS-CHECK: GET statt HEAD (mediamtx antwortet auf HEAD mit 405,
     was als "Offline" durchging).

FIX 2026-12-05 R2 (nach zweiter Feuerprobe, DSL-Drill):
  4) WAIT-MODE-BLEIBLEIBE: Vorher reichte JEDER "nicht erreichbar"-
     Marker in den letzten 10 Minuten -> die Seite blieb nach
     erfolgreicher Wiederanbindung bis zu 10 Minuten gelb
     ("wartet auf Netz"), obwohl Ingest/Stream laengst gruen waren.
     Neu: Der LETZTE relevante Marker entscheidet. Kommt nach dem
     "nicht erreichbar" ein "wieder erreichbar" (loggt
     wait_for_ingest() beim Durchkommen), ist das Warten beendet.
  5) NEUSTART-ZAEHLER: Vorher zaehlte "grep -c 'Neustart #'" auch
     die 30-s-Wartezeilen mit, deren Grund-Spiegelung den Restart-
     Text enthaelt ("... (Neustart #1: YT-Slave tot ...) - warte auf
     Netz ...") -> 17 statt 2. Neu: Filter in Python, nur echte
     "[Stream] Neustart #"-Zeilen zaehlen.
  6) SFTP-PUSH GEHAERTET: WP_SFTP_REMOTE muss ein DATEI-Pfad sein
     (frueher akzeptierte auch "/" und scheiterte mit undurchsichtigem
     "OSError: Failure"). Fehlende Remote-Verzeichnisse werden
     rekursiv angelegt (Chroot-sicher), und Exceptions werden als
     Logzeile abgefangen statt den Cron-Lauf als Traceback zu killten.
     Die lokale Statusdatei bleibt in jedem Fall geschrieben.

UPDATE 2026-12-09 (Anpassung an den NEUEN Watchdog / Reviver):
  7) EVENT-SCHLUESSEL: Um die neuen Watchdog-Meldungen erweitert
     ("Ingest-Leg tot", "YT-Event nicht aufloesbar",
     "capture ... fps < 15", "REVIVER: Strike x/y") - Reviver- und
     Sensor-Zeilen werden in der Ereignisliste rot eingefaerbt.
  8) NEUE SENSOREN aus dem Watch-Log (Analysefenster: letzte
     4000 Zeilen):
     - YT-Empfangssensor: Alter des letzten "YT-Event nicht
       aufloesbar"-Alerts. Da das Watch-Log KEINE explizite
       Recovery-Zeile schreibt, entscheidet die Aktualitaet:
       < 10 min = ROT, 10-15 min = GELB, aelter/keiner = GRUEN.
     - Ingest-Leg: Alter des letzten "Ingest-Leg tot"-Alerts,
       als Kreuzcheck zur eigenen ss-Pruefung (Watchdog-Meinung
       vs. direkt gemessene Realitaet).
     - Reviver: Anzahl der Strikes der letzten 24 h.
     - USB/Cam: usb_reset-Zaehler aus der letzten Metric-Zeile.
     - Watchdog-Heartbeat: Alter der letzten Metric-Zeile -
       laeuft der Watchdog selbst noch?
  9) AMPEL 'Stream gesamt' IST JETZT VIEWERZENTRISCH: Ein frischer
     YT-Event-Alert stuft die Gesamtlampe ab, auch wenn Pipeline und
     Ingest intern gruen sind - die Seite kann nicht mehr gruen
     zeigen, waehrend fuer die Zuschauer nichts ankommt (Szenario
     vom 09.12., Alerts 12:20-13:35 bei intern intakter Kette).
 10) Ereignisliste: bis zu 8 Events statt 6 (bei laengeren
     Alert-Phasen sonst nur ein Ausschnitt sichtbar).

UPDATE 2026-12-11 (Temperatur-Sensoren CPU + NVMe):
 11) HARDWARE-BEFUND: sensors-detect findet auf dem NiPoGi E1
     (N97) KEINEN Super-I/O-Chip -> der EC-regelte Luefter gibt
     kein Tacho-Signal (RPM) an Linux her. Fall C.
     Stattdessen sind zwei Temperaturen sauber lesbar und dienen
     als Luefter-Fruehwarnindikator (Lager/Staub = langsamer
     Temp-Anstieg bei gleichem Load):
       - CPU (coretemp, "Package id 0"): <80 GRUEN, 80-90 GELB,
         >90 ROT (Tjunction 105 C, N97 ist fuer 24/7 designed)
       - NVMe (Composite): <70 GRUEN, 70-80 GELB, >80 ROT
 12) HWMON-SUCHE UEBER DEN NAMEN, NICHT UEBER DIE NUMMER:
     /sys/class/hwmon/hwmonN-Indizes wandern bei Kernel-Updates.
     Wir scannen alle hwmon-Dirs auf name=="coretemp" (Label
     "Package id 0", Fallback: erste temp*_input) und
     name=="nvme" (Label "Composite", Fallback: erste temp*_input).
     Milligrad -> Celsius. Fehlt ein Sensor (Pfad weg, Modul
     nicht geladen) -> ehrliche GELB-Zeile "Sensor nicht lesbar",
     NIEMALS falsch-rot (gleiche Graceful-Philosophie wie
     'ss -p ohne Rechte').
 13) Kein lm-sensors-Subprozess noetig: direktes /sys-Lesen als
     root (Cron) oder noname (hwmon ist world-readable).

SFTP-Konfiguration liegt in /var/www/html/webcam/.env:
  WP_SFTP_HOST=..., WP_SFTP_PORT=22, WP_SFTP_USER=...,
  WP_SFTP_PASS=... (ODER WP_SFTP_KEY=/pfad/zum/key),
  WP_SFTP_REMOTE=/camstatus.html   <-- DATEI-Pfad, z.B. /camstatus.html
Ohne SFTP-Konfiguration: nur lokale Datei, kein Upload (kein Fehler).
"""

import html
import os
import re
import subprocess
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DOTENV = BASE_DIR / ".env"

SERVICE = "youtube-stream.service"
LOGFILE = Path("/var/log/wettercam_watch.log")
MTX_HLS_URL = "http://127.0.0.1:8888/wettercam/index.m3u8"
LOCAL_OUT = BASE_DIR / "static" / "camstatus.html"
REFRESH_SECONDS = 120

# ---- Temperatur-Schwellen (UPDATE 2026-12-11) ----
CPU_WARN_C = 80.0    # GELB ab hier
CPU_CRIT_C = 90.0    # ROT ab hier (Tjunction 105)
NVME_WARN_C = 70.0
NVME_CRIT_C = 80.0

# ---- Vokabular des NEUEN Watchdogs (Update 2026-12-09) ----
LOG_LINES_WINDOW = 4000          # ~5-7 Tage Metric-Zeilen, genug fuer 24 h Analyse
EVENT_KEYS = ("ALERT", "REVIVER", "WATCH:", "Zombie",
              "Ingest-Leg", "YT-Event", "fps < 15")
KW_YT_EVENT = "YT-Event nicht aufloesbar"
KW_INGEST_LEG = "Ingest-Leg tot"
KW_CAPTURE_LOW = "fps < 15"
ALERT_FRESH_MIN = 10.0           # juenger als das = aktuell/kritisch
ALERT_STALE_MIN = 15.0           # aelter als das = vermutlich verheilt

# --------------------------- .env laden ---------------------------

def load_env():
    if DOTENV.exists():
        for line in DOTENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

# --------------------------- Shell-Helfer ---------------------------

def sh(cmd: str) -> str:
    """Shell-Aufruf fuer einfache Befehle (KEINE pgrep-Patterns hierrein!)."""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=20)
        return (r.stdout or "").strip()
    except Exception:
        return ""

def run_list(args, timeout: int = 15) -> str:
    """Direkter Aufruf ohne Shell-Zwischenschritt (pgrep-Selbstmatch-Schutz)."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "").strip()
    except Exception:
        return ""

def sh_lines(cmd: str, limit: int = 200):
    out = sh(cmd)
    if not out:
        return []
    return out.splitlines()[-limit:]

def parse_ts(line: str):
    """Zeitstempel am Zeilenanfang 'YYYY-MM-DD HH:MM:SS' -> datetime | None."""
    try:
        return datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None

# --------------------------- Temperatur-Sensoren ---------------------------
# (UPDATE 2026-12-11) Suche ueber hwmon-NAME, nicht ueber die Nummer -
# die Indizes wandern bei Kernel-Updates. Milligrad -> Celsius.

def _read_int(path: Path):
    try:
        v = int(path.read_text().strip())
        return v
    except (OSError, ValueError):
        return None

def _hwmon_temp(chip_name: str, preferred_label: str):
    """
    Liest die Temperatur eines hwmon-Chips.
    Bevorzugt das temp*-Input mit passendem Label (z.B. 'Package id 0'
    bei coretemp, 'Composite' bei nvme), sonst die erste temp*_input.
    Rueckgabe: float Celsius oder None (Sensor nicht lesbar).
    """
    hw_root = Path("/sys/class/hwmon")
    if not hw_root.is_dir():
        return None
    candidates = []       # (priority, value_millideg)
    fallback = None
    for d in sorted(hw_root.iterdir()):
        try:
            if d.name == "device":
                continue
            name_f = d / "name"
            if not name_f.is_file():
                continue
            if name_f.read_text(errors="replace").strip() != chip_name:
                continue
        except OSError:
            continue
        for tf in sorted(d.glob("temp*_input")):
            val = _read_int(tf)
            if val is None or val <= -40000:   # unplausibel (< -40 C)
                continue
            label = ""
            lf = tf.with_name(tf.name.replace("_input", "_label"))
            if lf.is_file():
                label = lf.read_text(errors="replace").strip()
            if label == preferred_label:
                candidates.append((0, val))    # exakter Treffer gewinnt
            else:
                if fallback is None:
                    fallback = val
    if candidates:
        return candidates[0][1] / 1000.0
    if fallback is not None:
        return fallback / 1000.0
    return None

def read_temps():
    """CPU- (coretemp Package) und NVMe- (Composite) Temperatur in Celsius."""
    cpu = _hwmon_temp("coretemp", "Package id 0")
    nvme = _hwmon_temp("nvme", "Composite")
    return cpu, nvme

# --------------------------- Sensoren ---------------------------

def collect():
    s = {}

    # 1. Service-Zustand
    s["service"] = sh(f"systemctl is-active {SERVICE}") or "unknown"

    # 2. Python-Prozess
    pid = run_list(["pgrep", "-f", r"python.*youtube\.py"]).splitlines()
    pid = pid[0] if pid else ""
    s["python_pid"] = pid or None
    s["rss_mb"] = None
    s["uptime_s"] = None
    if pid:
        rss_kb = run_list(["ps", "-o", "rss=", "-p", pid]).strip()
        et = run_list(["ps", "-o", "etimes=", "-p", pid]).strip()
        if rss_kb.isdigit():
            s["rss_mb"] = int(rss_kb) // 1024
        if et.isdigit():
            s["uptime_s"] = int(et)

    # 3. YT-ffmpeg-Prozesse
    #    WICHTIG: pgrep als Argumentenliste OHNE Shell (R1-Fix 1).
    raw = run_list(["pgrep", "-f", "ffmpeg.*rtmps.*youtube"])
    ff_pids = sorted([p for p in raw.split() if p.isdigit()], key=int)
    pairs = []
    for fp in ff_pids:
        st = run_list(["ps", "-o", "stat=", "-p", fp]).strip()
        if st:  # Prozess zwischenzeitlich gestorben -> ueberspringen
            pairs.append((fp, st))
    s["ff_list"] = pairs
    s["ff_count"] = len(pairs)
    s["d_state"] = any(st.startswith("D") for _, st in pairs)

    # 4. Ingest-Leg: haelt IRGENDEIN echter ffmpeg eine 443-Verbindung?
    #    Pruefung gegen ALLE ffmpeg-PIDs (R1-Fix 2). ss -p zeigt PIDs nur
    #    fuer eigene Prozesse an: als root oder als noname (Eigentuemer des
    #    ffmpeg) funktioniert das; fremde PIDs faellt der Check auf
    #    "nicht verifizierbar" statt falsch-rot zurueck (siehe classify()).
    ingest_ok = False
    ingest_verifiable = False
    if pairs:
        # Socket-Tabelle OHNE Shell (Klammern im Filter-Argument!)
        ss_out = run_list(["ss", "-Htnp", "state", "established",
                           "( dport = :443 )"])
        for fp, _ in pairs:
            if f"pid={fp}," in ss_out:
                ingest_ok = True
                ingest_verifiable = True
                break
        # ss hat PIDs ueberhaupt gezeigt? (Ohne Rechte steht dort kein "pid=")
        ingest_verifiable = ingest_verifiable or ("pid=" in ss_out)
    s["ingest_ok"] = ingest_ok
    s["ingest_verifiable"] = ingest_verifiable

    # 5. mtx / HLS lokal empfangbar?
    #    GET statt HEAD (R1-Fix 3): mediamtx beantwortet HEAD auf der
    #    Playlist mit 405, was vorher falsch als "Offline" gewertet wurde.
    s["mtx_ok"] = False
    try:
        req = urllib.request.Request(MTX_HLS_URL)  # Standard = GET
        with urllib.request.urlopen(req, timeout=4) as resp:
            resp.read(64)  # ein Stueck lesen, dann ist der Status echt
            s["mtx_ok"] = (resp.status == 200)
    except Exception:
        s["mtx_ok"] = False

    # 6. Wait-Mode: wartet youtube.py intern auf den Ingest?
    #    R2-Fix 4: Der LETZTE relevante Marker entscheidet. Kommt nach dem
    #    "nicht erreichbar" ein "wieder erreichbar" (loggt wait_for_ingest()
    #    beim Durchkommen), ist das Warten beendet.
    jrn = sh_lines(f"journalctl -u {SERVICE} --since '-10 min' --no-pager",
                   limit=500)
    s["wait_mode"] = False
    for l in jrn:
        if "YouTube-Ingest nicht erreichbar" in l:
            s["wait_mode"] = True
        elif "YouTube-Ingest wieder erreichbar" in l:
            s["wait_mode"] = False

    # 7. Letzte [Perf]-Zeile parsen (capture/sent/repeat/Load)
    s["perf"] = None
    perf_lines = [l for l in jrn if "capture" in l and "fps" in l]
    if perf_lines:
        m = re.search(r"capture ([0-9.]+) fps \| sent ([0-9.]+) fps "
                      r"\(repeat (\d+)%\) \| Load: ([0-9.]+)", perf_lines[-1])
        if m:
            s["perf"] = {
                "capture": float(m.group(1)),
                "sent": float(m.group(2)),
                "repeat": int(m.group(3)),
                "load": float(m.group(4)),
            }

    # 8. Neustart-Zaehler aus dem Journal (letzte 24 h)
    #    R2-Fix 5: nur echte Restart-Entscheidungszeilen
    #    ("[Stream] Neustart #") zaehlen.
    jr_all = sh_lines(f"journalctl -u {SERVICE} --since '-24 h' --no-pager",
                      limit=100000)
    s["restarts_24h"] = sum(1 for l in jr_all if "[Stream] Neustart #" in l)

    # 8b. Temperaturen (UPDATE 2026-12-11): CPU + NVMe ueber hwmon-Namen
    s["cpu_temp_c"], s["nvme_temp_c"] = read_temps()

    # 9. Watch-Log-Analyse fuer den NEUEN Watchdog (Update 2026-12-09):
    #    - Events (letzte 8 Zeilen mit EVENT_KEYS, juengste zuerst)
    #    - Alter des letzten YT-Event-/Ingest-Leg-/Capture-Low-Alerts
    #      (Watch-Log schreibt KEINE Recovery-Zeile -> Aktualitaet zaehlt)
    #    - Reviver-Strikes der letzten 24 h
    #    - usb_reset + Heartbeat aus der letzten Metric-Zeile
    now = datetime.now()
    s["events"] = []
    s["yt_alert_age_min"] = None
    s["ingestleg_alert_age_min"] = None
    s["caplow_alert_age_min"] = None
    s["reviver_24h"] = 0
    s["reviver_last"] = None
    s["usb_reset"] = None
    s["watch_age_min"] = None
    if LOGFILE.exists():
        try:
            lines = LOGFILE.read_text(errors="replace") \
                              .splitlines()[-LOG_LINES_WINDOW:]
            rev_24h = []
            for l in reversed(lines):
                l = l.strip()
                if not l:
                    continue
                if any(k in l for k in EVENT_KEYS):
                    if len(s["events"]) < 8:
                        s["events"].append(l)
                ts = parse_ts(l)
                if ts is None:
                    continue
                age = (now - ts).total_seconds() / 60.0
                if age < 0:
                    age = 0.0
                if (KW_YT_EVENT in l and s["yt_alert_age_min"] is None):
                    s["yt_alert_age_min"] = age
                if (KW_INGEST_LEG in l and s["ingestleg_alert_age_min"] is None):
                    s["ingestleg_alert_age_min"] = age
                if (KW_CAPTURE_LOW in l and s["caplow_alert_age_min"] is None):
                    s["caplow_alert_age_min"] = age
                if ("REVIVER:" in l and "| status=" not in l):
                    rev_24h.append(l)
                if ("| status=" in l and s["watch_age_min"] is None):
                    s["watch_age_min"] = age
                    m = re.search(r"usb_reset=(\d+)", l)
                    if m:
                        s["usb_reset"] = int(m.group(1))
            # Reviver nur innerhalb 24 h zaehlen (vorwaerts fuer
            # "letzter Strike" = juengste Meldung)
            rev_24h_filtered = []
            for l in reversed(rev_24h):          # aelteste zuerst
                ts = parse_ts(l)
                if ts and (now - ts) <= timedelta(hours=24):
                    rev_24h_filtered.append(l)
            s["reviver_24h"] = len(rev_24h_filtered)
            if rev_24h_filtered:
                s["reviver_last"] = rev_24h_filtered[-1]
        except Exception:
            pass

    return s

# --------------------------- Ampel-Logik ---------------------------

def classify(s):
    """Liefert Liste von (Titel, Zustand, Detail) - Zustand: ok|warn|crit."""
    rows = []

    def add(title, state, detail):
        rows.append((title, state, detail))

    def fmt_age(mins):
        if mins is None:
            return "kein Alert"
        if mins < 60:
            return f"vor {mins:.0f} min"
        return f"vor {mins / 60:.1f} h"

    yt_fresh = (s["yt_alert_age_min"] is not None
                and s["yt_alert_age_min"] <= ALERT_FRESH_MIN)
    leg_fresh = (s["ingestleg_alert_age_min"] is not None
                 and s["ingestleg_alert_age_min"] <= ALERT_FRESH_MIN)

    # --- Stream gesamt (Update 9: viewerzentrisch) ---
    overall = "crit"
    if s["service"] == "active" and s["ff_count"] == 1 and s["ingest_ok"]:
        overall = "ok"
        if s["wait_mode"]:
            overall = "warn"
        if yt_fresh:
            # Pipeline intern gruen, aber Empfangssensor meldet: fuer die
            # Zuschauer kommt (noch) nichts an -> mind. Gelb.
            overall = "warn"
    elif s["service"] == "active":
        overall = "warn"
    if leg_fresh and not s["ingest_ok"] and overall != "crit":
        overall = "crit"
    add("Stream gesamt", overall,
        "Alle Legs stehen, Ingest verbunden, Event auflösbar" if overall == "ok"
        else "Intern gemanagt - wartet auf Netz/Ingest" if s["wait_mode"]
        else "Empfangssensor meldet Problem (Details unten)" if yt_fresh
        else "Eingeschraenkt oder tot - Details siehe unten")

    # --- Service ---
    add("Dienst (systemd)", "ok" if s["service"] == "active" else "crit",
        f"youtube-stream.service: {s['service']}")

    # --- Python ---
    if s["python_pid"]:
        up = s["uptime_s"] or 0
        up_txt = (f"{up // 3600} h {(up % 3600) // 60} min" if up >= 3600
                  else f"{up // 60} min")
        rss = s["rss_mb"] or 0
        st = "ok" if rss < 500 else "warn"
        add("Steuerung (youtube.py)", st,
            f"PID {s['python_pid']} | Uptime {up_txt} | RSS {rss} MB")
    else:
        add("Steuerung (youtube.py)", "crit", "Prozess nicht gefunden!")

    # --- ffmpeg ---
    if s["ff_count"] == 1 and not s["d_state"]:
        add("Encoder (ffmpeg)", "ok", "1x ffmpeg, State "
            + (s["ff_list"][0][1] if s["ff_list"] else "?"))
    elif s["ff_count"] == 0:
        add("Encoder (ffmpeg)", "crit", "Kein YT-ffmpeg aktiv (Neustart?)")
    else:
        add("Encoder (ffmpeg)", "crit" if s["d_state"] else "warn",
            f"{s['ff_count']}x ffmpeg" + (" | D-STATE!" if s["d_state"] else "")
            + " | Zombie-Waechter prueft")

    # --- Ingest (eigene Direktmessung) ---
    if s["ingest_ok"]:
        add("YouTube-Ingest (443)", "ok",
            "Verbindung zu a.rtmps.youtube.com steht")
    elif s["ingest_verifiable"]:
        add("YouTube-Ingest (443)", "crit",
            "Keine 443-Verbindung des ffmpeg"
            + (" - wartet intern auf Leitung" if s["wait_mode"] else "!"))
    else:
        # ss -p durfte die PIDs nicht sehen (Rechte) -> ehrlich unbekannt
        # statt falsch-rot; als root im Cron tritt das nie auf.
        add("YouTube-Ingest (443)", "warn",
            "Status nicht verifizierbar (ss -p ohne Rechte) - "
            "als root oder Script-Eigentuemer des ffmpeg ausfuehren")

    # --- Ingest-Leg aus Watchdog-Sicht (NEU: Kreuzcheck) ---
    leg_age = s["ingestleg_alert_age_min"]
    if leg_fresh:
        if s["ingest_ok"]:
            add("Ingest-Leg (Watchdog)", "warn",
                f"Letzter Alert {fmt_age(leg_age)}, eigene Pruefung sieht "
                f"Verbindung - transient oder gerade geheilt")
        else:
            add("Ingest-Leg (Watchdog)", "crit",
                f"Watchdog meldet toten Ingest-Leg {fmt_age(leg_age)} "
                f"- stimmt mit eigener Pruefung ueberein")
    else:
        add("Ingest-Leg (Watchdog)", "ok",
            f"Kein aktueller Alert ({fmt_age(leg_age)})" if leg_age is not None
            else "Kein Alert im Logfenster")

    # --- YT-Event / Empfangssensor (NEU) ---
    yt_age = s["yt_alert_age_min"]
    if yt_age is None or yt_age > ALERT_STALE_MIN:
        add("YouTube-Event (Empfang)", "ok",
            "Event auflösbar - kein aktueller Alarm des Empfangssensors")
    elif yt_fresh:
        add("YouTube-Event (Empfang)", "crit",
            f"Event seit {fmt_age(yt_age)} nicht auflösbar - Zuschauer "
            f"sehen ggf. nichts (Publish-Klick oder neuer Stream nötig)")
    else:
        add("YouTube-Event (Empfang)", "warn",
            f"Letzter Alert {fmt_age(yt_age)} - moeglicherweise noch "
            f"nicht vollstaendig verheilt")

    # --- Reviver-Strikes (NEU) ---
    if s["reviver_24h"]:
        st = "warn" if s["reviver_24h"] <= 3 else "crit"
        last = s["reviver_last"] or "?"
        add("Reviver-Strikes (24 h)", st,
            f"{s['reviver_24h']} Strike(s) in den letzten 24 h | "
            f"letzter: {last}")
    else:
        add("Reviver-Strikes (24 h)", "ok",
            "Keine Strikes - Reviver musste nicht eingreifen")

    # --- mtx/HLS ---
    add("HLS lokal (MediaMTX)", "ok" if s["mtx_ok"] else "warn",
        "Playlist erreichbar (Safari/Browser-Feed)"
        if s["mtx_ok"]
        else "Offline - heilt beim naechsten planbaren Restart (YT laeuft weiter)")

    # --- Perf ---
    if s["perf"]:
        p = s["perf"]
        state = "ok"
        detail = (f"capture {p['capture']:.1f} fps | sent {p['sent']:.1f} fps | "
                  f"repeat {p['repeat']}% | Load {p['load']:.2f}")
        if p["repeat"] > 70 or p["capture"] < 10:
            state = "warn"
            detail += " | Kamera liefert wenige Frames"
        cla = s["caplow_alert_age_min"]
        if cla is not None and cla <= ALERT_FRESH_MIN:
            state = "warn" if state == "ok" else state
            detail += f" | Watchdog-Alert 'fps < 15' {fmt_age(cla)}"
        add("Bildqualitaet / Performance", state, detail)
    else:
        add("Bildqualitaet / Performance", "warn",
            "Keine aktuelle [Perf]-Zeile (Neustart oder Log-Flaute)")

    # --- Neustarts ---
    add("Interne Neustarts (24 h)",
        "ok" if s["restarts_24h"] <= 2 else "warn",
        f"{s['restarts_24h']} automatische ffmpeg-Neustarts in den letzten 24 h")

    # --- USB / Kamera-Stabilitaet (NEU) ---
    if s["usb_reset"] is not None:
        add("USB / Kamera (Resets)", "ok" if s["usb_reset"] == 0 else "warn",
            f"usb_reset={s['usb_reset']} laut letzter Watchdog-Messung")
    else:
        add("USB / Kamera (Resets)", "warn",
            "Keine Metric-Zeile im Logfenster - Watchdog-Format pruefen")

    # --- Watchdog-Heartbeat (NEU): lebt der Watchdog selbst? ---
    wa = s["watch_age_min"]
    if wa is None:
        add("Watchdog-Heartbeat", "crit",
            "Keine Metric-Zeile gefunden - laeuft der Watchdog/Cron?")
    elif wa <= 10:
        add("Watchdog-Heartbeat", "ok",
            f"Letzte Messung {fmt_age(wa)} - Watchdog aktiv")
    else:
        add("Watchdog-Heartbeat", "crit",
            f"Letzte Messung {fmt_age(wa)} - Watchdog schläft/tot!")

    # --- Temperatur CPU (UPDATE 2026-12-11) ---
    # Luefter-Fruehwarnindikator: steigt die Temp bei gleichem Load
    # langsam ueber Wochen, ist es Staub/Lager, nicht die Last.
    cpu = s.get("cpu_temp_c")
    if cpu is None:
        add("CPU-Temperatur", "warn",
            "Sensor nicht lesbar (coretemp fehlt im hwmon?)")
    elif cpu >= CPU_CRIT_C:
        add("CPU-Temperatur", "crit",
            f"{cpu:.0f} °C - Throttling naht (Tjunction 105 °C), "
            f"Luefter/Kuehlung pruefen!")
    elif cpu >= CPU_WARN_C:
        add("CPU-Temperatur", "warn",
            f"{cpu:.0f} °C - warm fuer Dauerbetrieb, Trend beobachten")
    else:
        add("CPU-Temperatur", "ok",
            f"{cpu:.0f} °C - entspannt (N97 24/7-tauglich)")

    # --- Temperatur NVMe (UPDATE 2026-12-11) ---
    nvme = s.get("nvme_temp_c")
    if nvme is None:
        add("SSD-Temperatur (NVMe)", "warn",
            "Sensor nicht lesbar (nvme-hwmon fehlt?)")
    elif nvme >= NVME_CRIT_C:
        add("SSD-Temperatur (NVMe)", "crit",
            f"{nvme:.0f} °C - zu heiss, drohender Throttle/Altersverschleiss")
    elif nvme >= NVME_WARN_C:
        add("SSD-Temperatur (NVMe)", "warn",
            f"{nvme:.0f} °C - warm, airflow im Auge behalten")
    else:
        add("SSD-Temperatur (NVMe)", "ok",
            f"{nvme:.0f} °C - komfortabel")

    return rows

# --------------------------- HTML ---------------------------

STATE_TXT = {"ok": "GR&Uuml;N", "warn": "GELB", "crit": "ROT"}

CSS = """
* { margin: 0; padding: 0; box-sizing: border-box; }
body {
  font-family: -apple-system, 'Segoe UI', Roboto, sans-serif;
  background: #101218; color: #e8e9ee;
  display: flex; justify-content: center; padding: 24px 16px;
}
.wrap { width: 100%; max-width: 760px; }
h1 { font-size: 22px; font-weight: 600; margin-bottom: 2px; }
.sub { color: #8a8fa3; font-size: 13px; margin-bottom: 20px; }
.grid { display: grid; grid-template-columns: 1fr; gap: 12px; }
@media (min-width: 520px) { .grid { grid-template-columns: 1fr 1fr; } }
.card {
  background: #171a22; border: 1px solid #232836; border-radius: 12px;
  padding: 14px 16px; display: flex; align-items: center; gap: 14px;
}
.card.crit { border-color: #57333a; }
.ampel {
  width: 22px; height: 56px; border-radius: 11px; background: #22252e;
  display: flex; flex-direction: column; justify-content: space-between;
  padding: 5px 0; flex-shrink: 0; border: 1px solid #2c3140;
}
.lamp { width: 12px; height: 12px; border-radius: 50%; margin: 0 auto;
        background: #2a2d38; }
.lamp.on-r { background: #ff5252; box-shadow: 0 0 10px #ff5252aa; }
.lamp.on-y { background: #ffd54f; box-shadow: 0 0 10px #ffd54faa; }
.lamp.on-g { background: #4fe07a; box-shadow: 0 0 10px #4fe07aaa; }
.txt .t { font-size: 14px; font-weight: 600; }
.txt .s { font-size: 12.5px; color: #a7adc2; margin-top: 3px; line-height: 1.45; }
.events { margin-top: 20px; }
.events h2 { font-size: 13px; color: #8a8fa3; text-transform: uppercase;
             letter-spacing: .06em; margin-bottom: 8px; }
.ev {
  font-family: ui-monospace, 'SF Mono', Menlo, monospace; font-size: 11.5px;
  background: #14161d; border-left: 3px solid #4a5568;
  padding: 7px 10px; border-radius: 6px;
  color: #9aa1b5; margin-bottom: 6px; white-space: pre-wrap;
  word-break: break-all;
}
.ev.alert { border-left-color: #ff5252; color: #e0aab0; }
.ev.watch { border-left-color: #ffd54f; color: #d8caa0; }
.foot { margin-top: 18px; color: #5d6373; font-size: 11.5px; text-align: center; }
.foot a { color: #7a7fb5; text-decoration: none; }
"""

ALERT_CLASS_KEYS = ("ALERT", "Zombie", "REVIVER", "Ingest-Leg",
                    "YT-Event", "fps < 15")

def render(rows, events, stamp):
    cards = []
    for title, state, detail in rows:
        cards.append(f"""
      <div class="card {state}">
        <div class="ampel">
          <div class="lamp {'on-r' if state == 'crit' else ''}"></div>
          <div class="lamp {'on-y' if state == 'warn' else ''}"></div>
          <div class="lamp {'on-g' if state == 'ok' else ''}"></div>
        </div>
        <div class="txt">
          <div class="t">{html.escape(title)}</div>
          <div class="s">{html.escape(detail)}</div>
        </div>
      </div>""")

    ev_blocks = []
    for e in events:
        cls = "alert" if any(k in e for k in ALERT_CLASS_KEYS) else "watch"
        ev_blocks.append(f'<div class="ev {cls}">{html.escape(e)}</div>')
    ev_html = "\n".join(ev_blocks) if ev_blocks else \
        '<div class="ev">Keine besonderen Ereignisse - ruhiger Betrieb.</div>'

    states_summary = ", ".join(sorted({STATE_TXT[r[1]] for r in rows}))
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{REFRESH_SECONDS}">
<title>Wettercam-Status - N&uuml;rnberg-Ost</title>
<style>{CSS}</style>
</head>
<body>
  <div class="wrap">
    <h1>Wettercam-Status</h1>
    <div class="sub">N&uuml;rnberg-Laufamholz &middot; Aktiv: {states_summary} &middot;
      aktualisiert {stamp}</div>
    <div class="grid">{''.join(cards)}
    </div>
    <div class="events">
      <h2>Letzte Ereignisse (Watchdog-Log)</h2>
      {ev_html}
    </div>
    <div class="foot">
      Auto-Refresh alle {REFRESH_SECONDS // 60} min &middot; generiert von cam_status.py
      &middot; <a href="/">zur Webcam</a>
    </div>
  </div>
</body>
</html>
"""

# --------------------------- SFTP-Push ---------------------------

def _sftp_mkdir_p(sftp, rdir: str) -> None:
    """Legt ein Remote-Verzeichnis rekursiv an (Chroot-sicher)."""
    cur = ""
    for part in rdir.strip("/").split("/"):
        if not part:
            continue
        cur += "/" + part
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)
        except IOError:
            # Manche Server antworten auf stat von "/" mit IOError statt
            # FileNotFoundError - dann einfach weiter versuchen.
            pass

def push_sftp(local_path: Path) -> bool:
    """
    R2-Fix 6: gehaerteter Push.

      - WP_SFTP_REMOTE muss ein DATEI-Pfad sein (z.B. /camstatus.html),
        nicht nur ein Verzeichnis. Sonst klarer Log-Ausstieg.
      - Fehlende Remote-Verzeichnisse werden rekursiv angelegt.
      - Jede Exception wird gefangen und als Logzeile ausgegeben -
        der Cron-Lauf stirbt nie am Traceback, die lokale Datei
        bleibt in jedem Fall geschrieben (passiert vor dem Push).
    """
    host = os.getenv("WP_SFTP_HOST", "")
    if not host:
        return False
    port = int(os.getenv("WP_SFTP_PORT", "22"))
    user = os.getenv("WP_SFTP_USER", "")
    pw = os.getenv("WP_SFTP_PASS", "")
    key = os.getenv("WP_SFTP_KEY", "")
    remote = os.getenv("WP_SFTP_REMOTE", "")

    if not (user and remote):
        print("[SFTP] WP_SFTP_USER/WP_SFTP_REMOTE fehlen - kein Upload")
        return False

    # Validierung: Remote muss ein DATEI-Pfad mit Verzeichnis davor sein
    base = remote.rstrip("/")
    if not base or base.count("/") < 1:
        print(f"[SFTP] WP_SFTP_REMOTE='{remote}' ist kein Dateipfad "
              f"(Beispiel: /camstatus.html oder /uploads/camstatus/index.html)")
        return False

    transport = None
    try:
        import paramiko  # erst hier importieren: nur noetig, wenn gepusht wird
        transport = paramiko.Transport((host, port))
        if key:
            pkey = paramiko.RSAKey.from_private_key_file(key) \
                if key.endswith("rsa") else paramiko.Ed25519Key \
                .from_private_key_file(key)
            transport.connect(username=user, pkey=pkey)
        else:
            transport.connect(username=user, password=pw)

        sftp = paramiko.SFTPClient.from_transport(transport)
        # Remote-Verzeichnis anlegen, falls fehlend
        rdir = "/".join(base.split("/")[:-1])
        if rdir:
            try:
                sftp.stat(rdir)
            except (FileNotFoundError, IOError):
                _sftp_mkdir_p(sftp, rdir)

        sftp.put(str(local_path), base)
        sftp.close()
        print(f"[SFTP] Hochgeladen: {base}")
        return True
    except Exception as e:
        print(f"[SFTP] Upload fehlgeschlagen: {type(e).__name__}: {e}")
        return False
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

# --------------------------- Main ---------------------------

def main():
    load_env()
    LOCAL_OUT.parent.mkdir(parents=True, exist_ok=True)

    s = collect()
    rows = classify(s)
    stamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    page = render(rows, s["events"], stamp)

    LOCAL_OUT.write_text(page, encoding="utf-8")
    print(f"[Local] {LOCAL_OUT} geschrieben ({stamp})")

    # Uebersicht auf der Konsole (fuer Cron-Log / manuellen Check)
    for title, state, detail in rows:
        print(f"  [ {'GRUEN' if state == 'ok' else 'GELB ' if state == 'warn' else 'ROT  '} ] "
              f"{title}: {detail}")

    if not push_sftp(LOCAL_OUT):
        print("[SFTP] Kein Upload erfolgt (Konfiguration fehlt oder deaktiviert)")

if __name__ == "__main__":
    main()
