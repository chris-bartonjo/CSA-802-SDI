# Real-Time Order Sync with Cloud Integration

An online shop that takes card payments through a payment gateway and syncs every paid order in real time to three
other services through AWS. A confirmation email goes out through Amazon SES. The order is written to a finance
ledger in DynamoDB. Sales totals per product are updated in a second DynamoDB table. A monitoring dashboard shows the
whole flow live and is used to test faults and recover from them.

**Demo video:** [demo/demo.mp4](demo/demo.mp4) (90 seconds, captions, no sound). The shop is on the left and the
monitoring dashboard is on the right.

## How it works

```
Customer --checkout--> Shop (FastAPI) --create payment, API key--> Payment gateway
Customer --card details--> Payment gateway --signed webhook, retried--> Shop
Shop: order + OrderPaid event saved in one transaction (outbox) --> relay --> SNS shop-order-events
SNS --> SQS shop-email     --> email function     --> Amazon SES
    --> SQS shop-ledger    --> ledger function    --> DynamoDB shop-ledger
    --> SQS shop-analytics --> analytics function --> DynamoDB shop-sales
each queue has a dead-letter queue; a monitor alerts through SNS shop-ops-alerts
functions report each step to the shop's status API with an OAuth 2.0 token
```

- **Payment gateway** (`gateway.py`). A sandbox modeled on the Stripe API, so no outside account is needed. It
  checks the secret API key, accepts an `Idempotency-Key`, serves a hosted card page (Stripe's test cards
  4242 4242 4242 4242 and 4000 0000 0000 0002) and sends webhooks signed the same way Stripe signs them. A failed
  delivery is retried after 1, 2, 4, 8 and 16 seconds.
- **Shop** (`store.py`). Creates the payment, verifies the webhook signature with Stripe's own Python library,
  ignores repeated events and saves the paid order and its event in one SQLite transaction. A relay publishes the
  event to SNS and retries with backoff if AWS cannot be reached. It also issues OAuth 2.0 tokens (client
  credentials) and checks scopes on the worker, dashboard and finance APIs.
- **Functions** (`workers.py`). Three handlers with the AWS Lambda signature `handler(event, context)`. Each takes an
  SQS batch and returns `batchItemFailures` so only failed messages are retried. On AWS they would be Lambda
  functions with SQS triggers. Here a small poller plays the part of the trigger.
- **Cloud resources** (`cloud_setup.py`). Creates the topics, queues, dead-letter queues, queue policies, tables and
  SES identities. It runs against [moto](https://github.com/getmoto/moto), an emulator of the AWS APIs, by default.
  The same boto3 calls work against a real AWS account when `AWS_ENDPOINT` and real credentials are set.

## Error handling

| Problem | What happens |
|---|---|
| Webhook endpoint down | The gateway retries with growing gaps |
| Same webhook sent twice | The event id is stored, the repeat is ignored |
| Forged or old webhook | Refused (HMAC-SHA256 signature, 5 minute tolerance) |
| AWS unreachable when publishing | The event waits in the outbox and is published later |
| A function fails | Retried after 1, 2 and 4 seconds by changing the message visibility |
| Still failing after 4 attempts | SQS moves it to the dead-letter queue, an alert goes out, the dashboard replays it |
| Bad data (permanent error) | Sent straight to the dead-letter queue without retrying |
| SQS delivers a message twice | Each function is idempotent (marker per consumer and event in DynamoDB) |

## Run

```sh
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python start.py --fresh          # AWS emulator, gateway, shop and workers
```

Open http://127.0.0.1:5090/ for the shop and http://127.0.0.1:5090/dashboard for the dashboard (client id
`ops-dashboard`, secret `dashboard-demo-secret`). All keys and secrets in `config.py` are made-up demo values.

```sh
python -m pytest -q              # 11 end-to-end tests (start their own copy on other ports)
python load_test.py              # with a fresh system running
```

The video: `npm i playwright-core`, start the system fresh, then `CHROMIUM=/path/to/chromium node record_demo.cjs`.

## Load test (from `output/load_test.txt`)

One laptop, AWS emulator, four pollers per queue.

| Run | Orders | Retries | Dead letters | p50 | p95 | Each order synced once |
|---|---:|---:|---:|---:|---:|---|
| Steady, 10 orders a second | 300 | 0 | 0 | 11 ms | 18 ms | yes |
| Burst of 500 in 3.1 s | 500 | 0 | 0 | 2,527 ms | 6,211 ms | yes |
| Steady, email fails 30% of calls | 300 | 104 | 2 (replayed) | 19 ms | 1,038 ms | yes |

Latency is from the payment webhook reaching the shop to each sync finishing. In the burst the queues build up and
are cleared in 13.1 seconds. "Synced once" means one ledger row per order, SES's own sent count equal to the number of
orders and one email marker per order.

## Files

```
config.py        settings, demo secrets, OAuth clients
cloud_setup.py   SNS, SQS with dead-letter queues, DynamoDB, SES (infrastructure as code)
gateway.py       payment gateway sandbox
store.py         shop API, webhook, outbox relay, OAuth 2.0, monitoring API
workers.py       Lambda-style functions, poller, dead-letter monitor
start.py         starts everything
static/          shop.html, dashboard.html, checkout.html (Vue 3 + Quasar, local copies in vendor/)
test_system.py   11 end-to-end tests
load_test.py     steady, burst and flaky load tests
record_demo.cjs  records the demo video headless with Playwright and ffmpeg
```
