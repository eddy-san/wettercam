#!/usr/bin/env python3
"""
youtube.py - Wettercam-Livestream mit Wetter-Overlay und Tag/Nacht-Umschaltung

ARCHITEKTUR (entkoppelte Pipeline)
  Kamera-Thread (main)              Sende-Thread (PipeWriter)
  --------------------              -------------------------
  capture -> rotate -> blur         schreibt mit EXAKT 30 Hz
  -> overlays -> push() --------->  in die FFmpeg-Pipe.
                                    Kommt kein neues Frame,
                                    wird das letzte wiederholt.

  WARUM: Die Kamera liefert nachts nur ~19 fps, FFmpeg erwartet aber
  einen 30-fps-Strom. Der PipeWriter sendet stattdessen konstant
  30 fps und wiederholt bei Bedarf das letzte Frame. Wiederholte
  Frames kosten praktisch keine Bitrate (H.264 codiert nur
  Differenzen -> quasi leerer P-Frame).

  ZUSATZNUTZEN: Beim Kamerawechsel (1-2 s ohne Frame) sendet der
  Writer das letzte Bild weiter -> YouTube und der Safari-HLS-Player
  sehen KEINE Unterbrechung, nur ein kurzes Standbild.

  KEINE RESETS: Kamerawechsel loest keinen FFmpeg-Neustart mehr aus.
  Nur ein toter FFmpeg-Prozess wird ersetzt.

REVISION (Netz-Resilienz) - URSACHE FUER DEN STILLSTAND BIS ZUM CRON
  A. URSACHE: Das YouTube-Ziel hatte bisher AUCH onfail=ignore im
     tee-Muxer. Bricht der Uplink nachts ab, verwirft FFmpeg das
     tote YouTube-Ziel kommentarlos und streamt weiter Richtung
     MediaMTX. Der Prozess lebt, proc.poll() bleibt None,
     writer.error bleibt None -> KEIN Health-Check schlaegt an,
     der Stream bleibt stundenlang tot, bis der Cron abschiesst.
  B. FIX: Das YouTube-Ziel ist jetzt FATAL (kein onfail=ignore).
     Stirbt die RTMP-Session zu YouTube, beendet sich FFmpeg ->
     ... ABER (Forensik 2026-12-04): ffmpeg lief trotz fehlendem
     onfail=ignore bei 'Slave muxer #0 failed' WEITER (tee meldete
     'continuing with 1/2 slaves'). Der FATAL-Gedanke greift also
     in dieser ffmpeg-Version nicht zuverlaessig -> deshalb jetzt
     der StderrReader (siehe REVISION 2026-12-04 unten).
  C. restart_stream() wartet jetzt auf den YouTube-Ingest
     (wait_for_ingest, blockierend mit Backoff + Log alle 30 s)
     und startet FFmpeg erst, wenn TCP zum Ingress wieder geht.
     Damit ist die Cron-Restart-Rettung um :07 ueberfluessig.
  D. Restart-Backoff: Lebte der alte FFmpeg nur kurz (< 30 s),
     waechst die Neustart-Pause (2 -> 60 s), damit ein laengerer
     Netzausfall kein Restart-Hammering erzeugt.
  E. Wetter-Retry: Frueher fuehrte EIN fehlgeschlagener Abruf
     (z. B. beim :07-Start, waehrend die Leitung noch weg war) zu
     exakt 10 Minuten ohne Temperatur (WEATHER_INTERVAL=600).
     Jetzt: Erfolg -> 600 s, Fehler -> 15/30/60/max 120 s Retry.
     Temperatur bleibt integriert im Script (NICHT entkoppelt).
  F. TRADE-OFF: Reisst der YouTube-Ingest ab, wird FFmpeg ersetzt
     und damit auch die mtx-RTMP-Session neu aufgebaut. Safari/
     HLS-Betrachter sehen einen kurzen Reconnect. Immer noch
     besser als ein stundenlang toter Stream.

REVISION 2026-12-04 (FORENSIK-SONDE & STDERR-READER)
  Anlass: D-State-Zombie um 09:07 (ueberlebte SIGKILL von systemd
  UND ExecStopPost) + zwei Broken-Pipes am YouTube-Slave
  (09:37, 20:46), bei denen ffmpeg mit dem mtx-Leg weiterlief und
  die Rettung erst nach 3 Strikes (~15 min) kam.

    - ffmpeg_forensics(): Listet alle YT-ffmpegs mit Rolle
      (CHILD/LEFTOVER), Prozess-State (D!), Alter und WCHAN.
      Aufgerufen bei jedem FFmpeg-Spawn, bei jedem Neustart und
      im Moment des Slave-Fails -> die Kausalfrage
      'Zombie <-> Broken Pipe' ist ab jetzt datengestuetzt
      beantwortbar statt nur Vermutung.
    - FfmpegStderrReader (Thread): FFmpeg laeuft jetzt mit
      stderr=PIPE, der Reader reicht JEDE Zeile ungefiltert an
      das Journal weiter (journalctl-Verhalten bleibt identisch)
      und erkennt 'Slave muxer #0 failed' (YouTube-Leg tot) sowie
      'All tee outputs failed'. Bei Slave-Fail: sofortige Forensik.
    - Neuer Health-Check in der Main-Loop: yt_slave_dead-Flag des
      Readers -> SOFORTIGER restart_stream() (mit wait_for_ingest
      + Backoff). Downtime faellt von ~15 min (3 Strikes) auf
      Sekunden. Der Watchdog von aussen bleibt als rueckwaertige
      Netzsicherung trotzdem scharf.

REVISION (DURCHSATZ FUER YOUTUBE)
  - Bitrate erhoeht: 4500k -> 6000k, Maxrate 7000k, Bufsize 12000k
    AKTUELL GESETZT: 3000k / 3500k / 6000k (bandbreiten-schonend,
    bewusste Entscheidung, siehe Konfig unten).
  - libx264-Fallback auf preset ultrafast (Durchsatz vor
    Kompression, nur relevant falls VAAPI nicht greift)
  - thread_queue_size 512 -> 1024 (beide Inputs), damit die
    Eingangsqueues den Encoder nicht zum Flaschenhals machen

REVISION DES LETZTEN STANDS (Hardening)
  1. Logging ueber das logging-Modul (Timestamps, Thread-Namen).
  2. Per-Frame-Logspam eliminiert.
  3. DaylightGate robust: unbekannter Exit-Code = Zustand behalten.
  4. PipeWriter schreibt INNERHALB des Locks.
  5. Kamera-Reconnect mit Exponential-Backoff (0.5 s -> max 10 s).
  6. Kameras bevorzugt ueber stabile /dev/v4l2/by-id-Pfade.
  7. Erster Daylight-Probe synchron vor dem Kamera-Oeffnen.
  8. Erster Wetter-/Radar-Abruf vor start_ffmpeg().
  9. CAP_PROP_BUFFERSIZE=1 nach dem Oeffnen.
 10. Audio auf 48 kHz, Keyframe-Intervall 2 s.

WEITERE FUNKTIONEN
  - Kamera 1280x720 -> VAAPI H.264 (oder libx264) -> YouTube (RTMP)
  - tee-Muxer: zusaetzlich an lokalen MediaMTX (HLS fuer Browser/Safari)
  - DaylightGate: schaltet Tag/Nachtkamera um (astral, zivile Daemmerung)
  - Rotation PRO Kamera einstellbar: 0, 90, 180, 270 Grad
  - Audio: stille Dummy-Spur (anullsrc), 96k AAC
  - Gradient-Blur im unteren Streifen (ROI-only, dezimiert, gecacht)
  - Overlay mittig: Nuernberg-Ost, Temperatur, Bedingung, Bewoelkung
  - Regenradar unten rechts via modules/rainintensity.py
  - Wetter + Radar: Abruf alle 10 Minuten im Hintergrund-Thread,
    bei Fehlern exponentieller Retry (15 s -> 120 s)

KAMERA-ZUORDNUNG
  H264 USB Camera  -> Tag   (by-id-Autodetect oder CAM_DAY_DEV / Index 0)
  HD USB Camera    -> Nacht (by-id-Autodetect oder CAM_NIGHT_DEV / Index 4)
  Jede UVC-Kamera belegt zwei Nodes; nur der erste liefert Frames.
  Stabile Pfade anzeigen: ls -l /dev/v4l2/by-id/
"""

import cv2
import logging
import os
import socket
import sys
import time
import subprocess
import threading
from pathlib import Path
from datetime import datetime
from typing import Optional

import numpy as np

import requests
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR / "modules"))
import rainintensity  # noqa: E402

# ============================ LOGGING ============================

LOG = logging.getLogger("wettercam")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] %(message)s",
    datefmt="%H:%M:%S",
)

