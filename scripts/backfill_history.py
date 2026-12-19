"""One-off: backfill history.js with Garmin daily data from the
season start (2026-10-26) through 2026-11-19, the days before the
30-day window the archive was seeded from. Garmin only: Whoop users
joined Dec 11 (inside the window) and their refresh tokens must not
be touched by a second updater."""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update_board_data as board

START = datetime.date(2026, 10, 26)
END = datetime.date(2026, 11, 19)


def main():
    dates = [START + datetime.timedelta(days=i)
             for i in range((END - START).days + 1)]
    people = []
    for name, env_var in board.PEOPLE:
        api_key = os.environ.get(env_var)
        if not api_key:
            print("missing secret %s" % env_var, file=sys.stderr)
            return 2
        ok, rows = board.fetch_person(api_key, START.isoformat(), END.isoformat())
        if not ok:
            print("fetch failed for %s, publishing nothing" % name,
                  file=sys.stderr)
            return 1
        person = board.compute_person(name, dates, rows)
        recorded = sum(1 for v in person["steps"] if v is not None)
        print("%s: %d/%d steps days" % (name, recorded, len(dates)),
              file=sys.stderr)
        people.append(person)
    board.archive_history(people, dates)
    return 0


if __name__ == "__main__":
    sys.exit(main())
