"""Tests for the event server. Run: python -m pytest -q"""
import os
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp()) / "test.db"
os.environ["EVENTS_DB"] = str(TMP)

import seed  # noqa: E402

seed.build(TMP)

from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402

ORGANIZER, AMINA, BRIAN = 1, 3, 4


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as c:
        yield c


def test_rsvp_fills_last_seat_then_waitlists(client):
    e = client.get("/api/events/3").json()["event"]
    assert (e["going"], e["capacity"]) == (39, 40)
    r = client.post("/api/events/3/rsvp", json={"user_id": AMINA, "response": "going"}).json()
    assert r["state"] == "confirmed" and r["event"]["going"] == 40
    r = client.post("/api/events/3/rsvp", json={"user_id": BRIAN, "response": "going"}).json()
    assert r["state"] == "waitlisted" and r["event"]["waitlisted"] == 1


def test_cancelled_seat_goes_to_first_on_waitlist(client):
    r = client.post("/api/events/3/rsvp", json={"user_id": AMINA, "response": "not_going"}).json()
    assert r["event"]["going"] == 40 and r["event"]["waitlisted"] == 0
    assert client.get(f"/api/rsvps?user_id={BRIAN}").json()["3"] == {"response": "going", "state": "confirmed"}
    titles = [n["title"] for n in client.get(f"/api/notifications?user_id={BRIAN}").json()["items"]]
    assert "You have a seat" in titles


def test_stale_edit_is_rejected(client):
    e = client.get("/api/events/2").json()["event"]
    ok = client.patch("/api/events/2", json={"user_id": ORGANIZER, "version": e["version"], "venue": "Library"})
    assert ok.status_code == 200 and ok.json()["event"]["version"] == e["version"] + 1
    stale = client.patch("/api/events/2", json={"user_id": ORGANIZER, "version": e["version"], "venue": "Field"})
    assert stale.status_code == 409 and stale.json()["detail"]["event"]["venue"] == "Library"


def test_followers_are_notified_of_changes(client):
    items = client.get(f"/api/notifications?user_id={AMINA}").json()["items"]
    assert any("Venue moved from Main Hall to Library" in n["body"] for n in items)


def test_students_cannot_edit(client):
    r = client.patch("/api/events/2", json={"user_id": AMINA, "version": 1, "venue": "Anywhere"})
    assert r.status_code == 403


def test_reconnect_receives_exactly_the_missed_changes(client):
    since = client.get("/api/stats").json()["last_seq"]
    for team in ("home", "away", "away"):
        client.post("/api/events/1/live", json={"user_id": ORGANIZER, "action": "score", "team": team})
    with client.websocket_connect(f"/ws?user_id={AMINA}&since={since}") as ws:
        msg = ws.receive_json()
    assert msg["type"] == "sync"
    assert [c["seq"] for c in msg["changes"]] == [since + 1, since + 2, since + 3]
    last = msg["changes"][-1]["event"]["live"]
    assert (last["home_score"], last["away_score"]) == (2, 2)          # seeded 1-0, then 1 home and 2 away goals


def test_live_change_is_pushed_to_open_sockets(client):
    with client.websocket_connect(f"/ws?user_id={AMINA}") as ws:
        assert ws.receive_json()["type"] == "hello"
        client.post("/api/events/1/live", json={"user_id": ORGANIZER, "action": "comment", "text": "Corner kick."})
        msg = ws.receive_json()
        assert msg["type"] == "change" and msg["commentary"]["text"] == "Corner kick."
        assert msg["event"]["rev"] == msg["seq"]


def test_goal_notifies_followers(client):
    with client.websocket_connect(f"/ws?user_id={AMINA}") as ws:
        ws.receive_json()
        client.post("/api/events/1/live", json={"user_id": ORGANIZER, "action": "score", "team": "home"})
        kinds = {ws.receive_json()["type"] for _ in range(2)}
    assert kinds == {"change", "notification"}


def test_calendar_feed_is_valid_icalendar(client):
    r = client.get(f"/calendar.ics?user_id={AMINA}")
    assert r.headers["content-type"].startswith("text/calendar")
    body = r.text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert body.count("BEGIN:VEVENT") == 2                              # the final and the fair
    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    assert "LOCATION:Library" in body


def test_too_far_behind_asks_for_a_full_reload(client, monkeypatch):
    monkeypatch.setattr(server, "REPLAY_LIMIT", 2)
    with client.websocket_connect(f"/ws?user_id={AMINA}&since=0") as ws:
        assert ws.receive_json()["type"] == "resync"
