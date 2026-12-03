# Real-Time School Event Management System

A web app for school events (sports, academic events and more) with live updates on every screen.
The server is FastAPI with WebSockets and SQLite. The front end is Vue 3 with Quasar, and the same page works on
laptops and phones.

**Demo video:** [demo/demo.mp4](demo/demo.mp4) (94 seconds, captions, no sound). An organizer laptop and a student
phone side by side.

## Features

- **Live event status.** Score, running match clock and commentary for sports. A current stage for academic events
  such as a contest round. Every change reaches all open screens at once.
- **RSVP.** Going, maybe or can't go. Events can have a seat limit. When an event is full new RSVPs join a waitlist,
  and a seat that is given up passes to the first person waiting, who gets a notification.
- **Notifications.** Goals, half time, start and finish, venue or time changes, cancellations and a reminder
  15 minutes before the start. They go to everyone who is going or might go. They show in the app, are kept in an
  Alerts list and appear as system notifications through the service worker when the app is in the background.
- **Calendar integration.** A month calendar in the app, an `.ics` file for each event and an iCalendar feed
  (`/calendar.ics`, or `/calendar.ics?user_id=N` for one user's events) that Google Calendar, Outlook and Apple
  Calendar can subscribe to.
- **Sync across web and mobile.** Every change gets a sequence number in a change log. A screen that was offline
  reconnects with `?since=<last number>` and receives exactly the changes it missed.

## How it works

```
server.py        REST API, WebSocket hub, change log, reminder job and iCalendar feed
seed.py          fresh demo database with made-up users and events (times relative to now)
static/          index.html (Vue 3 + Quasar), sw.js (service worker), manifest, demo.html (video layout)
test_server.py   10 tests: waitlist, stale edits, notifications, reconnect sync, iCalendar format
load_test.py     WebSocket fan-out to 500 to 4,000 clients and a reconnect sync check
record_demo.cjs  records the demo video headless with Playwright and ffmpeg
output/          load test results
```

Writes go through REST. The server saves the change and appends it to the `changes` table in the same
transaction, then pushes it over the WebSockets with its sequence number. Each event snapshot carries `rev` (the
sequence number of its last change) so a client keeps the newest copy whatever order messages arrive in. Organizer
edits carry a `version`, and an edit based on an old version is refused with HTTP 409 so no update is lost.

## Run

```sh
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python seed.py                         # creates data/events.db
uvicorn server:app --port 5088         # http://127.0.0.1:5088/?user=1 (organizer) or ?user=3 (student)
python -m pytest -q                    # tests
python load_test.py                    # with the server running
```

Users 1 and 2 are organizers and the others are students. There is no password in this demo. A real deployment
would sign users in with the school's identity provider.

The video: `npm i playwright-core`, reseed, restart the server, then `CHROMIUM=/path/to/chromium node record_demo.cjs`.

## Load test (from `output/load_test.txt`)

Server and test clients on one laptop, one uvicorn process, 20 live updates per run.

| Clients | Deliveries | Missed | p50 | p95 | Max |
|---:|---:|---:|---:|---:|---:|
| 500 | 10,000 | 0 | 9 ms | 21 ms | 27 ms |
| 1,000 | 20,000 | 0 | 19 ms | 37 ms | 62 ms |
| 2,000 | 40,000 | 0 | 28 ms | 84 ms | 120 ms |
| 4,000 | 80,000 | 0 | 51 ms | 139 ms | 182 ms |

100 clients dropped while 10 updates were posted. All 100 received exactly those 10 on reconnect.

## Notes

- One server process holds the sockets. More processes need a shared message channel (for example Redis publish
  and subscribe) so a change made on one reaches sockets on all of them.
- System notifications work while the app is open or in a background tab. Alerts to a closed app need a push
  service (Web Push or Firebase Cloud Messaging). The service worker already has the `push` handler for this.
