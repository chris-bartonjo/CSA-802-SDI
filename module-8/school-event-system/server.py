"""Real-time school event server (FastAPI, WebSockets and SQLite).

REST calls change the data. Every change is written to a change log (table `changes`) in the same transaction and
then pushed to every connected screen over a WebSocket with its sequence number. A screen that was offline
reconnects with ?since=<last sequence number> and receives exactly the changes it missed, so web and mobile clients
stay in sync. Notifications are stored per user and pushed to that user's open screens.

Run:  python seed.py  then  uvicorn server:app --port 5088
"""
import asyncio
import datetime as dt
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

HERE = Path(__file__).parent
DB_PATH = Path(os.environ.get("EVENTS_DB", HERE / "data" / "events.db"))
EAT = dt.timezone(dt.timedelta(hours=3))            # East Africa Time
REMINDER_MINUTES = int(os.environ.get("REMINDER_MINUTES", "15"))
REMINDER_CHECK_SECONDS = 10
REPLAY_LIMIT = 1000                                 # a client further behind than this reloads everything
SEND_TIMEOUT = 2.0                                  # a socket that cannot take a message in time is dropped

STATUSES = {"scheduled", "live", "finished", "postponed", "canceled"}
RESPONSES = {"going", "maybe", "not_going"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('student', 'organizer')));
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, venue TEXT NOT NULL,
  starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'scheduled',
  capacity INTEGER, description TEXT NOT NULL DEFAULT '', live TEXT,
  version INTEGER NOT NULL DEFAULT 1,   -- bumped by organizer edits, used to stop lost updates
  rev INTEGER NOT NULL DEFAULT 0,       -- sequence number of the last change to this event
  reminder_sent INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rsvps (
  event_id INTEGER NOT NULL REFERENCES events(id), user_id INTEGER NOT NULL REFERENCES users(id),
  response TEXT NOT NULL, state TEXT, at REAL NOT NULL, PRIMARY KEY (event_id, user_id));
CREATE TABLE IF NOT EXISTS commentary (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), minute INTEGER, text TEXT NOT NULL,
  at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS changes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER, kind TEXT NOT NULL, data TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), event_id INTEGER, title TEXT NOT NULL,
  body TEXT NOT NULL, at TEXT NOT NULL, read INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS rsvps_user ON rsvps(user_id);
