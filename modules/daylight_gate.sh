#!/usr/bin/env python3
"""Tag/Nacht-Gate per astral 3.x (zivile Daemmerung, Depression 6 Grad).
Exit 0 = Tag, Exit 3 = Nacht - gleiche Semantik wie das sunwait-Script."""
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
from astral import Observer
from astral.sun import dawn, dusk

TZ = ZoneInfo("Europe/Berlin")
OBS = Observer(latitude=49.454, longitude=11.078, elevation=0.0)

now = datetime.now(TZ)
d = dawn(OBS, now.date(), depression=6.0, tzinfo=TZ)
k = dusk(OBS, now.date(), depression=6.0, tzinfo=TZ)

print(f"DAWN={d:%H:%M} DUSK={k:%H:%M} NOW={now:%H:%M}")
sys.exit(0 if d <= now <= k else 3)