# ============================ KONFIG ============================

def _load_dotenv(path: str = ".env") -> None:
    """Liest KEY=VALUE-Paare aus .env in die Umgebung (ohne bestehende zu ueberschreiben)."""
    p = BASE_DIR / path
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


_load_dotenv()

YT_RTMP_HOST = "a.rtmps.youtube.com"
YT_RTMP_PORT = 443
YT_RTMP_URL = f"rtmps://{YT_RTMP_HOST}:{YT_RTMP_PORT}/live2"
YT_STREAM_KEY = os.getenv("YT_STREAM_KEY", "")

# Debug: Nur die ersten 4 Zeichen des Keys auf der Konsole (Maske)
MASKED_KEY = YT_STREAM_KEY[:4] + "****" if len(YT_STREAM_KEY) > 4 else "***"

# --- Kameras: Tag / Nacht ---
CAM_DAY_DEV = os.getenv("CAM_DAY_DEV", "")
CAM_NIGHT_DEV = os.getenv("CAM_NIGHT_DEV", "")
CAM_DAY_FRAGMENT = "h264_usb_camera"    # Namensbestandteil der Tageskamera
CAM_NIGHT_FRAGMENT = "hd_usb_camera"    # Namensbestandteil der Nachtkamera
CAM_DAY_INDEX = 0                       # Fallback: H264 USB Camera (/dev/video0)
CAM_NIGHT_INDEX = 4                     # Fallback: HD USB Camera  (/dev/video4)
DAY_NIGHT_SWITCH = True
DAYLIGHT_CHECK_INTERVAL = 60  # Sekunden zwischen Tag/Nacht-Checks
DAYLIGHT_SCRIPT = BASE_DIR / "modules" / "daylightgate.sh"
CAM_SETTLE_TIME = 1.0         # Sekunden Wartezeit nach Kamerawechsel (USB)
RECONNECT_BACKOFF_START = 0.5  # Sekunden bis zum ersten Reconnect-Versuch
RECONNECT_BACKOFF_MAX = 10.0    # Obergrenze des Exponential-Backoff

# --- Lokaler MediaMTX (mtx) als zweiter Ziel-Stream ---
MTX_HOST = "127.0.0.1"
MTX_PORT = 1935
MTX_HLS_PORT = 8888
MTX_PATH = "wettercam"
MTX_RTMP_URL = f"rtmp://{MTX_HOST}:{MTX_PORT}/{MTX_PATH}"
MTX_HLS_URL = f"http://{MTX_HOST}:{MTX_HLS_PORT}/{MTX_PATH}/index.m3u8"
STREAM_TO_MTX = True

# --- Health-Check (MtxWatchdog) ---
MTX_CHECK_INTERVAL = 15
MTX_MAX_FAILURES = 3
# WICHTIG: False = Watchdog protokolliert nur, startet FFmpeg NICHT neu.
MTX_AUTO_RESTART = False

W, H = 1280, 720
FPS = 30                     # Sollrate der Pipe UND des Streams
KEYFRAME_INT = FPS * 2       # Keyframe alle 2 s (kurze HLS-Segmente, Safari)
HW_ENCODE = True

# --- Bitrate: EIN Wert, konstant. Kein Tag/Nacht-Wechsel mehr,
#     weil jede Bitratenaenderung einen FFmpeg-Neustart erzwingt. ---
BITRATE = "3000k"
MAXRATE = "3500k"
BUFSIZE = "6000k"           # grosser Puffer: gleicht Upload-Schwankungen aus
AUDIO_BITRATE = "96k"
AUDIO_RATE = 48000           # YouTube-Empfehlung: 48 kHz

# --- Rotation je Kamera (in Grad) ---
ROTATION_NIGHT = 0           # Nachtkamera: keine Rotation
ROTATION_DAY = 180           # Tageskamera: 180 Grad (probiere auch 90 oder 270)

# --- Hardware-Flip: AUS (deterministische Software-Rotation) ---
ROTATE_HW_PREFERRED = False

# --- FFmpeg-Logging: "warning" im Betrieb, "info" zur Fehlersuche ---
FFMPEG_LOGLEVEL = "warning"

# --- tee-Muxer: mtx-Ziel einzeln ignorierbar ---
# !!! WICHTIG: Das YOUTUBE-Ziel bekommt KEIN onfail=ignore (mehr) !!!
# ABER (Forensik 2026-12-04): In dieser ffmpeg-Version beendet sich
# der Prozess bei 'Slave muxer #0 failed' NICHT zuverlaessig selbst.
# Deshalb UEberwacht der FfmpegStderrReader stderr und setzt bei
# 'Slave muxer #0 failed' das yt_slave_dead-Flag -> sofortiger
# restart_stream() durch die Main-Loop.
TEE_MTX_ONFAIL_IGNORE = True

# --- restart_stream(): Warten auf Ingest + Neustart-Backoff ---
FFMPEG_RESTART_MIN_UPTIME = 30      # s: kuerzer gelebter FFmpeg -> Backoff waechst
FFMPEG_RESTART_BACKOFF_START = 2.0  # s: erste Restart-Pause
FFMPEG_RESTART_BACKOFF_MAX = 60.0    # s: Obergrenze der Restart-Pause
INGEST_WAIT_REPORT_EVERY = 30.0     # s: Log-Rhythmus beim Warten aufs Netz

# --- PipeWriter: Toleranz fuer Rueckstand (Frames) ---
WRITER_MAX_LAG_FRAMES = 3    # mehr Rueckstand -> Uhr neu synchronisieren

# ============================ EFFEKTE ============================

BLUR_ENABLED = True
BLUR_START_FRAC = 0.65
BLUR_KERNEL = 25
BLUR_SCALE_FACTOR = 8         # eigentlicher Staerkeregler (4=leicht, 8=stark)
BLUR_GAMMA = 1.0

BAR_ENABLED = False
BAR_START_FRAC = 0.80
BAR_COLOR = (0, 0, 0)
BAR_ALPHA = 0.85

WEATHER_INTERVAL = 600        # Erfolg: Wetter alle 10 Minuten
WEATHER_RETRY_START = 15     # Fehler: erster Retry nach 15 s
WEATHER_RETRY_MAX = 120     # Fehler-Retry maximal alle 2 Minuten

# Open-Meteo: Nuernberg-Ost
LAT, LON = 49.4529, 11.0775
OPEN_METEO_URL = (
    f"https://api.open-meteo.com/v1/forecast"
    f"?latitude={LAT}&longitude={LON}"
    f"&current=temperature_2m,cloud_cover,weather_code"
)

CFG_HTTP = {
    "user_agent": "wettercam-noname/1.0",
    "contact_email": "support@roth-it-solutions.de",
}

RADAR_PANEL_PATH = BASE_DIR / "static" / "radar_panel.jpg"
RADAR_SCRATCH_BG = BASE_DIR / "static" / "radar_scratch_bg.jpg"
CACHE_DIR = BASE_DIR / "cache"
RADAR_W, RADAR_H = 380, 380
RADAR_MARGIN = 20

LOCATION_TEXT = "NÃ¼rnberg-Ost"

# ============================ SCHRIFTEN ============================

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf",
    "/usr/share/fonts/truetype/roboto/Roboto-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def load_font(size: int):
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


FONT_LOCATION = load_font(76)
FONT_TEMP = load_font(140)
FONT_COND = load_font(48)
FONT_CLOUD = load_font(40)

# ============================ WMO-CODES (DE) ============================

WMO_DE = {
    0: "Klar", 1: "Ãœberwiegend klar", 2: "Teilweise bewÃ¶lkt", 3: "Bedeckt",
    45: "Nebel", 48: "Reifnebel",
    51: "Leichter Nieselregen", 53: "Nieselregen", 55: "Starker Nieselregen",
    56: "Gefrierender Nieselregen", 57: "Starker gefr. Nieselregen",
    61: "Leichter Regen", 63: "Regen", 65: "Starker Regen",
    66: "Gefrierender Regen", 67: "Starker gefr. Regen",
    71: "Leichter Schneefall", 73: "Schneefall", 75: "Starker Schneefall",
    77: "Schneegriesel",
    80: "Leichte Regenschauer", 81: "Regenschauer", 82: "Heftige Regenschauer",
    85: "Leichte Schneeschauer", 86: "Starke Schneeschauer",
    95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Schweres Gewitter mit Hagel",
}

# ============================ PIPE-WRITER ============================

