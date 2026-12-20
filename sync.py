#!/usr/bin/env python3
"""
Sync planned workouts from TrainingPeaks into intervals.icu.

TrainingPeaks has no public API for individual (free) accounts; its official
API is partner-only. This script uses the same web API the TrainingPeaks
website uses, authenticated with your own browser login cookie. It works on
free (Basic) accounts because it only *reads* your calendar.

Each workout becomes a planned WORKOUT event in intervals.icu. Structured
workouts (intervals with %FTP / %LTHR / %pace targets) are converted to
intervals.icu workout text so they show as a structured workout and can be
pushed on to Garmin/Wahoo/Zwift from intervals.icu.

Running it again is safe: events created by this script carry a "tp:<id>"
marker. Changed workouts are updated, and workouts deleted or moved in
TrainingPeaks are removed from today onward. Nothing without the marker is
ever touched.

Configuration (environment variables):
  TP_AUTH_COOKIE      required  value of the Production_tpAuth cookie
                                (the full "Cookie:" header is also accepted)
  INTERVALS_API_KEY   required  intervals.icu Settings > Developer Settings
  INTERVALS_ATHLETE_ID required e.g. i123456 (same page)
  DAYS_BACK           optional  default 7 (use e.g. 3650 once to copy history)
  DAYS_AHEAD          optional  default 365
  DRY_RUN             optional  "1" to print what would change, change nothing

Only the Python standard library is used.
"""

import base64
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

TP_API = "https://tpapi.trainingpeaks.com"
ICU_API = "https://intervals.icu/api/v1"
# Markers: tp:<id> workout, tpnote:<id> calendar note, tpevent:<id> event/race
MARKER_RE = re.compile(r"\b(tp|tpnote|tpevent):(\d+)\b")
USER_AGENT = "tp-to-intervals-sync/1.0"


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

class HttpError(Exception):
    def __init__(self, status, url, body):
        super().__init__(f"HTTP {status} for {url}: {body[:300]}")
        self.status = status