CREATE INDEX IF NOT EXISTS notes_user ON notifications(user_id, id);
"""


def now():
    return dt.datetime.now(EAT).replace(microsecond=0)


def nice_time(value):
    t = dt.datetime.fromisoformat(value).astimezone(EAT)
    return t.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


# ------------------------------------------------------------------ storage
class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield self.con
            self.con.execute("COMMIT")
        except BaseException:
            self.con.execute("ROLLBACK")
            raise

    def last_seq(self):
        return self.con.execute("SELECT COALESCE(MAX(seq), 0) FROM changes").fetchone()[0]


def event_row(con, eid):
    r = con.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
    if not r:
        raise HTTPException(404, "event not found")
    e = dict(r)
    e.pop("reminder_sent")
    e["live"] = json.loads(e["live"]) if e["live"] else None
    c = con.execute("""SELECT SUM(response = 'going' AND state = 'confirmed'), SUM(state = 'waitlisted'),
                              SUM(response = 'maybe') FROM rsvps WHERE event_id = ?""", (eid,)).fetchone()
    e["going"], e["waitlisted"], e["maybe"] = c[0] or 0, c[1] or 0, c[2] or 0
    return e


def log_change(con, eid, kind, extra=None):
    """Append to the change log. The event snapshot carries rev = this sequence number."""
    seq = con.execute("INSERT INTO changes (event_id, kind, data, at) VALUES (?, ?, '{}', ?)",
                      (eid, kind, now().isoformat())).lastrowid
    con.execute("UPDATE events SET rev = ? WHERE id = ?", (seq, eid))
    data = {"event": event_row(con, eid), **(extra or {})}
    con.execute("UPDATE changes SET data = ? WHERE seq = ?", (json.dumps(data), seq))
    return {"type": "change", "seq": seq, "kind": kind, **data}


def followers(con, eid, exclude=None):
    rows = con.execute("SELECT user_id FROM rsvps WHERE event_id = ? AND response IN ('going', 'maybe')", (eid,))
    return [r[0] for r in rows if r[0] != exclude]


def notify(con, user_ids, eid, title, body):
    out = []
    for uid in sorted(set(user_ids)):
        at = now().isoformat()
        nid = con.execute("INSERT INTO notifications (user_id, event_id, title, body, at) VALUES (?, ?, ?, ?, ?)",
                          (uid, eid, title, body, at)).lastrowid
        out.append((uid, {"type": "notification", "id": nid, "event_id": eid, "title": title, "body": body, "at": at}))
    return out


def require_organizer(con, uid):
    r = con.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
    if not r or r[0] != "organizer":
        raise HTTPException(403, "only organizers can do this")


# ------------------------------------------------------------------ WebSocket hub
class Hub:
    """Keeps the open sockets of this server process and fans messages out to them."""

    def __init__(self):
        self.sockets = {}                        # WebSocket -> user id

    async def _send(self, ws, text):
        try:
            await asyncio.wait_for(ws.send_text(text), SEND_TIMEOUT)
        except Exception:                        # closed or too slow; the client will reconnect and catch up
            self.sockets.pop(ws, None)

    async def broadcast(self, msg):
        msg["sent_at"] = time.time()
        text = json.dumps(msg)
        await asyncio.gather(*(self._send(ws, text) for ws in list(self.sockets)))

    async def to_user(self, uid, msg):
        msg["sent_at"] = time.time()
        text = json.dumps(msg)
        await asyncio.gather(*(self._send(ws, text) for ws, u in list(self.sockets.items()) if u == uid))


store = Store(DB_PATH)
hub = Hub()


async def publish(changes=(), notes=(), personal=()):
    for c in changes:
        await hub.broadcast(c)
    for uid, msg in list(notes) + list(personal):
        await hub.to_user(uid, msg)


# ------------------------------------------------------------------ reminders
async def send_reminders():
    t = now()
    changes, notes = [], []
    with store.tx() as con:
        for r in con.execute("SELECT id, title, venue, starts_at FROM events "
                             "WHERE status = 'scheduled' AND reminder_sent = 0").fetchall():
            minutes = (dt.datetime.fromisoformat(r["starts_at"]) - t).total_seconds() / 60
            if 0 < minutes <= REMINDER_MINUTES:
                con.execute("UPDATE events SET reminder_sent = 1 WHERE id = ?", (r["id"],))
                notes += notify(con, followers(con, r["id"]), r["id"], "Starting soon",
                                f"{r['title']} starts in {round(minutes)} minutes at {r['venue']}.")
    await publish(changes, notes)


async def reminder_loop():
    while True:
        await asyncio.sleep(REMINDER_CHECK_SECONDS)
        try:
            await send_reminders()
        except Exception as exc:                  # keep the loop alive
            print("reminder check failed:", exc)


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(reminder_loop())
    yield
    task.cancel()


# All handlers are async and no transaction awaits anything, so database work runs one step at a time on the
# event loop and the single SQLite connection is never shared between threads.
app = FastAPI(title="School Event Management", lifespan=lifespan)


# ------------------------------------------------------------------ request bodies
class EventIn(BaseModel):
    user_id: int
    title: str
    category: str
    venue: str
    starts_at: str
    ends_at: str
    capacity: int | None = None
    description: str = ""
    home: str | None = None          # sports events with a score
    away: str | None = None


class EventPatch(BaseModel):
    user_id: int
    version: int
    title: str | None = None
    venue: str | None = None
    starts_at: str | None = None
    ends_at: str | None = None
    capacity: int | None = None
    description: str | None = None
    status: str | None = None


class RsvpIn(BaseModel):
    user_id: int
    response: str


class LiveIn(BaseModel):
    user_id: int
    action: str                      # start | score | period | stage | comment | finish
    team: str | None = None          # home | away
    points: int = 1
    period: str | None = None
    stage: str | None = None
    text: str | None = None


class ReadIn(BaseModel):
    user_id: int


def check_time(value):
    try:
        t = dt.datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, f"not an ISO date and time: {value}")
    return (t if t.tzinfo else t.replace(tzinfo=EAT)).astimezone(EAT).isoformat()


# ------------------------------------------------------------------ REST API
@app.get("/api/users")
async def users():
    return [dict(r) for r in store.con.execute("SELECT id, name, role FROM users ORDER BY role DESC, id")]


@app.get("/api/events")
async def list_events():
    with store.tx() as con:
        ids = [r[0] for r in con.execute("SELECT id FROM events ORDER BY starts_at")]
        return {"events": [event_row(con, i) for i in ids], "last_seq": store.last_seq()}


@app.get("/api/events/{eid}")
async def get_event(eid: int):
    with store.tx() as con:
        rows = con.execute("SELECT * FROM commentary WHERE event_id = ? ORDER BY id DESC LIMIT 50", (eid,))
        return {"event": event_row(con, eid), "commentary": [dict(r) for r in rows]}


@app.post("/api/events", status_code=201)
async def create_event(body: EventIn):
    with store.tx() as con:
        require_organizer(con, body.user_id)
        live = None
        if body.home and body.away:
            live = {"kind": "score", "home": body.home, "away": body.away, "home_score": 0, "away_score": 0,
                    "period": "Not started", "clock_from": None, "base_minute": 0}
        eid = con.execute("""INSERT INTO events (title, category, venue, starts_at, ends_at, capacity, description,
                                                 live, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                          (body.title, body.category, body.venue, check_time(body.starts_at), check_time(body.ends_at),
                           body.capacity, body.description, json.dumps(live) if live else None,
                           now().isoformat())).lastrowid
        change = log_change(con, eid, "created")
    await publish([change])
    return {"event": change["event"]}