class PipeWriter(threading.Thread):
    """
    Schreibt mit konstanter Rate (FPS) in die FFmpeg-Pipe.

    Die Kamera liefert nachts oft nur ~19 fps. Wuerde man direkt
    schreiben, hungerte FFmpeg und YouTube meldete fehlende Videodaten.
    Dieser Thread entkoppelt Produktion und Versand:

      - Er tickt mit exakt 1/FPS Sekunden.
      - Bei jedem Tick schreibt er das NEUESTE fertige Frame.
      - Ist seit dem letzten Tick kein neues Frame gekommen, wird das
        letzte wiederholt (kostet fast keine Bitrate).

    push() ist nicht blockierend: die Main-Loop legt nur die neueste
    Referenz ab. Alte Frames werden dadurch automatisch verworfen.

    Der eigentliche write() laeuft INNERHALB des Locks: Dadurch kann
    detach()/stop_ffmpeg() erst zuschlagen, wenn der laufende write()
    abgeschlossen ist.
    """

    def __init__(self, proc: subprocess.Popen, fps: int = FPS):
        super().__init__(daemon=True, name="PipeWriter")
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.proc = proc
        self._latest = None
        self._has_new = False
        self.error = None
        self.interval = 1.0 / float(fps)
        self.frames_sent = 0
        self.frames_repeated = 0

    # ---------- Schnittstelle fuer die Main-Loop ----------

    def attach(self, proc: subprocess.Popen) -> None:
        """Neuen FFmpeg-Prozess ankoppeln (nach einem Neustart)."""
        with self.lock:
            self.proc = proc
            self.error = None
            self._has_new = False

    def detach(self) -> None:
        """Vom aktuellen Prozess loesen, bevor er beendet wird."""
        with self.lock:
            self.proc = None
            self._has_new = False

    def push(self, frame: np.ndarray) -> None:
        """Neuestes fertiges Frame anbieten (nicht blockierend)."""
        with self.lock:
            self._latest = frame
            self._has_new = True

    def snapshot_counters(self):
        """(sent, repeated) - fuer die Perf-Zeile."""
        with self.lock:
            return self.frames_sent, self.frames_repeated

    # ---------- Thread ----------

    def run(self):
        next_t = time.monotonic()
        while not self.stop_event.is_set():
            with self.lock:
                proc = self.proc
                frame = self._latest
                is_new = self._has_new
                self._has_new = False

            if proc is None or frame is None or proc.stdin is None or proc.stdin.closed:
                # Kein Ziel oder noch kein Frame -> Takt neu synchronisieren
                self.stop_event.wait(self.interval)
                next_t = time.monotonic()
                continue

            try:
                # write() unter dem Lock: detach()/attach() und stop_ffmpeg()
                # warten hier brav, bis der Schreibvorgang fertig ist.
                with self.lock:
                    if self.proc is not proc or proc.stdin is None or proc.stdin.closed:
                        # Prozess wurde unterdessen getauscht/beendet
                        raise ValueError("FFmpeg-Prozess wurde unterdessen ersetzt")
                    proc.stdin.write(frame.data)
                    if is_new:
                        self.frames_sent += 1
                    else:
                        self.frames_repeated += 1
            except (BrokenPipeError, OSError, ValueError) as e:
                with self.lock:
                    if self.error is None:
                        self.error = e
                # Warten, bis die Main-Loop einen neuen Prozess ankoppelt
                self.stop_event.wait(0.5)
                next_t = time.monotonic()
                continue

            # Takt halten (Drift wird ueber next_t ausgeglichen)
            next_t += self.interval
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -WRITER_MAX_LAG_FRAMES * self.interval:
                # Deutlich im Rueckstand (z.B. Systemlast) -> Uhr neu setzen,
                # statt Frames in Serie nachzuschieben
                next_t = time.monotonic()

# ============================ KAMERA-GERAETE ============================

def _autodetect_by_id(fragment: str) -> Optional[str]:
    """
    Sucht in /dev/v4l2/by-id nach dem ersten Capture-Node (index0),
    dessen Name den Fragment-String enthaelt. Kein Treffer -> None.
    """
    by_id = Path("/dev/v4l2/by-id")
    if not by_id.is_dir():
        return None
    for p in sorted(by_id.iterdir()):
        if fragment in p.name.lower() and "index0" in p.name:
            return str(p)
    return None


# Geraete-Aufloesung cachen (Warnung soll nur einmal pro Lauf kommen)
_CAM_DEV_CACHE: dict = {}


def cam_device(day: bool):
    """
    Liefert das Video-Geraet fuer Tag/Nacht als String (by-id-Pfad)
    oder int (Fallback-Index).

    Prioritaet:
      1. CAM_DAY_DEV / CAM_NIGHT_DEV aus .env (hart gesetzt)
      2. Auto-Erkennung ueber /dev/v4l2/by-id (stabil ueber Reboots)
      3. Numerischer Index (kann nach Reboot wandern!)
    """
    key = "day" if day else "night"
    if key in _CAM_DEV_CACHE:
        return _CAM_DEV_CACHE[key]

    env_path = CAM_DAY_DEV if day else CAM_NIGHT_DEV
    index = CAM_DAY_INDEX if day else CAM_NIGHT_INDEX
    label = "Tag" if day else "Nacht"

    if env_path:
        dev = env_path
        src = ".env"
    else:
        frag = CAM_DAY_FRAGMENT if day else CAM_NIGHT_FRAGMENT
        dev = _autodetect_by_id(frag)
        src = "by-id Autodetect"

    if dev:
        if Path(dev).exists():
            LOG.info("[Kamera] %s-Kamera: %s (%s)", label, dev, src)
        else:
            LOG.warning("[Kamera] %s: Geraet %s existiert nicht "
                        "(USB getrennt?) - Fallback auf Index %d",
                        label, dev, index)
            dev = index
    else:
        LOG.warning("[Kamera] %s: kein by-id-Pfad gefunden - nutze Index %d. "
                    "Indices koennen nach Reboot wandern "
                    "(Fix: ls -l /dev/v4l2/by-id/, dann CAM_%s_DEV setzen)",
                    label, index, key.upper())
        dev = index

    _CAM_DEV_CACHE[key] = dev
    return dev


def open_camera(dev) -> cv2.VideoCapture:
    """
    Oeffnet eine V4L2-Kamera mit einheitlichem Format (MJPG, W x H, FPS).
    Akzeptiert einen Geraetepfad (by-id) ODER einen numerischen Index.
    Puffer auf 1 Frame reduziert -> weniger Latenz, keine alten Frames.
    """
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, W)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, H)
    cap.set(cv2.CAP_PROP_FPS, FPS)

    if cap.isOpened():
        try:
            # Manche UVC-Treiber ignorieren das - egal, dann halt ohne.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        aw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        ah = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        LOG.info("[Kamera] %s geoeffnet, native Aufloesung: %dx%d", dev, aw, ah)
    else:
        LOG.error("[Kamera] %s konnte NICHT geoeffnet werden", dev)
    return cap

# ============================ KAMERA-ROTATION ============================

def rotate_deg(frame, deg):
    """
    Dreht das Bild um die angegebene Gradzahl im Uhrzeigersinn.

    Parameter:
        frame: BGR-Bild als numpy-Array
        deg:   0, 90, 180 oder 270 (Grad, im Uhrzeigersinn)

    Rueckgabe: gedrehtes Bild (bei 90/270 mit Dimensionstausch)
    """
    if deg == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    elif deg == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    elif deg == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    elif deg == 0:
        return frame
    else:
        # Unbekannter Wert -> keine Rotation, aber Warnung
        LOG.warning("[Rotation] Ungueltiger Rotationswert: %s (erlaubt: 0,90,180,270)", deg)
        return frame


def normalize_to_16_9(frame, target_w=1280, target_h=720):
    """
    Macht aus einem beliebigen Frame ein sauberes 16:9-Bild.

    Strategie:
    1. Wenn Bild bereits 1280x720 -> unveraendert zurueck.
    2. Portrait oder falsches Seitenverhaeltnis: Center-Crop zu 16:9,
       dann skalieren. Ergebnis garantiert (target_w, target_h),
       ohne Verzerrung.
    """
    h, w = frame.shape[:2]

    if w == target_w and h == target_h:
        return frame

    target_ratio = target_w / target_h  # 16:9 = 1.777...
    current_ratio = w / h

    if current_ratio > target_ratio:
        # Bild zu breit -> Hoehe limitierend, Breite beschneiden
        new_w = int(h * target_ratio)
        x0 = (w - new_w) // 2
        cropped = frame[:, x0:x0 + new_w]
    elif current_ratio < target_ratio:
        # Bild zu hoch (Portrait) -> Breite limitierend, Hoehe beschneiden
        new_h = int(w / target_ratio)
        y0 = (h - new_h) // 2
        cropped = frame[y0:y0 + new_h, :]
    else:
        # Ratio passt, nur Groesse anpassen
        return cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_LINEAR)

    return cv2.resize(cropped, (target_w, target_h), interpolation=cv2.INTER_LINEAR)

# ============================ TAG/NACHT-GATE ============================

