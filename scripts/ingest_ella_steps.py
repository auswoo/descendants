"""Ingest Ella's Apple Health steps/distance from a workflow_dispatch input.

Ella is a steps-only guest (iPhone-only Apple Health, no server API).
Her iPhone Shortcut POSTs to the workflow dispatch API
(/actions/workflows/update-leaderboard.yml/dispatches) with a dedicated
fine-grained PAT (Actions read/write, this repo only -- that endpoint
needs nothing broader) and body:

    {"ref": "main",
     "inputs": {"ella_days": "[{\"date\": \"2026-12-17\", \"steps\": 8432,
                               \"distMi\": 3.91}, ... up to 30 days]"}}

ella_days is a string input holding a JSON array (~1.5KB for 30 days;
the workflow_dispatch input payload limit is 65,535 characters). The
update-leaderboard workflow runs this script only when ella_days is
non-empty, passing it via the ELLA_DAYS_JSON env var (never interpolated
into a shell line), before the board updater. It parses the JSON array,
validates every entry, merges valid days into ella_steps.json at the repo
root ({"days": {"2026-12-17": {"steps": 8432, "distMi": 3.91}}}), prunes
days older than 60 days, and writes the file atomically, sorted by date.

Failure policy: a malformed payload (env var missing/empty, not valid
JSON, not a list, too many entries, or zero valid entries) exits
non-zero with a clear message so nothing bogus commits and the board
update does not run on garbage. Individual invalid entries are skipped
with a warning as long as at least one valid entry remains; the Shortcut
resends the full 30-day window every push, so a skipped day self-heals
on the next push. A corrupt existing ella_steps.json is treated as empty
(the incoming 30-day window rebuilds it) rather than failing.

No token ever appears here: the PAT lives only in Ella's Shortcut and is
checked by GitHub before this workflow is even triggered.
"""

import datetime
import json
import os
import sys
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
STORE_PATH = "ella_steps.json"
GUESTS_PATH = "guests.json"
MAX_ENTRIES = 40
MAX_STEPS = 100000
MAX_DIST_MI = 100.0
EARLIEST_DAYS_AGO = 40   # accept dates from 40 days ago ...
LATEST_DAYS_AHEAD = 1    # ... to tomorrow (timezone slack)
PRUNE_OLDER_THAN_DAYS = 60


def _is_number(v):
    # bool is a subclass of int; True/False are not step counts.
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_entry(entry, today):
    """Return (date_iso, {"steps": int, "distMi": float}) or (None, reason)."""
    if not isinstance(entry, dict):
        return None, "entry is not an object"
    raw_date = entry.get("date")
    if not isinstance(raw_date, str):
        return None, "date missing or not a string"
    try:
        day = datetime.date.fromisoformat(raw_date)
    except ValueError:
        return None, "date %r is not YYYY-MM-DD" % raw_date
    if day.isoformat() != raw_date:
        return None, "date %r is not YYYY-MM-DD" % raw_date
    if day < today - datetime.timedelta(days=EARLIEST_DAYS_AGO):
        return None, "date %s is more than %d days ago" % (raw_date, EARLIEST_DAYS_AGO)
    if day > today + datetime.timedelta(days=LATEST_DAYS_AHEAD):
        return None, "date %s is in the future" % raw_date
    steps = entry.get("steps")
    if not _is_number(steps) or int(steps) != steps:
        return None, "steps %r is not a whole number" % (steps,)
    steps = int(steps)
    if steps < 0 or steps > MAX_STEPS:
        return None, "steps %d outside 0..%d" % (steps, MAX_STEPS)
    dist = entry.get("distMi")
    if dist is None:
        dist = 0.0
    if not _is_number(dist):
        return None, "distMi %r is not a number" % (dist,)
    dist = float(dist)
    if dist < 0 or dist > MAX_DIST_MI:
        return None, "distMi %s outside 0..%s" % (dist, MAX_DIST_MI)
    return raw_date, {"steps": steps, "distMi": round(dist, 2)}


def load_store(path=STORE_PATH):
    """Existing ella_steps.json days dict; missing/corrupt means empty."""
    try:
        with open(path) as f:
            data = json.load(f)
        days = data.get("days") if isinstance(data, dict) else None
        if isinstance(days, dict):
            # Keep only well-shaped rows; anything else is dropped and
            # rebuilt from the incoming window.
            return {d: v for d, v in days.items()
                    if isinstance(d, str) and isinstance(v, dict)
                    and _is_number(v.get("steps"))}
    except (OSError, ValueError):
        pass
    return {}