def describe_update(old, fields):
    parts = []
    if "status" in fields and fields["status"] in ("canceled", "postponed"):
        parts.append(f"This event has been {fields['status']}.")
    if "starts_at" in fields:
        parts.append(f"New time {nice_time(fields['starts_at'])}.")
    if "venue" in fields:
        parts.append(f"Venue moved from {old['venue']} to {fields['venue']}.")
    if "title" in fields:
        parts.append(f"Renamed to {fields['title']}.")
    return " ".join(parts)


@app.patch("/api/events/{eid}")
async def update_event(eid: int, body: EventPatch):
    with store.tx() as con:
        require_organizer(con, body.user_id)
        old = event_row(con, eid)
        if body.version != old["version"]:
            raise HTTPException(409, {"message": "This event was changed by someone else. Check the latest "
                                                 "version and save again.", "event": old})
        fields = {k: v for k, v in body.model_dump(exclude={"user_id", "version"}).items()
                  if v is not None and v != old.get(k)}
        for k in ("starts_at", "ends_at"):
            if k in fields:
                fields[k] = check_time(fields[k])
        if "status" in fields and fields["status"] not in STATUSES:
            raise HTTPException(422, f"status must be one of {sorted(STATUSES)}")
        if not fields:
            return {"event": old}
        sets = ", ".join(f"{k} = ?" for k in fields)
        extra = ", reminder_sent = 0" if "starts_at" in fields else ""
        con.execute(f"UPDATE events SET {sets}, version = version + 1, updated_at = ?{extra} WHERE id = ?",
                    (*fields.values(), now().isoformat(), eid))
        change = log_change(con, eid, "updated", {"fields": sorted(fields)})
        message = describe_update(old, fields)
        notes = notify(con, followers(con, eid), eid, f"{old['title']} updated", message) if message else []
    await publish([change], notes)
    return {"event": change["event"]}


@app.get("/api/rsvps")
async def my_rsvps(user_id: int):
    rows = store.con.execute("SELECT event_id, response, state FROM rsvps WHERE user_id = ?", (user_id,))
    return {str(r["event_id"]): {"response": r["response"], "state": r["state"]} for r in rows}