class DaylightGate(threading.Thread):
    """
    Pollt modules/daylightgate.sh (Bruecke: Wrapper-Shell -> venv-python ->
    astral 3.x, zivile Daemmerung depression=6.0).
    Exit 0 = Tag, Exit 3 = Nacht, ALLES ANDERE = Fehler.

    FEHLERBEHANDLUNG (wichtig): Ein Crash oder Timeout des Scripts
    (Exit 1, 2, ...) fuehrt NICHT mehr zur Nachtkamera. Stattdessen
    bleibt der zuletzt bekannte Tag/Nacht-Zustand einfach stehen.
    Nur echte 0/3-Ergebnisse schalten um.

    Bei einem Wechsel wird next_is_day gesetzt. main() konsumiert den
    Wert und oeffnet die andere Kamera - OHNE FFmpeg neu zu starten.
    """

    def __init__(self, script: Path):
        super().__init__(daemon=True, name="DaylightGate")
        self.script = script
        self.stop_event = threading.Event()
        self.is_day = None
        self.next_is_day = None      # Anforderung an die Main-Loop
        self._applied_day = None     # was die Main-Loop aktuell fahren sollte

    def _probe(self) -> Optional[bool]:
        """
        True = Tag, False = Nacht, None = unklarer Zustand (Fehler).
        """
        r = subprocess.run(["bash", str(self.script)],
                           capture_output=True, text=True, timeout=15)
        if r.stdout.strip():
            LOG.info("[Daylight] %s", r.stdout.strip())
        if r.returncode not in (0, 3):
            err = (r.stderr or "").strip().splitlines()
            msg = err[-1] if err else f"rc={r.returncode}"
            LOG.error("[Daylight] Gate-Fehler (rc=%s): %s - ZUSTAND BEIBEHALTEN",
                      r.returncode, msg)
            return None
        return r.returncode == 0

    def probe_now(self) -> bool:
        """
        Synchroner Einmal-Probe fuer den Programmstart: Oeffnet ein
        Nachtstart direkt die Nachtkamera statt erst 60 s spaeter
        umzuschalten. Bei Fehler: Annahme Tag (konservatives Default).
        """
        try:
            day = self._probe()
        except Exception as e:
            LOG.error("[Daylight] Start-Probe fehlgeschlagen: %s - nehme TAG an", e)
            day = None
        if day is None:
            day = True
        self.is_day = day
        self._applied_day = day
        LOG.info("[Daylight] Start-Probe: %s", "TAG" if day else "NACHT")
        return day

    def run(self):
        LOG.info("[Daylight] Beobachte %s (alle %ds)",
                 self.script.name, DAYLIGHT_CHECK_INTERVAL)
        while not self.stop_event.is_set():
            try:
                day = self._probe()
            except Exception as e:
                LOG.error("[Daylight] Gate-Fehler: %s - behalte aktuelle Kamera", e)
                self.stop_event.wait(DAYLIGHT_CHECK_INTERVAL)
                continue

            # None = Fehler -> KEINE Umschaltung, Zustand einfrieren
            if day is None:
                self.stop_event.wait(DAYLIGHT_CHECK_INTERVAL)
                continue

            self.is_day = day
            if self._applied_day is None or day != self._applied_day:
                self._applied_day = day
                self.next_is_day = day
                LOG.info("[Daylight] %s -> Kamera-Wechsel angefordert",
                         "TAG" if day else "NACHT")

            self.stop_event.wait(DAYLIGHT_CHECK_INTERVAL)
			
	# ============================ GRADIENT-BLUR ============================

_BLUR_WEIGHTS = {}

def _get_blur_weights(n_rows, width, gamma):
    """Alpha-Gewichte einmal bauen und cachen (sie sind statisch)."""
    key = (n_rows, width, gamma)
    wts = _BLUR_WEIGHTS.get(key)
    if wts is None:
        ramp = np.linspace(0.0, 1.0, n_rows, dtype=np.float32)
        if gamma != 1.0:
            ramp = np.power(ramp, gamma)
        w2 = np.ascontiguousarray(np.repeat(ramp[:, None], width, axis=1))
        w1 = np.ascontiguousarray(1.0 - w2)
        wts = (w1, w2)
        _BLUR_WEIGHTS[key] = wts
    return wts

def _odd_leq(value, limit):
    """Groesste ungerade Zahl <= min(value, limit). 0 = kein Blur moeglich."""
    v = min(int(value), int(limit))
    if v < 3:
        return 0
    return v if v % 2 == 1 else v - 1