def http(method, url, headers=None, body=None):
    data = None
    headers = dict(headers or {})
    headers.setdefault("User-Agent", USER_AGENT)
    headers.setdefault("Accept", "application/json")
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(5):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
            return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            body_text = e.read().decode(errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(int(e.headers.get("Retry-After") or 0) or 2 ** (attempt + 1))
                continue
            raise HttpError(e.code, url, body_text) from None
        except (urllib.error.URLError, TimeoutError):
            if attempt < 4:
                time.sleep(2 ** (attempt + 1))
                continue
            raise


def date_chunks(start, end, days):
    """Split [start, end] into consecutive inclusive ranges of at most `days` days."""
    cur = start
    while cur <= end:
        stop = min(cur + dt.timedelta(days=days - 1), end)
        yield cur, stop
        cur = stop + dt.timedelta(days=1)


# --------------------------------------------------------------------------
# TrainingPeaks
# --------------------------------------------------------------------------

def normalise_cookie(raw):
    """Accept the bare cookie value, 'Production_tpAuth=...', or a whole Cookie header."""
    raw = raw.strip()
    m = re.search(r"Production_tpAuth=([^;\s]+)", raw)
    value = m.group(1) if m else raw
    return f"Production_tpAuth={value}"


class TrainingPeaks:
    def __init__(self, cookie):
        self.cookie = normalise_cookie(cookie)
        self.token = None
        self.user_id = None

    def login(self):
        try:
            res = http("GET", f"{TP_API}/users/v3/token", {"Cookie": self.cookie})
        except HttpError as e:
            raise SystemExit(
                f"TrainingPeaks rejected the login cookie ({e.status}). It has probably "
                "expired: log in to app.trainingpeaks.com again and update TP_AUTH_COOKIE."
            )
        token = (res or {}).get("token", {}).get("access_token")
        if not token:
            raise SystemExit(
                "TrainingPeaks did not return an access token. The cookie is probably "
                "expired or wrong: update TP_AUTH_COOKIE."
            )
        self.token = token
        user = self._get("/users/v3/user")["user"]
        self.user_id = user["userId"]

    def _get(self, path):
        return http("GET", TP_API + path, {"Authorization": f"Bearer {self.token}"})

    def _range(self, kind, start, end):
        out, seen = [], set()
        for a, b in date_chunks(start, end, 30):
            for item in self._get(
                f"/fitness/{kind}/{a.isoformat()}/{b.isoformat()}".replace("{u}", str(self.user_id))
            ) or []:
                key = item.get("workoutId") or item.get("id")
                if key not in seen:
                    seen.add(key)
                    out.append(item)
        return out

    def workouts(self, start, end):
        return self._range("v6/athletes/{u}/workouts", start, end)

    def notes(self, start, end):
        return self._range("v1/athletes/{u}/calendarNote", start, end)

    def events(self, start, end):
        return self._range("v6/athletes/{u}/events", start, end)


# --------------------------------------------------------------------------
# TrainingPeaks workout -> intervals.icu event
# --------------------------------------------------------------------------

# TrainingPeaks workoutTypeValueId -> intervals.icu activity type
TP_TYPES = {
    1: "Swim",
    2: "Ride",
    3: "Run",
    4: "Other",            # brick
    5: "Other",            # cross-training
    6: "Other",            # race
    7: None,               # day off -> NOTE
    8: "MountainBikeRide",
    9: "WeightTraining",   # strength
    10: "Other",           # custom
    11: "NordicSki",
    12: "Rowing",
    13: "Walk",
    100: "Other",
}

# TrainingPeaks intensity metric -> intervals.icu target suffix
TP_TARGET_UNITS = {
    "percentOfFtp": "%",
    "percentOfThresholdHr": "% LTHR",
    "percentOfMaxHr": "% HR",
    "percentOfThresholdPace": "% Pace",
}


class Unsupported(Exception):
    pass


def fmt_duration(seconds):
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    out = (f"{h}h" if h else "") + (f"{m}m" if m else "") + (f"{s}s" if s else "")
    return out or "0s"


def fmt_length(length):
    unit = (length or {}).get("unit")
    value = (length or {}).get("value")
    if value is None:
        raise Unsupported("step without length")
    if unit == "second":
        return fmt_duration(value)
    if unit == "minute":
        return fmt_duration(value * 60)
    if unit == "hour":
        return fmt_duration(value * 3600)
    if unit == "meter":
        return f"{value / 1000:g}km"
    if unit == "kilometer":
        return f"{value:g}km"
    if unit == "mile":
        return f"{value:g}mi"
    raise Unsupported(f"length unit {unit!r}")


def fmt_range(lo, hi):
    if lo is None and hi is None:
        return None
    lo = hi if lo is None else lo
    hi = lo if hi is None else hi
    lo, hi = round(lo, 1), round(hi, 1)
    lo, hi = (int(lo) if lo == int(lo) else lo), (int(hi) if hi == int(hi) else hi)
    return f"{lo}" if lo == hi else f"{lo}-{hi}"


def step_line(step, unit_suffix):
    parts = ["-"]
    name = (step.get("name") or "").replace("\n", " ").strip()
    # intervals.icu reads leading text as the step label; keep it free of
    # characters it would treat as syntax.
    if name:
        parts.append(name.replace("-", " ").replace("\\", "/"))
    parts.append(fmt_length(step.get("length")))

    main = None
    cadence = None
    for t in step.get("targets") or []:
        if t.get("unit") in (None, ""):
            main = main or t
        elif t.get("unit") == "roundOrStridePerMinute":
            cadence = cadence or t
    if main:
        rng = fmt_range(main.get("minValue"), main.get("maxValue"))
        if rng:
            parts.append(f"{rng}{unit_suffix}")
    if cadence:
        rng = fmt_range(cadence.get("minValue"), cadence.get("maxValue"))
        if rng:
            parts.append(f"{rng}rpm")
    return " ".join(parts)


def structure_to_text(structure):
    """Convert TrainingPeaks 'structure' JSON to intervals.icu workout text."""
    if isinstance(structure, str):
        structure = json.loads(structure) if structure.strip() else None
    if not structure or not structure.get("structure"):
        return None
    metric = structure.get("primaryIntensityMetric")
    suffix = TP_TARGET_UNITS.get(metric)
    if suffix is None:
        raise Unsupported(f"intensity metric {metric!r}")

    lines = []
    for block in structure["structure"]:
        btype = block.get("type")
        steps = block.get("steps") or []
        if btype == "step":
            if not steps:
                continue
            lines.append(step_line(steps[0], suffix))
        elif btype in ("repetition", "rampUp", "rampDown"):
            length = block.get("length") or {}
            reps = int(length.get("value") or 1) if length.get("unit") == "repetition" else 1
            lines.append("")
            if reps > 1:
                lines.append(f"{reps}x")
            lines.extend(step_line(s, suffix) for s in steps)
            lines.append("")
        else:
            raise Unsupported(f"block type {btype!r}")
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def is_unplanned_completed(w):
    """A completed activity with nothing planned (e.g. a ride uploaded from Garmin).
    intervals.icu gets those straight from your device, so skip them."""
    planned = any(
        w.get(k) for k in ("totalTimePlanned", "distancePlanned", "tssPlanned", "structure")
    )
    return bool(w.get("totalTime")) and not planned


def note_to_event(n):
    day = (n.get("noteDate") or "")[:10]
    parts = [n["description"].strip()] if n.get("description") else []
    parts.append(f"(from TrainingPeaks, tpnote:{n['id']})")
    return f"tpnote:{n['id']}", {
        "category": "NOTE",
        "start_date_local": f"{day}T00:00:00",
        "name": (n.get("title") or "").strip() or "Note",
        "description": "\n\n".join(parts),
    }


def event_icu_type(event_type):
    t = (event_type or "").lower()
    if "mountain" in t or t.startswith("cyclingmtb"):
        return "MountainBikeRide"
    if t.startswith("cycling"):
        return "Ride"
    if t.startswith("running") or t.startswith("trail"):
        return "Run"
    if t.startswith("swim") or "openwater" in t:
        return "Swim"
    if "ski" in t:
        return "NordicSki"
    if "row" in t:
        return "Rowing"
    return "Other"


def race_to_event(r):
    """TrainingPeaks event (race/goal). A/B/C priority -> intervals.icu RACE_A/B/C;
    events without a priority become notes so they don't count as races."""
    day = (r.get("eventDate") or "")[:10]
    prio = (r.get("atpPriority") or "").strip().upper()
    parts = []
    if r.get("description"):
        parts.append(r["description"].strip())
    if r.get("comment"):
        parts.append(r["comment"].strip())
    if r.get("distance"):
        parts.append(f"Distance: {r['distance']:g} {r.get('distanceUnits') or ''}".strip())
    goals = r.get("goals")
    if isinstance(goals, list):
        texts = [g if isinstance(g, str) else (g.get("text") or g.get("goal") or g.get("description") or "")
                 for g in goals]
        texts = [t.strip() for t in texts if t and t.strip()]
        if texts:
            parts.append("Goals:\n" + "\n".join(f"* {t}" for t in texts))
    parts.append(f"(from TrainingPeaks, tpevent:{r['id']})")
    name = (r.get("name") or "").strip() or "Event"
    event = {"start_date_local": f"{day}T00:00:00", "description": "\n\n".join(parts)}
    if prio in ("A", "B", "C"):
        event.update(category=f"RACE_{prio}", name=name, type=event_icu_type(r.get("eventType")))
    else:
        event.update(category="NOTE", name=f"Event: {name}")
    return f"tpevent:{r['id']}", event


def to_event(w):
    tp_id = str(w["workoutId"])
    key = f"tp:{tp_id}"
    day = (w.get("workoutDay") or "")[:10]
    type_id = w.get("workoutTypeValueId")
    icu_type = TP_TYPES.get(type_id, "Other")
    title = (w.get("title") or "").strip() or ("Day off" if type_id == 7 else "Workout")

    text_parts = []
    if w.get("description"):
        text_parts.append(w["description"].strip())
    if w.get("coachComments"):
        text_parts.append("Coach: " + w["coachComments"].strip())

    steps = None
    try:
        steps = structure_to_text(w.get("structure"))
    except (Unsupported, ValueError, KeyError, TypeError) as e:
        print(f"  ! {day} {title}: structure not converted ({e}); copying text only")

    if steps:
        text_parts.append(steps)
    text_parts.append(f"(from TrainingPeaks, tp:{tp_id})")
    description = "\n\n".join(text_parts)

    event = {
        "start_date_local": f"{day}T00:00:00",
        "name": title,
        "description": description,
    }
    if icu_type is None:
        event["category"] = "NOTE"
        return key, event

    event["category"] = "WORKOUT"
    event["type"] = icu_type
    if not steps:
        # Without structure, give intervals.icu the planned totals directly.
        if w.get("totalTimePlanned"):
            event["moving_time"] = int(round(w["totalTimePlanned"] * 3600))
        if w.get("distancePlanned"):
            event["distance"] = float(w["distancePlanned"])
        if w.get("tssPlanned"):
            event["icu_training_load"] = int(round(w["tssPlanned"]))
    return key, event


# --------------------------------------------------------------------------
# intervals.icu
# --------------------------------------------------------------------------

class Intervals:
    def __init__(self, api_key, athlete_id):
        auth = base64.b64encode(f"API_KEY:{api_key}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}"}
        self.base = f"{ICU_API}/athlete/{athlete_id}"

    def events(self, start, end):
        out = {}
        for a, b in date_chunks(start, end, 180):
            for e in http(
                "GET",
                f"{self.base}/events?oldest={a.isoformat()}&newest={b.isoformat()}",
                self.headers,
            ) or []:
                out[e["id"]] = e
        return list(out.values())

    def create(self, event):
        return http("POST", f"{self.base}/events", self.headers, event)

    def update(self, event_id, event):
        return http("PUT", f"{self.base}/events/{event_id}", self.headers, event)

    def delete(self, event_id):
        return http("DELETE", f"{self.base}/events/{event_id}", self.headers)


def differs(existing, wanted):
    for k, v in wanted.items():
        have = existing.get(k)
        if k == "start_date_local":
            have, v = (have or "")[:10], v[:10]
        if (have or None) != (v or None):
            return True
    return False


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def env(name, default=None, required=False):
    v = os.environ.get(name, default)
    if required and not v:
        raise SystemExit(f"Missing environment variable {name}")
    return v


def main():
    cookie = env("TP_AUTH_COOKIE", required=True)
    api_key = env("INTERVALS_API_KEY", required=True)
    athlete_id = env("INTERVALS_ATHLETE_ID", required=True)
    days_back = int(env("DAYS_BACK", "7"))
    days_ahead = int(env("DAYS_AHEAD", "365"))
    dry = env("DRY_RUN", "") in ("1", "true", "yes")

    today = dt.date.today()
    start, end = today - dt.timedelta(days=days_back), today + dt.timedelta(days=days_ahead)
    print(f"Syncing {start} .. {end}{' (dry run)' if dry else ''}")

    tp = TrainingPeaks(cookie)
    tp.login()
    icu = Intervals(api_key, athlete_id)

    wanted = {}
    for w in tp.workouts(start, end):
        if is_unplanned_completed(w):
            continue
        key, event = to_event(w)
        wanted[key] = event
    n_workouts = len(wanted)
    for n in tp.notes(start, end):
        if not n.get("isHidden"):
            key, event = note_to_event(n)
            wanted[key] = event
    n_notes = len(wanted) - n_workouts
    for r in tp.events(start, end):
        if not r.get("isHidden"):
            key, event = race_to_event(r)
            wanted[key] = event
    n_events = len(wanted) - n_workouts - n_notes
    print(f"From TrainingPeaks: {n_workouts} workouts, {n_notes} notes, {n_events} events")

    existing = {}
    for e in icu.events(start, end):
        m = MARKER_RE.search(e.get("description") or "")
        if m:
            existing.setdefault(f"{m.group(1)}:{m.group(2)}", []).append(e)

    created = updated = deleted = 0
    for tp_id, event in sorted(wanted.items(), key=lambda kv: kv[1]["start_date_local"]):
        label = f"{event['start_date_local'][:10]} {event['name']}"
        have = existing.pop(tp_id, [])
        if not have:
            print(f"  + {label}")
            if not dry:
                icu.create(event)
            created += 1
            continue
        first, dupes = have[0], have[1:]
        if differs(first, event):
            print(f"  ~ {label}")
            if not dry:
                icu.update(first["id"], event)
            updated += 1
        for d in dupes:
            print(f"  - duplicate {label}")
            if not dry:
                icu.delete(d["id"])
            deleted += 1

    # Workouts deleted in TrainingPeaks: remove from today onward only, so
    # past days (which may be matched to a real activity) stay as they were.
    for tp_id, events in existing.items():
        for e in events:
            day = (e.get("start_date_local") or "")[:10]
            if day >= today.isoformat():
                print(f"  - {day} {e.get('name')} (gone from TrainingPeaks)")
                if not dry:
                    icu.delete(e["id"])
                deleted += 1

    if not wanted:
        print("Nothing found in TrainingPeaks for this window.")
    else:
        days = sorted(e["start_date_local"][:10] for e in wanted.values())
        print(f"TrainingPeaks items in window: {len(wanted)} ({days[0]} .. {days[-1]})")
    print(f"Done: {created} created, {updated} updated, {deleted} deleted, "
          f"{len(wanted) - created - updated} unchanged.")


if __name__ == "__main__":
    try:
        main()
    except HttpError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