def merge_days(store, incoming, today):
    """Merge validated incoming days into store, prune old, return sorted."""
    merged = dict(store)
    for date_iso, row in incoming.items():
        old = merged.get(date_iso)
        # Finished days keep the highest value ever pushed: after travel,
        # Apple Health re-buckets steps across timezone day boundaries and
        # a later push would otherwise shrink a Japan-time day (Ella's
        # Dec 21, 2026 fell 35,549 -> 29,254 after returning from Japan).
        if old and date_iso < today.isoformat() and int(old.get("steps") or 0) > row["steps"]:
            continue
        merged[date_iso] = row
    cutoff = today - datetime.timedelta(days=PRUNE_OLDER_THAN_DAYS)
    pruned = {}
    for date_iso in sorted(merged):
        try:
            day = datetime.date.fromisoformat(date_iso)
        except ValueError:
            continue
        if day < cutoff:
            continue
        row = merged[date_iso]
        pruned[date_iso] = {
            "steps": int(row["steps"]),
            "distMi": round(float(row.get("distMi") or 0.0), 2),
        }
    return pruned


def parse_days_json(text):
    """Parse the ella_days input string. Returns (days list, error)."""
    if not isinstance(text, str) or not text.strip():
        return None, "ELLA_DAYS_JSON missing or empty"
    try:
        days = json.loads(text)
    except ValueError as e:
        return None, "ELLA_DAYS_JSON is not valid JSON: %s" % e
    if not isinstance(days, list):
        return None, "ELLA_DAYS_JSON is not a JSON array"
    return days, None


def ingest(days, today, store_path=STORE_PATH):
    """Validate + merge one ella_days array. Returns (ok, message)."""
    if not isinstance(days, list):
        return False, "ella_days is not a list"
    if len(days) > MAX_ENTRIES:
        return False, "ella_days has %d entries (max %d)" % (
            len(days), MAX_ENTRIES)
    if not days:
        # Empty array = Shortcut found no Health samples (e.g.
        # permission not granted yet). No-op success so the rest of
        # the board update still runs instead of failing the run.
        return True, "ella ingest: empty ella_days array, nothing to merge"
    incoming = {}
    skipped = []
    for entry in days:
        date_iso, result = validate_entry(entry, today)
        if date_iso is None:
            skipped.append(result)
        else:
            incoming[date_iso] = result
    for reason in skipped:
        print("ella ingest: skipping invalid entry: %s" % reason,
              file=sys.stderr)
    if not incoming:
        return False, "no valid day entries in payload (%d skipped)" % len(skipped)
    merged = merge_days(load_store(store_path), incoming, today)
    tmp_path = store_path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump({"days": merged}, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, store_path)
    return True, "ella ingest: merged %d day(s), %d skipped, store now %d day(s)" % (
        len(incoming), len(skipped), len(merged))


def ingest_guest(days, today, name):
    """Merge into guests.json keyed by guest name (Ella included)."""
    guests = {}
    try:
        with open(GUESTS_PATH) as f:
            data = json.load(f)
        if isinstance(data, dict):
            guests = {k: v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        pass
    # Seed Ella from the legacy store so her history carries over.
    if "Ella" not in guests:
        legacy = load_store()
        if legacy:
            guests["Ella"] = {"days": legacy}
    store = guests.get(name, {}).get("days", {})
    incoming = {}
    for entry in days:
        date_iso, result = validate_entry(entry, today)
        if date_iso:
            incoming[date_iso] = result
    if days and not incoming:
        return False, "no valid day entries for guest %s" % name
    guests[name] = {"days": merge_days(store, incoming, today)}
    tmp_path = GUESTS_PATH + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(guests, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, GUESTS_PATH)
    return True, "guest ingest: %s merged %d day(s)" % (name, len(incoming))


def main():
    days, error = parse_days_json(os.environ.get("ELLA_DAYS_JSON", ""))
    if error:
        print("ella ingest: %s" % error, file=sys.stderr)
        return 1
    today = datetime.datetime.now(PT).date()
    name = (os.environ.get("GUEST_NAME") or "Ella").strip()[:40] or "Ella"
    ok, message = ingest_guest(days, today, name)
    print(message, file=sys.stderr)
    if not ok:
        return 1
    if name == "Ella":
        ok, message = ingest(days, today)
        print(message, file=sys.stderr)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