@app.post("/api/events/{eid}/rsvp")
async def rsvp(eid: int, body: RsvpIn):
    if body.response not in RESPONSES:
        raise HTTPException(422, f"response must be one of {sorted(RESPONSES)}")
    notes, personal = [], []
    with store.tx() as con:
        if not con.execute("SELECT 1 FROM users WHERE id = ?", (body.user_id,)).fetchone():
            raise HTTPException(404, "user not found")
        e = event_row(con, eid)
        if e["status"] in ("canceled", "finished"):
            raise HTTPException(409, "RSVP is closed for this event")
        prev = con.execute("SELECT response, state FROM rsvps WHERE event_id = ? AND user_id = ?",
                           (eid, body.user_id)).fetchone()
        state = None
        if body.response == "going":
            if prev and prev["response"] == "going":
                state = prev["state"]
            else:
                full = e["capacity"] is not None and e["going"] >= e["capacity"]
                state = "waitlisted" if full else "confirmed"
        if prev and prev["response"] == body.response:
            return {"response": body.response, "state": state, "event": e}
        con.execute("""INSERT INTO rsvps (event_id, user_id, response, state, at) VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (event_id, user_id) DO UPDATE SET response = excluded.response,
                       state = excluded.state, at = excluded.at""",
                    (eid, body.user_id, body.response, state, time.time()))
        # a confirmed seat was given up: the first person on the waitlist gets it
        if prev and prev["state"] == "confirmed" and body.response != "going":
            nxt = con.execute("SELECT user_id FROM rsvps WHERE event_id = ? AND state = 'waitlisted' "
                              "ORDER BY at, user_id LIMIT 1", (eid,)).fetchone()
            if nxt:
                con.execute("UPDATE rsvps SET state = 'confirmed' WHERE event_id = ? AND user_id = ?", (eid, nxt[0]))
                notes += notify(con, [nxt[0]], eid, "You have a seat",
                                f"A seat opened up for {e['title']}. You are now confirmed.")
                personal.append((nxt[0], {"type": "my_rsvp", "event_id": eid, "response": "going",
                                          "state": "confirmed"}))
        change = log_change(con, eid, "rsvp")
    personal.append((body.user_id, {"type": "my_rsvp", "event_id": eid, "response": body.response, "state": state}))
    await publish([change], notes, personal)
    return {"response": body.response, "state": state, "event": change["event"]}


def clock_minute(live, t):
    if not live.get("clock_from"):
        return live.get("base_minute", 0)
    run = (t - dt.datetime.fromisoformat(live["clock_from"])).total_seconds() // 60
    return int(live.get("base_minute", 0) + run + 1)


