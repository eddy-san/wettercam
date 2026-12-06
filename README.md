# wettercam

**24/7-Wettercam-Livestream (Nürnberg-Laufamholz) mit selbstheilender Pipeline.**

Eine fest installierte Kamera streamt rund um die Uhr zu YouTube und parallel als HLS ins lokale Netz. Das Besondere ist nicht der Stream, sondern die Kette darum: Erkennt ein Skript, dass der Stream gestorben ist — und belebt ihn sich selbst wieder. Ohne Mensch. Auch nachts um drei.

🚦 Live-Status der Kette: <https://roth-it-solutions.de/wettercam/camstatus.html>

[![Wettercam-Livestream live](https://img.youtube.com/vi/I1roCKxXHyQ/maxresdefault.jpg)](https://www.youtube.com/live/I1roCKxXHyQ)

## Warum das Ganze?

Ein 24/7-Livestream hat keine Arbeitszeit. Stirbt der Stream nachts um drei, ist er acht Stunden tot, bis jemand aufwacht. Nach der nächsten DSL-Zwangstrennung stirbt er wieder. Deshalb braucht so eine Kamera keine „Stabilität", sondern **Unabhängigkeit von menschlichem Eingreifen**: Sie muss selbst merken, wenn was hängt, und sich selbst wiederbeleben — in Minuten, nicht Stunden.

Die hier dokumentierte Kette ist das Ergebnis mehrerer Fehlerjagden — Zombies im Kernel, halbtote Muxer, eine fehlende return-Anweisung und eine Firewall-Regel, die nur die halbe Welt traf. Die wichtigsten Erkenntnisse stecken unten in der Tabelle.

## Architektur

```
Kamera (USB, Starvis) ──► youtube.py ──► ffmpeg (Intel VAAPI, CBR) ──┬──► YouTube (RTMPS, Slave #0, fatal)
                                                │                    └──► MediaMTX (RTMP→HLS, Slave #1, onfail=ignore)
                                                ├──► Overlay (Wetter, Flugzeuge, Uhr)
                                                ▼
                                     FfmpegStderrReader (stderr-Forensik)
                                                ▼
                            restart_stream() ── check_rtmp_reachable() ── wait_for_ingest()
                                                ▼ Journal-Marker („warte auf Netz")
                                     wettercam-watch.sh (Wait-Guard, Strikes, Reviver)
                                                ▼
                                     03:30-Reboot (letzte Instanz)
```

Drei Ebenen, eine Eskalationslogik:

| Ebene | Komponente | Aufgabe | Latenz |
|---|---|---|---|
| 1 | `youtube.py` (StderrReader, rw_timeout, restart_stream) | Sekunden-Heilung im laufenden Prozess | Sekunden |
| 2 | `wettercam-watch.sh` (Sensoren, Strikes, Reviver) | Sicherheitsnetz, wenn Ebene 1 schläft | ~15 min (3 Strikes × 5-min-Zyklus) |
| 0 | Täglicher Reboot 03:30 | Letzte Instanz gegen Kernel-Limbos (D-State) | präventiv |

**Das Postfach-Prinzip:** Die Ebenen kennen sich nicht. `youtube.py` schreibt seinen Zustand („YouTube-Ingest nicht erreichbar – warte auf Netz") als Marker ins Systemjournal, der Watchdog liest dieselben Zeilen und friert seine Strikes ein, solange Ebene 1 aktiv am Problem arbeitet. Keine Variablen, keine Aufrufe — nur eine Sprachkonvention im Log. Robust und debuggbar.

**Tee-Muxer:** Ein Encoder, zwei Ziele. Stirbt das YouTube-Bein, lebt das lokale HLS weiter (und umgekehrt). Der YouTube-Slave ist fatal konfiguriert (Fehler → Neustart), der MediaMTX-Slave bewusst `onfail=ignore`.

## Fehlerklassen und wie die Kette sie deckt

Wasserdicht heißt nicht: Nichts kann mehr kaputtgehen. Es heißt: Jede bekannte Fehlerklasse hat einen erkennenden Sensor, eine begrenzte Reaktionszeit und einen geprüften Reparaturweg.

| Fehlerklasse | Typisches Beispiel | Wer erkennt es | Reaktionszeit | Reparatur bewährt durch |
|---|---|---|---|---|
| Gegenseite kappt (sauber) | „Broken Pipe" — YouTube schließt den Ingest | stderr-Reader im Skript | Sekunden | Produktion + Test |
| Netz komplett weg | Fritzbox-Strom, DSL-Zwangstrennung | Schreibfrist (rw_timeout, 15 s) | Sekunden | Feuerprobe 1 und 2 |
| Netz verstummt ohne Meldung | Black Hole — Pakete verschwinden still | Schreibfrist nach Puffer-Füllstand (~3–5 min) | wenige Minuten | Feuerprobe 3 |
| Skript selbst hängt | Zombies, Prozesse im Kernel-Limbo (D-State) | äußerer Watchdog | ~15 min | produktionsbewährt |
| Alles andere | Rechner-Crash, Grafiktreiber-Chaos | täglicher Neustart 03:30 | präventiv | jahrelange Praxis |
| Menschliche Blindheit | „alle Ampeln grün, nichts geht" | Ampel-Statusseite | Live-Einblick | Produktion |

Drei Eigenschaften machen die Kette in der Summe dicht:

- **Redundanz über verschiedene Blindstellen:** Kein Sensor sieht alles. Der Socket-Check sieht Verbindungen, nicht Datenfluss; die FPS-Statistik zeigt Versuchtes, nicht Angekommenes. Erst die Kombination deckt jeden Fall ab.
- **Abgestufte Eskalation mit Protokoll:** Innen heilt Sekundenschäden, außen greift erst nach Minuten — und die Ebenen absprechen sich über das Journal, statt sich zu stören.
- **Geprüft statt vermutet:** Jede Zeile der Tabelle steht für mindestens einen echten Vorfall oder eine absichtliche Sabotage mit Protokoll.

## Lessons Learned (die Kurzversion)

1. **Alle Ampeln können grün sein, während der Stream längst tot ist.** Der heimtückischste Fehler ist nicht der laute, sondern der stille: DSL-Zwangstrennung ohne Abschiedspaket, Zombies in unverzichtbarem Kernel-Zustand, Muxer, der „continuing with 1/2 slaves" meldet und dabei für alle Zuschauer tot ist.
2. **rw_timeout macht Zombies sterblich.** Eine Schreibfrist von 15 Sekunden verwandelt Stunden untoter Prozesse in Sekunden — und ist zugleich die einzige Decke gegen das Black-Hole-Szenario (erkennbar erst, wenn die Kernel-Puffer voll sind, ~3–5 min).
3. **Eine Rettungskette, die nie gerettet hat, hat einen Bug.** Der Totalausfall-Test deckte eine fehlende `return`-Anweisung auf: Eine komplette Verteidigungslinie existierte nur auf dem Papier, der Systemdienst hatte die ganze Zeit still vertuscht, dass er sie ersetzt.
4. **Wer Dual-Stack betreibt, testet Dual-Stack.** Eine Firewall-Regel, die nur IPv4 abdeckt, ist eine Illusion — der Stream lief munter über IPv6 weiter, während die „Blockade" nichts blockte.
5. **Konfigurierte Fehlertoleranz ist nicht Beobachtung.** `onfail=ignore` hält den Prozess am Leben — aber „lauft" heißt nicht „Viewern Bild zeigen".

Details, Story und Herleitung: <https://roth-it-solutions.de/blog/> (Beitrag „Zombie-Fehlerjagd").

## Setup (Kurzreferenz)

| Baustein | Wert |
|---|---|
| Betriebssystem | Debian/Ubuntu, systemd |
| Dienste | `youtube-stream.service`, `mediamtx`, `radar.service`, `icecast2` |
| Encoder | ffmpeg, `h264_vaapi` (Intel iGPU), CBR 3000k/3500k, 1280×720@30, `-rw_timeout 15000000` |
| Muxer | `-f tee "[f=flv]rtmps://a.rtmps.youtube.com:443/live2/<KEY>\|[f=flv:onfail=ignore]rtmp://127.0.0.1:1935/wettercam"` |
| Skripte | `/var/www/html/webcam/youtube.py`, `/usr/local/bin/wettercam-watch.sh`, `cam_status.py` (alle 5 min per cron) |
| Watchdog-Zyklus | 5 min, 3 Strikes → Reviver (stop → 20 s Pause → pkill Reste → start) |
| Schutzklauseln | Uptime < 180 s, Reboot-Fenster 03:28–03:38, Wait-Guard über Journal-Marker |

## Diagnose-Befehle

```bash
# Live-Log des Streams verfolgen
journalctl -u youtube-stream -f

# Letzte 100 Zeilen
journalctl -u youtube-stream -n 100 --no-pager

# Vorfall im Zeitfenster rekonstruieren
journalctl -u youtube-stream --since "10:50" --until "11:10" --no-pager

# Fehler und Neustarts der letzten 24 h
journalctl -u youtube-stream --since "24 hours ago" --no-pager \
  | grep -E "ERROR|WARNING|Neustart|Started|Stopped|failed"

# Läuft der Dienst? Seit wann? Speicher?
systemctl status youtube-stream.service

# Zombie-Check: genau EINE Zeile ist richtig
pgrep -af "ffmpeg.*rtmps"

# Ingest-Check (Dual-Stack: IPv4 und IPv6 möglich!)
ss -Htn state established '( dport = :443 )'

# Watchdog-Log: Metriken, Alerts, Reviver-Entscheidungen
tail -30 /var/log/wettercam_watch.log
grep -E "ALERT|REVIVER|STRIKE" /var/log/wettercam_watch.log | tail -20

# Sanfter Neustart — NIE systemctl restart (20 s Pause sind Teil des Protokolls)
sudo systemctl stop youtube-stream.service && sleep 20 && sudo systemctl start youtube-stream.service

# Crash oder geplanter Reboot? (shutdown-Eintrag = geplant)
last -x reboot shutdown | head -10

# USB/Kamera-Probleme im Kernel-Log
dmesg | grep -iE "uvc|usb.*reset|disconnect" | tail -20
```

## Lizenz

MIT — gießen erlaubt. Über Erfahrungsberichte mit eigenen Selbstheilungs-Ketten freue ich mich.
