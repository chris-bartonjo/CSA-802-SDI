"""Create a fresh demo database (data/events.db) with made-up users and school events.

Times are set relative to the moment the script runs, so there is always a match in progress, an event that is
about to start (it triggers a reminder) and events later in the week.
Run: python seed.py
"""
import datetime as dt
import json
import os
import random
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).parent
EAT = dt.timezone(dt.timedelta(hours=3))

ORGANIZERS = ["Coach Wafula", "Ms. Njeri"]
STUDENTS = ["Amina Otieno", "Brian Kiprono", "Grace Wanjiru", "Kevin Mutua", "Faith Chebet", "Daniel Ouma",
            "Mercy Akinyi", "Joseph Kamau", "Esther Nyambura", "Collins Barasa", "Ivy Jeptoo", "Samuel Mwangi"]
EXTRA_STUDENTS = 48                                  # more students so the career talk is nearly full


def build(path, at=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    os.environ["EVENTS_DB"] = str(path)
    sys.path.insert(0, str(HERE))
    from server import SCHEMA                        # one schema, defined in the server
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    rng = random.Random(8)
    t0 = (at or dt.datetime.now(EAT)).replace(second=0, microsecond=0)
    iso = lambda d: d.isoformat()
    day = lambda n, h, m=0: (t0 + dt.timedelta(days=n)).replace(hour=h, minute=m)

    for name in ORGANIZERS:
        con.execute("INSERT INTO users (name, role) VALUES (?, 'organizer')", (name,))
    for name in STUDENTS + [f"Student {i:03d}" for i in range(1, EXTRA_STUDENTS + 1)]:
        con.execute("INSERT INTO users (name, role) VALUES (?, 'student')", (name,))
    students = [r[0] for r in con.execute("SELECT id FROM users WHERE role = 'student' ORDER BY id")]
    amina = students[0]

    football = {"kind": "score", "home": "Simba House", "away": "Ndovu House", "home_score": 1, "away_score": 0,
                "period": "1st half", "clock_from": iso(t0 - dt.timedelta(minutes=24)), "base_minute": 0}
    basketball = {"kind": "score", "home": "School", "away": "Riverside High", "home_score": 0, "away_score": 0,
                  "period": "Not started", "clock_from": None, "base_minute": 0}
    events = [
        ("Inter-house Football Final", "Sports", "Main Field", t0 - dt.timedelta(minutes=24),
         t0 + dt.timedelta(minutes=80), "live", None, "Simba House against Ndovu House for the inter-house cup.",
         football),
        ("Science and Innovation Fair", "Academic", "Main Hall", t0 + dt.timedelta(minutes=14),
         t0 + dt.timedelta(hours=3), "scheduled", None, "Form 3 and 4 projects judged by a panel from industry.",
         {"kind": "progress", "stage": "Stands being set up"}),
        ("Career Talk with Alumni", "Career", "Lecture Theatre 2", day(1, 14), day(1, 16), "scheduled", 40,
         "Alumni in engineering, medicine and law share their paths. Seats are limited.", None),
        ("Basketball Friendly", "Sports", "Indoor Court", day(2, 16), day(2, 18), "scheduled", None,
         "Friendly match against Riverside High.", basketball),
        ("Mathematics Contest", "Academic", "Exam Hall", day(3, 9), day(3, 12), "scheduled", None,
         "Three rounds. Calculators are not allowed.", {"kind": "progress", "stage": "Not started"}),
        ("Drama Festival Rehearsal", "Arts", "Auditorium", day(5, 15), day(5, 17), "scheduled", None,
         "Full dress rehearsal for the county drama festival.", None),
        ("Parents Academic Day", "Academic", "Main Hall", day(7, 9), day(7, 13), "scheduled", None,
         "Report forms and meetings with class teachers.", None),
    ]
    for title, cat, venue, start, end, status, cap, desc, live in events:
        con.execute("""INSERT INTO events (title, category, venue, starts_at, ends_at, status, capacity, description,
                                           live, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (title, cat, venue, iso(start), iso(end), status, cap, desc,
                     json.dumps(live) if live else None, iso(t0)))

    def rsvp(eid, uid, response, state=None, ago=0):
        con.execute("INSERT INTO rsvps (event_id, user_id, response, state, at) VALUES (?, ?, ?, ?, ?)",
                    (eid, uid, response, state, t0.timestamp() - ago))

    rsvp(1, amina, "going", "confirmed", 3600)                     # Amina follows the final and the fair
    rsvp(2, amina, "going", "confirmed", 3600)
    for i, uid in enumerate(students[1:31]):
        rsvp(1, uid, rng.choice(["going", "going", "maybe"]), None, 3000 - i)
    for i, uid in enumerate(students[1:20]):
        rsvp(2, uid, "going", "confirmed", 2900 - i)
    for i, uid in enumerate(students[2:41]):                       # 39 of 40 seats taken, Amina not yet
        rsvp(3, uid, "going", "confirmed", 2800 - i)
    con.execute("UPDATE rsvps SET state = 'confirmed' WHERE response = 'going' AND state IS NULL")

    for minute, text in [(1, "Kick off."), (9, "Ndovu hit the post from a corner."),
                         (17, "Goal for Simba House. Header from a free kick.")]:
        con.execute("INSERT INTO commentary (event_id, minute, text, at) VALUES (1, ?, ?, ?)",
                    (minute, text, iso(t0 - dt.timedelta(minutes=24 - minute))))
    con.commit()
    con.close()
    return path


if __name__ == "__main__":
    out = build(Path(os.environ.get("EVENTS_DB", HERE / "data" / "events.db")))
    print("wrote", out)