def apply_gradient_blur(frame, start_frac=BLUR_START_FRAC, max_kernel=BLUR_KERNEL,
                        scale_factor=BLUR_SCALE_FACTOR, gamma=BLUR_GAMMA):
    """Weicher Blur NUR im unteren Bildstreifen (ab start_frac der Hoehe)."""
    h, w = frame.shape[:2]
    start = int(h * start_frac)
    if start >= h - 1:
        return frame

    max_kernel = int(max_kernel)
    if max_kernel % 2 == 0:
        max_kernel += 1

    pad = max_kernel // 2
    y_top = max(0, start - pad)
    roi = frame[y_top:h, :]

    sh = max(1, roi.shape[0] // scale_factor)
    sw = max(1, w // scale_factor)
    small = cv2.resize(roi, (sw, sh), interpolation=cv2.INTER_AREA)

    k = _odd_leq(max_kernel, min(sh, sw))
    if k:
        small = cv2.GaussianBlur(small, (k, k), 0)

    blurred = cv2.resize(small, (w, roi.shape[0]),
                         interpolation=cv2.INTER_LINEAR)

    offset = start - y_top
    w1, w2 = _get_blur_weights(h - start, w, gamma)
    frame[start:h, :] = cv2.blendLinear(frame[start:h, :],
                                        blurred[offset:, :], w1, w2)
    return frame

def draw_bottom_bar(frame, start_frac=BAR_START_FRAC, color=BAR_COLOR,
                    alpha=BAR_ALPHA):
    """Halb durchsichtiger Balken ueber den unteren Bildbereich."""
    h, w = frame.shape[:2]
    y0 = int(h * start_frac)
    if y0 >= h - 1:
        return frame

    if alpha >= 1.0:
        cv2.rectangle(frame, (0, y0), (w - 1, h - 1), color, -1)
    else:
        roi = frame[y0:h, :]
        overlay = np.empty_like(roi)
        overlay[:] = color
        frame[y0:h, :] = cv2.addWeighted(roi, 1.0 - alpha, overlay, alpha, 0)
    return frame

def apply_effects(frame):
    """Effektkette: erst Blur, dann Balken."""
    if BLUR_ENABLED:
        frame = apply_gradient_blur(frame)
    if BAR_ENABLED:
        frame = draw_bottom_bar(frame)
    return frame

# ============================ BLENDING-HILFEN ============================

def make_blend_data(rgba: np.ndarray):
    """Vorberechnete Blend-Daten fuer eine RGBA-Overlay (Bounding-Box)."""
    a = rgba[:, :, 3]
    ys, xs = np.nonzero(a)
    if len(ys) == 0:
        return None
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    sub = rgba[y0:y1, x0:x1]
    a16 = sub[:, :, 3:4].astype(np.uint16)
    premul = (sub[:, :, :3].astype(np.uint16) * a16 // 255).astype(np.uint8)
    inv = (255 - sub[:, :, 3:4]).astype(np.uint8)
    return (y0, y1, x0, x1, premul, inv)

def composite(frame: np.ndarray, bd) -> None:
    """Mischt vorbereitetes Overlay (bd) in-place in den BGR-Frame."""
    if bd is None:
        return
    y0, y1, x0, x1, premul, inv = bd
    roi = frame[y0:y1, x0:x1]
    frame[y0:y1, x0:x1] = (roi.astype(np.uint16) * inv // 255 + premul).astype(np.uint8)

# ============================ TEXT-OVERLAY ============================

def build_text_overlay(temp, description, cloud_cover) -> np.ndarray:
    """Mittiges Overlay: Ort, Temperatur, Bedingung, Bewoelkung."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def center(text, font, y):
        bb = d.textbbox((0, 0), text, font=font)
        return ((W - (bb[2] - bb[0])) // 2 - bb[0], y)

    txt = LOCATION_TEXT
    d.text(center(txt, FONT_LOCATION, 90), txt, font=FONT_LOCATION,
           fill=(255, 255, 255, 255))

    txt = "-- Â°C" if temp is None else f"{temp:.0f}Â°C"
    d.text(center(txt, FONT_TEMP, 175), txt, font=FONT_TEMP,
           fill=(0, 230, 118, 255))

    txt = description or "Wetterdaten werden geladen â€¦"
    d.text(center(txt, FONT_COND, 345), txt, font=FONT_COND,
           fill=(240, 240, 240, 255))

    txt = ("BewÃ¶lkung: -- %" if cloud_cover is None
           else f"BewÃ¶lkung: {cloud_cover} %")
    d.text(center(txt, FONT_CLOUD, 405), txt, font=FONT_CLOUD,
           fill=(220, 220, 220, 255))

    return np.asarray(img)

# ============================ WETTER-THREAD ============================

STATE_LOCK = threading.Lock()
STATE = {
    "text_blend": None,
    "radar": None,
    "last_ok": None,
}

class WeatherWorker(threading.Thread):
    """
    Holt Wetter (Open-Meteo) + Regenradar und pflegt die STATE-Dict.

    RETRY-LOGIK (Fix fuer "10 Minuten keine Temperatur nach Restart"):
    Frueher wurde bei einem Fehlschlag einfach WEATHER_INTERVAL
    (600 s) gewartet - startete der Dienst waehrend die Leitung weg
    war, blieb die Anzeige also exakt 10 Minuten leer. Jetzt:
      Erfolg -> naechster Versuch nach WEATHER_INTERVAL (600 s)
      Fehler -> exponentieller Retry: 15 -> 30 -> 60 -> max 120 s
    Sobald die Leitung steht, ist die Temperatur nach wenigen
    Sekunden da. Die Temperatur bleibt integriert im Script
    (bewusst NICHT in einen separaten Timer entkoppelt).
    """

    def __init__(self):
        super().__init__(daemon=True, name="WeatherWorker")
        self.stop_event = threading.Event()

    def fetch_weather(self):
        r = requests.get(OPEN_METEO_URL, timeout=(2, 4))
        r.raise_for_status()
        cur = r.json()["current"]
        return (float(cur["temperature_2m"]),
                int(cur["cloud_cover"]),
                int(cur.get("weather_code", 0)))

    def refresh_radar(self):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        RADAR_PANEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not RADAR_SCRATCH_BG.exists():
            Image.new("RGB", (16, 16), (0, 0, 0)).save(RADAR_SCRATCH_BG)

        rainintensity.generate(
            CFG_HTTP,
            output_image_path=str(RADAR_PANEL_PATH),
            bg_image_path=str(RADAR_SCRATCH_BG),
            radar_image_cache_path=str(CACHE_DIR / "radar_cache.png"),
            basemap_image_cache_path=str(CACHE_DIR / "basemap_cache.png"),
            overlay_size=(RADAR_W, RADAR_H),
            margin_right=0,
            margin_bottom=0,
            header_title="Rain Radar",
            attribution_text="Â© OpenStreetMap contributors | Radar: RainViewer",
        )

        img = cv2.imread(str(RADAR_PANEL_PATH))
        if img is None:
            raise RuntimeError("radar_panel.jpg konnte nicht gelesen werden")
        h = int(round(img.shape[0] * RADAR_W / img.shape[1]))
        return cv2.resize(img, (RADAR_W, h), interpolation=cv2.INTER_AREA)

    def update_once(self):
        """
        Ein kompletter Update-Durchlauf (Wetter + Radar).

        Rueckgabe: (temp_ok, radar_ok) - jeweils True, wenn der Abruf
        erfolgreich war. Der initiale Aufruf in main() ignoriert den
        Rueckgabewert, die run()-Loop nutzt ihn fuer den Retry.
        """
        temp_ok = False
        try:
            temp, cloud, code = self.fetch_weather()
            desc = WMO_DE.get(code, f"Wettercode {code}")
            temp_ok = True
        except Exception as e:
            LOG.warning("[Wetter] Open-Meteo fehlgeschlagen: %s", e)
            temp, cloud, desc = None, None, None

        text_blend = make_blend_data(build_text_overlay(temp, desc, cloud))

        radar_ok = False
        radar = None
        try:
            radar = self.refresh_radar()
            radar_ok = radar is not None
        except Exception as e:
            LOG.warning("[Wetter] Radar-Update fehlgeschlagen: %s", e)

        with STATE_LOCK:
            STATE["text_blend"] = text_blend
            STATE["radar"] = radar
            STATE["last_ok"] = datetime.now()

        temp_txt = "--" if temp is None else f"{temp:.0f}"
        cloud_txt = "--" if cloud is None else str(cloud)
        LOG.info("[Wetter] Update fertig (%sÂ°C, BewÃ¶lkung %s%%%s)",
                 temp_txt, cloud_txt,
                 ", Radar ok" if radar is not None else ", Radar alt")
        return temp_ok, radar_ok

    def run(self):
        LOG.info("[Wetter] Poll alle %d s | Fehler-Retry ab %d s (max %d s)",
                 WEATHER_INTERVAL, WEATHER_RETRY_START, WEATHER_RETRY_MAX)
        retry = WEATHER_RETRY_START
        while not self.stop_event.is_set():
            temp_ok, radar_ok = self.update_once()
            if temp_ok and radar_ok:
                # Alles gut -> normaler Zyklus, Retry-Zuruecksetzen
                retry = WEATHER_RETRY_START
                wait = WEATHER_INTERVAL
            else:
                # Mindestens ein Abruf fehlgeschlagen (Netz weg?) ->
                # frueh wieder versuchen, bis es klappt.
                wait = retry
                retry = min(retry * 2, WEATHER_RETRY_MAX)
            self.stop_event.wait(wait)

# ============================ MTX-WATCHDOG ============================

class MtxWatchdog(threading.Thread):
    """
    Prueft regelmaessig, ob der lokale MediaMTX-Stream ankommt
    (HTTP 200 auf die HLS-Playlist).

    Standardmaessig LOG-ONLY (MTX_AUTO_RESTART=False): Ein FFmpeg-
    Neustartreisst die RTMP-Session zu MediaMTX ab, und Safari/iOS
    steigt danach oft nicht wieder ein.
    """

    def __init__(self, url: str, interval: int = MTX_CHECK_INTERVAL,
                 max_failures: int = MTX_MAX_FAILURES,
                 auto_restart: bool = MTX_AUTO_RESTART):
        super().__init__(daemon=True, name="MtxWatchdog")
        self.url = url
        self.interval = interval
        self.max_failures = max_failures
        self.auto_restart = auto_restart
        self.stop_event = threading.Event()
        self.needs_restart = False
        self.consecutive_failures = 0
        self.last_status = None

    def reset(self):
        self.consecutive_failures = 0
        self.needs_restart = False

    def _probe(self) -> bool:
        try:
            r = requests.get(self.url, timeout=(2, 5))
            return r.status_code == 200
        except requests.RequestException:
            return False

    def run(self):
        modus = "mit Auto-Neustart" if self.auto_restart else "nur Protokoll"
        LOG.info("[Watchdog] Beobachte mtx-Stream: %s (alle %ds, %s)",
                 self.url, self.interval, modus)
        while not self.stop_event.is_set():
            ok = self._probe()

            if ok != self.last_status:
                LOG.info("[Watchdog] mtx-Stream %s",
                         "ONLINE" if ok else "OFFLINE")
                self.last_status = ok

            if ok:
                self.consecutive_failures = 0
            else:
                self.consecutive_failures += 1
                if self.consecutive_failures >= self.max_failures:
                    if self.auto_restart:
                        LOG.error("[Watchdog] %d Fehlschlaege -> Neustart angefordert",
                                  self.consecutive_failures)
                        self.needs_restart = True
                    else:
                        LOG.warning("[Watchdog] %d Fehlschlaege (Auto-Neustart aus - kein Eingriff)",
                                    self.consecutive_failures)
                    self.consecutive_failures = 0
                    self.stop_event.wait(self.max_failures * self.interval)
                    continue

            self.stop_event.wait(self.interval)

# ============================ STATUSZEILE ============================

_status_cache = {"t": 0.0, "txt": "", "w": 280}

def read_cpu_temp() -> str:
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            t = int(zone.joinpath("temp").read_text().strip()) / 1000.0
            if t > 0:
                return f"{t:.0f}"
        except Exception:
            pass
    return "--"

STATUS_FONT = cv2.FONT_HERSHEY_SIMPLEX

def draw_status_line(frame: np.ndarray, cam_label: str = "") -> None:
    now = time.time()
    if now - _status_cache["t"] >= 1.0:
        _status_cache["t"] = now
        suffix = f" [{cam_label}]" if cam_label else ""
        _status_cache["txt"] = (
            f"{datetime.now():%Y-%m-%d %H:%M} - CPU: {read_cpu_temp()}Â°C{suffix}"
        )
        (tw, _th), _ = cv2.getTextSize(_status_cache["txt"], STATUS_FONT, 0.55, 1)
        _status_cache["w"] = tw + 24

    txt = _status_cache["txt"]
    cv2.rectangle(frame, (0, H - 34), (_status_cache["w"], H), (0, 0, 0), -1)
    cv2.putText(frame, txt, (12, H - 12), STATUS_FONT, 0.55,
                (220, 220, 220), 1, cv2.LINE_AA)

# ============================ FORENSIK (REV 2026-12-04) ============================

# PIDs aller von DIESEM Prozess gestarteten FFmpeg-Instanzen.
# Alles, was "rtmps.youtube" im Cmdline traegt, aber NICHT in dieser
# Menge liegt, ist ein LEFTOVER (z.B. D-state-Zombie, der SIGKILL
# ueberlebt hat) - genau diese Unterscheidung will die Forensik.
_FFMPEG_CHILD_PIDS: set = set()

def ffmpeg_forensics(trigger: str = "ad hoc") -> None:
    """
    FORENSIK-SONDE (Revision 2026-12-04).

    Listet ALLE FFmpeg-Prozesse mit YouTube-RTMP im Cmdline und sagt
    pro Prozess:
      - Rolle:    CHILD (von uns gespawnt) oder LEFTOVER (Zombie/Rest)
      - State:   R/S/D/Z/... aus /proc/<pid>/stat (D = unkillable IO-Wait!)
      - WCHAN:   Kernel-Wartefunktion (z.B. pipe_read, vfs_fsync)
      - Alter:   Prozessalter in Sekunden (aus starttime + btime)

    Aufgerufen bei jedem FFmpeg-Spawn, bei jedem Neustart und IM
    MOMENT eines Slave-Fails -> die Kausalfrage
    'Zombie <-> Broken Pipe' ist ab jetzt datengestuetzt
    beantwortbar statt nur Vermutung.

    Bewusst ohne psutil (keine neue Abhaengigkeit): reine /proc-Lektuere.
    """
    try:
        # System-Bootzeit fuer Altersberechnung
        btime = 0
        try:
            for line in Path("/proc/stat").read_text().splitlines():
                if line.startswith("btime"):
                    btime = int(line.split()[1])
                    break
        except Exception:
            pass
        try:
            clk_tck = os.sysconf("SC_CLK_TCK")
        except (ValueError, AttributeError, OSError):
            clk_tck = 100

        hits = []
        # Tote PIDs aus der Child-Menge saeuubern
        for pid in list(_FFMPEG_CHILD_PIDS):
            if not Path(f"/proc/{pid}").exists():
                _FFMPEG_CHILD_PIDS.discard(pid)

        for pdir in sorted(Path("/proc").glob("[0-9]*"), key=lambda x: int(x.name)):
            try:
                pid = int(pdir.name)
                cmdline = (pdir / "cmdline").read_bytes() \
                            .replace(b"\0", b" ").decode("utf-8", errors="replace")
                # Nur YT-ffmpegs interessieren
                if "ffmpeg" not in cmdline or "rtmps.youtube" not in cmdline:
                    continue

                stat_raw = (pdir / "stat").read_text()
                # comm-Feld kann Leerzeichen enthalten -> hinter der
                # LETZTEN schliessenden Klammer splitten
                rest = stat_raw[stat_raw.rfind(")") + 1:].split()
                state = rest[0] if rest else "?"
                try:
                    wchan = (pdir / "wchan").read_text().strip() or "?"
                except Exception:
                    wchan = "?"
                try:
                    starttime_ticks = int(rest[19])               # Feld 22 in stat
                    age = time.time() - (btime + starttime_ticks / clk_tck)
                    age_s = f"{age:.0f}s"
                except (IndexError, ValueError):
                    age_s = "?"

                role = "CHILD" if pid in _FFMPEG_CHILD_PIDS else "LEFTOVER"
                hits.append(f"pid {pid} [{role}] state={state} "
                            f"wchan={wchan} alter={age_s}")
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                # Prozess verschwindet waehrend des Scans - normal
                continue
            except Exception:
                continue

        if hits:
            LOG.error("[Forensik] %s: %s", trigger, " | ".join(hits))
        else:
            LOG.error("[Forensik] %s: keine YT-ffmpeg-Prozesse gefunden", trigger)
    except Exception as e:
        # Forensik darf NIE den StreamStore stoeren
        LOG.warning("[Forensik] fehlgeschlagen: %s", e)

class FfmpegStderrReader(threading.Thread):
    """
    STDERR-READER (Revision 2026-12-04).

    HINTERGRUND: ffmpeg lief trotz fehlendem onfail=ignore am
    YouTube-Ziel bei 'Slave muxer #0 failed' WEITER (tee meldete
    'continuing with 1/2 slaves', siehe Journal 09:37 und 20:46).
    Der FATAL-Ansatz greift in dieser ffmpeg-Version also nicht
    zuverlaessig. Deshalb:

      - FFmpeg startet jetzt mit stderr=PIPE.
      - Dieser Thread reicht JEDE stderr-Zeile UNGEFILTERT an das
        Journal weiter (Identisches Verhalten wie vorher per
        journalctl, nur jetzt im Python-Logger).
      - Erkennt er:
          'Slave muxer #0 failed'   -> YouTube-Leg tot
          'All tee outputs failed'  -> beide Legs tot
        ...setzt er yt_slave_dead=True und ruft SOFORT die
        Forensik auf (Momentaufnahme des Zombie-Zustands).
      - Die Main-Loop sieht das Flag beim naechsten Frame-Durchlauf
        und triggert restart_stream() MIT wait_for_ingest-Backoff.

    Downtime bei YT-Slave-Abriss faellt damit von ~15 min
    (3 Strikes des externen Watchdogs) auf Sekunden. Der externe
    Watchdog (wettercam-watch.sh) bleibt als rueckwaertige
    Netzsicherung scharf.
    """

    def __init__(self, proc: subprocess.Popen):
        super().__init__(daemon=True, name="FfmpegStderr")
        self.stream = proc.stderr
        self.yt_slave_dead = False   # Konsumiert von der Main-Loop
        self.exited = False          # stderr zu (Prozess meist tot)

    def run(self):
        try:
            for raw in iter(self.stream.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip()
                if not line:
                    continue
                # JEDE Zeile ungefiltert ins Journal (wie bisher)
                LOG.warning("[FFmpeg] %s", line)

                if "Slave muxer #0 failed" in line:
                    self.yt_slave_dead = True
                    ffmpeg_forensics(f"SLAVE-FAIL: {line}")
                elif "All tee outputs failed" in line:
                    self.yt_slave_dead = True
                    ffmpeg_forensics(f"ALLE TEE-ZIELE TOT: {line}")
        except ValueError:
            # Pipe geschlossen (Normalfall beim Process-Kill)
            pass
        except Exception as e:
            LOG.warning("[FFmpeg] StderrReader-Fehler: %s", e)
        finally:
            self.exited = True
            LOG.info("[FFmpeg] StderrReader beendet (stderr zu)")
			
	# ============================ FFMPEG ============================

def check_rtmp_reachable(host: str = YT_RTMP_HOST, port: int = YT_RTMP_PORT,
                         timeout: float = 5.0) -> bool:
    """Schneller TCP-Vorabcheck: ist der YouTube-Ingest ueberhaupt erreichbar?"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_ingest(reason: str) -> None:
    """
    Blockierendes Warten, bis der YouTube-Ingress per TCP wieder
    erreichbar ist (Zustand bei naechtlicher ISP-Trennung).

    Waehrenddessen laeuft das Journal-Log im 30-s-Rhythmus, damit man
    im Nachhinein im journalctl sieht, wie lange die Leitung weg war.
    Exponentieller Sondier-Abstand (2 s -> 15 s), damit die Rueckkehr
    der Leitung schnell erkannt wird, ohne localhost/CPU zu belasten.
    """
    delay = 2.0
    next_report = 0.0
    while not check_rtmp_reachable(timeout=5.0):
        now = time.monotonic()
        if now >= next_report:
            LOG.warning("[Netz] YouTube-Ingest nicht erreichbar (%s) - "
                        "warte auf Netz ...", reason)
            next_report = now + INGEST_WAIT_REPORT_EVERY
        time.sleep(delay)
        delay = min(delay * 2, 15.0)
    LOG.info("[Netz] YouTube-Ingest wieder erreichbar")


def _tee_target(url: str, onfail_ignore: bool = False) -> str:
    """
    Baut ein tee-Muxer-Ziel.

    onfail_ignore=False (YouTube): Sollte die Verbindung abbrechen,
    sich FFmpeg eigentlich komplett beenden -> restart_stream().
    ABER (Forensik 2026-12-04): In dieser ffmpeg-Version laeuft der
    Prozess bei 'Slave muxer #0 failed' trotzdem WEITER. Die echte
    Absicherung ist deshalb der FfmpegStderrReader (siehe oben).
    onfail_ignore=True (mtx): Sekundaerziel darf stillschweigend
    ausfallen, ohne den Stream toedlich zu stoeren.
    """
    opts = "f=flv"
    if onfail_ignore:
        opts += ":onfail=ignore"
    return f"[{opts}]{url}"


def start_ffmpeg():
    """
    Startet FFmpeg mit konstanter Konfig (Bitrate/Aufloesung aendern
    sich nie -> kein Neustart beim Kamerawechsel noetig).

    NEU (REV 2026-12-04):
      - stderr=PIPE: JEDE ffmpeg-Zeile geht an den FfmpegStderrReader
        (ins Journal + Slave-Fail-Erkennung).
      - PID-Registry _FFMPEG_CHILD_PIDs fuer die Forensik (CHILD vs.
        LEFTOVER-Zombie).
      - Forensik-Snapshot bei jedem Spawn.

    Rueckgabe: (proc, reader) - reader ist der laufende
    FfmpegStderrReader-Thread fuer diesen Prozess.
    """
    if not YT_STREAM_KEY:
        raise SystemExit("YT_STREAM_KEY nicht gesetzt (in .env oder export YT_STREAM_KEY=...)")

    # YouTube = primaeres Ziel, FATAL (kein onfail=ignore!)
    targets = [_tee_target(f"{YT_RTMP_URL}/{YT_STREAM_KEY}", onfail_ignore=False)]
    if STREAM_TO_MTX:
        # mtx = sekundaeres Ziel, darf still ausfallen
        targets.append(_tee_target(MTX_RTMP_URL, onfail_ignore=TEE_MTX_ONFAIL_IGNORE))
    tee_url = "|".join(targets)

    base_in = [
        "ffmpeg", "-hide_banner", "-loglevel", FFMPEG_LOGLEVEL,
        "-rw_timeout", "15000000",         # 15 s in MIKROSEKUNDEN: write auf
                                           # haengenden Socket bricht ab -> FFmpeg
                                           # beendet sich -> restart_stream() greift
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{W}x{H}", "-r", str(FPS),
        "-thread_queue_size", "1024",
        "-i", "pipe:0",
        "-f", "lavfi",
        "-thread_queue_size", "1024",
        "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono",
        "-map", "0:v", "-map", "1:a",
    ]

    tail = [
        "-b:v", BITRATE,
        "-maxrate", MAXRATE,
        "-bufsize", BUFSIZE,
        "-g", str(KEYFRAME_INT),
        "-c:a", "aac", "-b:a", AUDIO_BITRATE, "-ac", "1",
        "-max_muxing_queue_size", "1024",
        "-f", "tee",
        tee_url,
    ]

    if HW_ENCODE:
        cmd = base_in + [
            "-vaapi_device", "/dev/dri/renderD128",
            "-vf", "format=nv12,hwupload",
            "-c:v", "h264_vaapi",
            "-rc_mode", "CBR",
            # "-quality" HIER ENTFERNT: h264_vaapi erwartet einen Integer-
            # Kompressionslevel, keine Preset-Namen wie "speed" -> Encoder
            # bricht mit "Error setting option quality" komplett ab.
            # Optional, falls Durchsatz-Tuning noetig ist (0 = schnellste):
            "-compression_level", "0",
            "-bf", "2",
        ] + tail
    else:
        # DURCHSATZ: ultrafast statt veryfast - wenn schon Software-Encoding,
        # dann mit maximalem Durchsatz (Qualitaet etwas schlechter bei
        # gleicher Bitrate, aber der Stream bricht nicht wegen CPU-Hunger)
        cmd = base_in + [
            "-c:v", "libx264", "-preset", "ultrafast",
        ] + tail

    dests = f"YouTube + mtx ({MTX_PATH})" if STREAM_TO_MTX else "YouTube"
    mtx_mode = ("onfail=ignore" if STREAM_TO_MTX and TEE_MTX_ONFAIL_IGNORE
                else ("aus" if not STREAM_TO_MTX else "fatal"))
    LOG.info("[FFmpeg] %s | %s | Key: %s",
             "VAAPI" if HW_ENCODE else "libx264", dests, MASKED_KEY)
    LOG.info("[FFmpeg] %s (max %s, buf %s) | g=%d (%.1fs) | audio %d Hz | "
             "YouTube=fatal | mtx=%s | loglevel=%s",
             BITRATE, MAXRATE, BUFSIZE, KEYFRAME_INT,
             KEYFRAME_INT / FPS, AUDIO_RATE, mtx_mode, FFMPEG_LOGLEVEL)

    # NEU: stderr abfangen statt ins Terminal -> StderrReader-Thread
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stderr=subprocess.PIPE)

    # PID registrieren (Forensik: CHILD statt LEFTOVER)
    _FFMPEG_CHILD_PIDS.add(proc.pid)

    # StderrReader starten: jede Zeile -> Journal, Slave-Fail -> Flag
    reader = FfmpegStderrReader(proc)
    reader.start()

    # Forensik-Snapshot direkt beim Spawn
    ffmpeg_forensics(f"Spawn pid={proc.pid}")

    return proc, reader


def stop_ffmpeg(proc: subprocess.Popen) -> None:
    """Sauber beenden: stdin schliessen, Terminieren, hartnaeckig toeten."""
    # PID aus der Registry nehmen (nach dem Kill nur noch LEFTOVER zaehlen)
    try:
        _FFMPEG_CHILD_PIDS.discard(proc.pid)
    except Exception:
        pass
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except Exception:
        pass
    try:
        if proc.stderr and not proc.stderr.closed:
            proc.stderr.close()   # StderrReader laeuft danach sauber aus
    except Exception:
        pass
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


# ============================ MAIN ============================

def main():
    if not check_rtmp_reachable():
        LOG.warning("[Netz] %s:%d nicht erreichbar (Firewall/DNS/Upstream?)",
                    YT_RTMP_HOST, YT_RTMP_PORT)
    else:
        LOG.info("[Netz] %s:%d erreichbar", YT_RTMP_HOST, YT_RTMP_PORT)

    # --- Daylight-Gate: ERSTER Probe synchron, damit ein Nachtstart
    #     sofort die Nachtkamera oeffnet (kein Swap 60 s nach Start).
    gate = None
    active_day = True
    if DAY_NIGHT_SWITCH:
        if DAYLIGHT_SCRIPT.exists():
            gate = DaylightGate(DAYLIGHT_SCRIPT)
            active_day = gate.probe_now()
            gate.start()
        else:
            LOG.warning("[Daylight] %s fehlt - Umschaltung deaktiviert",
                        DAYLIGHT_SCRIPT)

    active_dev = cam_device(active_day)
    cap = open_camera(active_dev)
    if not cap.isOpened():
        raise SystemExit(f"Kamera {active_dev} konnte nicht geoeffnet werden")
    LOG.info("[Kamera] Start auf %s (%s)",
             active_dev, "Tag" if active_day else "Nacht")

    # --- Wetter: erster Abruf BLOCKIEREND vor FFmpeg-Start, damit das
    #     allererste gestreamte Frame bereits Overlay + Radar hat.
    #     (Kostet max. ~11 s Startverzoegerung bei Timeouts.)
    worker = WeatherWorker()
    worker.update_once()
    worker.start()

    watchdog = None
    if STREAM_TO_MTX:
        watchdog = MtxWatchdog(MTX_HLS_URL)
        watchdog.start()

    proc, reader = start_ffmpeg()
    proc_started = time.monotonic()          # fuer Restart-Backoff/Uptime
    writer = PipeWriter(proc, FPS)
    writer.start()
    LOG.info("[Stream] laeuft - PipeWriter sendet konstant %d fps (Ctrl+C zum Beenden)", FPS)

    fps_t = time.time()
    cap_n = 0
    restarts = 0
    ffmpeg_backoff = FFMPEG_RESTART_BACKOFF_START  # Restart-Pause, waechst bei Netzausfall
    sent_prev, rep_prev = 0, 0
    retry_delay = RECONNECT_BACKOFF_START

    # Log-once-Zustand: Rotation/Normalize nur beim ERSTEN Frame einer
    # Kamera protokollieren (verhindert 30 Logzeilen/s im Journal)
    cam_logged_rot = False
    cam_logged_norm = False

    def switch_camera(new_day: bool):
        """
        Kamera wechseln - OHNE FFmpeg-Neustart.
        Waehrend der Umschaltung (1-2 s ohne Frame) sendet der PipeWriter
        das letzte Bild weiter -> YouTube und Safari sehen kein Loch.
        """
        nonlocal cap, active_day, active_dev
        nonlocal cam_logged_rot, cam_logged_norm

        old_label = "Tag" if active_day else "Nacht"
        new_label = "Tag" if new_day else "Nacht"
        LOG.info("[Kamera] Wechsle %s -> %s", old_label, new_label)

        try:
            cap.release()
        except Exception:
            pass
        time.sleep(CAM_SETTLE_TIME)

        new_dev = cam_device(new_day)
        new_cap = open_camera(new_dev)
        if new_cap.isOpened():
            cap = new_cap
            active_day = new_day
            active_dev = new_dev
            cam_logged_rot = False
            cam_logged_norm = False
            LOG.info("[Kamera] %s aktiv (%s)", new_label, new_dev)
        else:
            LOG.error("[Kamera] %s (%s) oeffnet nicht - zurueck auf %s",
                      new_label, new_dev, old_label)
            new_cap.release()
            cap = open_camera(cam_device(active_day))
            if not cap.isOpened():
                LOG.critical("[Kamera] Auch die %s-Kamera kommt nicht zurueck!",
                             old_label)

    def restart_stream(reason: str):
        """
        FFmpeg ersetzen, StderrReader neu starten, Writer neu ankoppeln.

        NETZ-AUSFALL-LOGIK:
        1. Vor dem Neustart blockierend warten, bis der YouTube-Ingest
           wieder per TCP erreichbar ist (wait_for_ingest). Bei der
           naechtlichen ISP-Trennung wuerde ein sofortiger Neustart
           naemlich genauso scheitern wie der alte Prozess.
        2. Restart-Backoff: Lebte der tote FFmpeg nur kurz
           (< FFMPEG_RESTART_MIN_UPTIME), waechst die Pause zwischen
           den Neustarts exponentiell (2 -> 60 s), damit ein laengerer
           Netzausfall kein Restart-Hammering erzeugt.
        """
        nonlocal restarts, proc_started, ffmpeg_backoff, proc, reader
        restarts += 1
        uptime = time.monotonic() - proc_started
        if uptime < FFMPEG_RESTART_MIN_UPTIME:
            # FFmpeg lebte nur kurz -> Backoff vergroessern
            ffmpeg_backoff = min(ffmpeg_backoff * 2, FFMPEG_RESTART_BACKOFF_MAX)
        else:
            # FFmpeg lebte lange und stabil -> Backoff zuruecksetzen
            ffmpeg_backoff = FFMPEG_RESTART_BACKOFF_START
        LOG.error("[Stream] Neustart #%d: %s (Uptime %.0f s, Restart-Pause %.0f s)",
                  restarts, reason, uptime, ffmpeg_backoff)

        writer.detach()
        stop_ffmpeg(proc)
        ffmpeg_forensics(f"Neustart #{restarts}: {reason}")

        # Solange kein Ingest erreichbar ist, hat ein Neustart keinen
        # Sinn: blockierend auf Netz warten (Log alle 30 s im Journal).
        wait_for_ingest(f"Neustart #{restarts}: {reason}")
        time.sleep(ffmpeg_backoff)

        new_proc, new_reader = start_ffmpeg()
        proc = new_proc
        reader = new_reader
        proc_started = time.monotonic()
        writer.attach(new_proc)
        if watchdog is not None:
            watchdog.reset()
        return new_proc

    try:
        while True:
            # --- Tag/Nacht-Umschaltung (OHNE FFmpeg-Neustart) ---
            if gate is not None and gate.next_is_day is not None:
                target_day = gate.next_is_day
                gate.next_is_day = None
                if target_day != active_day:
                    switch_camera(target_day)

            ok, frame = cap.read()
            if not ok:
                LOG.warning("[Kamera] read() fehlgeschlagen - reconnect in %.1fs "
                            "(Writer haelt derweil das letzte Bild)", retry_delay)
                time.sleep(retry_delay)
                # Exponential-Backoff: 0.5 -> 1 -> 2 -> 4 -> 8 -> 10s max
                retry_delay = min(retry_delay * 2, RECONNECT_BACKOFF_MAX)
                try:
                    cap.release()
                except Exception:
                    pass
                cap = open_camera(active_dev)
                continue
            elif retry_delay != RECONNECT_BACKOFF_START:
                retry_delay = RECONNECT_BACKOFF_START

            # 0) Rotation nach Kamera-Einstellung (0, 90, 180, 270 Grad)
            rot_deg = ROTATION_DAY if active_day else ROTATION_NIGHT
            frame = rotate_deg(frame, rot_deg)
            if rot_deg in (90, 270) and not cam_logged_rot:
                LOG.info("[Rotation] %s-Kamera: %d (native dims: %dx%d)",
                         "Tag" if active_day else "Nacht",
                         rot_deg, frame.shape[1], frame.shape[0])
                cam_logged_rot = True

            # 1) Normalisierung auf 1280x720 (Center-Crop auf 16:9, dann Scale)
            if frame.shape[1] != W or frame.shape[0] != H:
                fb_w, fb_h = frame.shape[1], frame.shape[0]
                frame = normalize_to_16_9(frame, W, H)
                if not cam_logged_norm:
                    LOG.info("[Normalize] %dx%d -> %dx%d (Center-Crop+Scale)",
                             fb_w, fb_h, W, H)
                    cam_logged_norm = True

            # 2) Effekte (Blur/Balken) VOR den Overlays
            frame = apply_effects(frame)

            with STATE_LOCK:
                text_blend = STATE["text_blend"]
                radar = STATE["radar"]

            # 3) Text-Overlay mittig
            composite(frame, text_blend)

            # 4) Regenradar unten rechts
            if radar is not None:
                rh, rw = radar.shape[:2]
                y0 = H - RADAR_MARGIN - rh
                x0 = W - RADAR_MARGIN - rw
                if y0 >= 0 and x0 >= 0:
                    frame[y0:y0 + rh, x0:x0 + rw] = radar

            # 5) Statuszeile unten links
            draw_status_line(frame, "Tag" if active_day else "Nacht")

            # --- Frame an den PipeWriter uebergeben ---
            # Ab hier darf das Array NICHT mehr veraendert werden - der
            # Writer haelt die Referenz bis zum naechsten push().
            if not frame.flags["C_CONTIGUOUS"]:
                frame = np.ascontiguousarray(frame)
            writer.push(frame)

            # --- Health-Check: FFmpeg-Prozess noch am Leben? ---
            # (Trifft jetzt auch den Netzausfall: YouTube-Ziel ist fatal,
            #  d.h. stirbt die RTMP-Session, beendet sich FFmpeg HIER
            #  und nicht erst per Cron um :07.)
            if proc.poll() is not None:
                proc = restart_stream("FFmpeg-Prozess wurde unerwartet beendet")
            # --- Health-Check: Pipe-Schreibfehler im Writer? ---
            elif writer.error is not None:
                err = writer.error
                proc = restart_stream(f"Pipe-Schreibfehler ({err!r})")
            # --- Health-Check (NEU, REV 2026-12-04): YT-Slave tot? ---
            # ffmpeg laeuft bei 'Slave muxer #0 failed' in dieser Version
            # WEITER (nur noch mtx-Leg). Der StderrReader hat das Flag
            # gesetzt -> SOFORT neustarten, nicht auf den externen
            # Watchdog (3 Strikes / ~15 min) warten.
            elif reader.yt_slave_dead:
                reader.yt_slave_dead = False
                proc = restart_stream("YT-Slave tot (Slave muxer #0 failed / "
                                      "All tee outputs failed)")

            # --- Health-Check: mtx-Ziel (nur wenn Auto-Neustart aktiv) ---
            if (watchdog is not None and watchdog.needs_restart):
                watchdog.needs_restart = False
                proc = restart_stream("mtx-Zielstream nicht erreichbar")

            # --- Statistik: Capture-Rate vs. Senderate ---
            cap_n += 1
            if cap_n >= 100:
                elapsed = time.time() - fps_t
                cap_fps = cap_n / elapsed
                sent, rep = writer.snapshot_counters()
                d_sent = sent - sent_prev
                d_rep = rep - rep_prev
                total = d_sent + d_rep
                rep_pct = (100.0 * d_rep / total) if total else 0.0
                LOG.info("[Perf] capture %.1f fps | sent %.1f fps "
                         "(repeat %.0f%%) | Load: %.2f | Cam: %s | Restarts: %d",
                         cap_fps, total / elapsed, rep_pct,
                         os.getloadavg()[0],
                         "Tag" if active_day else "Nacht", restarts)
                fps_t = time.time()
                cap_n = 0
                sent_prev, rep_prev = sent, rep

    except KeyboardInterrupt:
        LOG.info("[Stream] Beende ...")
    finally:
        worker.stop_event.set()
        if watchdog is not None:
            watchdog.stop_event.set()
        if gate is not None:
            gate.stop_event.set()
        writer.stop_event.set()
        try:
            cap.release()
        except Exception:
            pass
        stop_ffmpeg(proc)


if __name__ == "__main__":
    main()