@app.post("/api/events/{eid}/live")
async def live_update(eid: int, body: LiveIn):
    t = now()
    with store.tx() as con:
        require_organizer(con, body.user_id)
        e = event_row(con, eid)
        live, status = e["live"] or {"kind": "progress", "stage": ""}, e["status"]
        scored = live.get("kind") == "score"
        note, text = None, body.text
        score_line = lambda: f"{live['home']} {live['home_score']} - {live['away_score']} {live['away']}"
        if body.action == "start":
            status = "live"
            if scored:
                live.update(period="1st half", clock_from=t.isoformat(), base_minute=0)
            note = ("Live now", f"{e['title']} has started.")
            text = text or "Kick off." if scored else text
        elif body.action == "score" and scored:
            if body.team not in ("home", "away"):
                raise HTTPException(422, "team must be home or away")
            live[f"{body.team}_score"] += body.points
            if body.points == 1:              # football style: every goal is news
                note = ("Goal!", score_line())
                text = text or f"Goal for {live[body.team]}."
        elif body.action == "period" and scored:
            live["period"] = body.period or "Half time"
            if live["period"] == "Half time":
                live.update(clock_from=None, base_minute=45)
                note = ("Half time", score_line())
            elif live["period"] == "2nd half":
                live.update(clock_from=t.isoformat(), base_minute=45)
            text = text or f"{live['period']}."
        elif body.action == "stage":
            live["stage"] = body.stage or ""
            note = (e["title"], live["stage"])
        elif body.action == "finish":
            status = "finished"
            if scored:
                live.update(period="Full time", clock_from=None, base_minute=90)
                note = ("Full time", score_line())
            else:
                note = ("Finished", f"{e['title']} has ended.")
        elif body.action != "comment":
            raise HTTPException(422, f"unknown action {body.action}")
        con.execute("UPDATE events SET live = ?, status = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(live), status, t.isoformat(), eid))
        extra = {}
        if text:
            minute = clock_minute(live, t) if scored else None
            cid = con.execute("INSERT INTO commentary (event_id, minute, text, at) VALUES (?, ?, ?, ?)",
                              (eid, minute, text, t.isoformat())).lastrowid
            extra["commentary"] = {"id": cid, "event_id": eid, "minute": minute, "text": text, "at": t.isoformat()}
        change = log_change(con, eid, "live", extra)
        notes = notify(con, followers(con, eid, exclude=body.user_id), eid, *note) if note else []
    await publish([change], notes)
    return {"event": change["event"]}


@app.get("/api/notifications")
async def notifications(user_id: int):
    rows = store.con.execute("SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user_id,))
    unread = store.con.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read = 0",
                               (user_id,)).fetchone()[0]
    return {"items": [dict(r) for r in rows], "unread": unread}


@app.post("/api/notifications/read")
async def mark_read(body: ReadIn):
    with store.tx() as con:
        con.execute("UPDATE notifications SET read = 1 WHERE user_id = ?", (body.user_id,))
    return {"unread": 0}


@app.get("/api/stats")
async def stats():
    return {"clients": len(hub.sockets), "last_seq": store.last_seq()}


# ------------------------------------------------------------------ calendar integration (iCalendar, RFC 5545)
def _ics_text(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _ics_time(s):
    return dt.datetime.fromisoformat(s).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _fold(line):
    out, b = [], line.encode()
    while len(b) > 75:
        cut = 75 if not out else 74
        while (b[cut] & 0xC0) == 0x80:           # do not split a UTF-8 character
            cut -= 1
        out.append(b[:cut].decode())
        b = b[cut:]
    out.append(b.decode())
    return "\r\n ".join(out)


def ics(events, name):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//School Events//Real-time event system//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{_ics_text(name)}",
             "REFRESH-INTERVAL;VALUE=DURATION:PT15M", "X-PUBLISHED-TTL:PT15M"]
    for e in events:
        lines += ["BEGIN:VEVENT", f"UID:event-{e['id']}@school-events", f"DTSTAMP:{_ics_time(e['updated_at'])}",
                  f"SEQUENCE:{e['version']}", f"DTSTART:{_ics_time(e['starts_at'])}",
                  f"DTEND:{_ics_time(e['ends_at'])}", f"SUMMARY:{_ics_text(e['title'])}",
                  f"LOCATION:{_ics_text(e['venue'])}", f"DESCRIPTION:{_ics_text(e['description'])}",
                  f"CATEGORIES:{_ics_text(e['category'])}",
                  f"STATUS:{'CANCELLED' if e['status'] == 'canceled' else 'CONFIRMED'}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"


ICS_TYPE = "text/calendar; charset=utf-8"


@app.get("/calendar.ics")
async def calendar_feed(user_id: int | None = None):
    """Subscribe from Google Calendar or Outlook. With user_id only the events that user is going to or might go to."""
    with store.tx() as con:
        if user_id:
            ids = [r[0] for r in con.execute("""SELECT e.id FROM events e JOIN rsvps r ON r.event_id = e.id
                     WHERE r.user_id = ? AND r.response IN ('going', 'maybe') ORDER BY e.starts_at""", (user_id,))]
        else:
            ids = [r[0] for r in con.execute("SELECT id FROM events ORDER BY starts_at")]
        events = [event_row(con, i) for i in ids]
    return Response(ics(events, "My school events" if user_id else "School events"), media_type=ICS_TYPE)


@app.get("/api/events/{eid}/calendar.ics")
async def event_ics(eid: int):
    with store.tx() as con:
        e = event_row(con, eid)
    return Response(ics([e], e["title"]), media_type=ICS_TYPE,
                    headers={"Content-Disposition": f'attachment; filename="event-{eid}.ics"'})


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, user_id: int, since: int | None = None):
    await ws.accept()
    hub.sockets[ws] = user_id                     # registered first, so no change can fall in a gap
    try:
        last = store.last_seq()
        if since is None:
            await ws.send_text(json.dumps({"type": "hello", "last_seq": last}))
        elif last - since > REPLAY_LIMIT:
            await ws.send_text(json.dumps({"type": "resync", "last_seq": last}))
        else:
            rows = store.con.execute("SELECT seq, kind, data FROM changes WHERE seq > ? ORDER BY seq", (since,))
            missed = [{"type": "change", "seq": s, "kind": k, **json.loads(d)} for s, k, d in rows]
            await ws.send_text(json.dumps({"type": "sync", "changes": missed, "last_seq": last}))
        while True:
            if await ws.receive_text() == "ping":
                await ws.send_text('{"type": "pong"}')
    except WebSocketDisconnect:
        pass
    finally:
        hub.sockets.pop(ws, None)


app.mount("/", StaticFiles(directory=HERE / "static", html=True), name="static")
