"""Settings shared by every part of the system.

All secrets here are made-up demo values. In a real deployment they come from a secret store
(AWS Secrets Manager or environment variables set by the platform), never from the code.
Every value can be overridden with an environment variable of the same name, which the tests use
to run a second copy of the system on other ports.
"""
import os
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent


def env(name, default):
    return os.environ.get(name, default)


# ports and addresses
AWS_ENDPOINT = env("AWS_ENDPOINT", "http://127.0.0.1:4566")      # moto server (AWS API emulator)
STORE_PORT = int(env("STORE_PORT", "5090"))
GATEWAY_PORT = int(env("GATEWAY_PORT", "5091"))
STORE_URL = env("STORE_URL", f"http://127.0.0.1:{STORE_PORT}")
GATEWAY_URL = env("GATEWAY_URL", f"http://127.0.0.1:{GATEWAY_PORT}")
DATA_DIR = Path(env("DATA_DIR", str(HERE / "data")))

# AWS (emulated). The same names would be created in a real account by cloud_setup.py.
AWS_REGION = env("AWS_REGION", "eu-west-1")
AWS_KEY_ID = env("AWS_ACCESS_KEY_ID", "test")
AWS_SECRET = env("AWS_SECRET_ACCESS_KEY", "test")
PREFIX = env("RESOURCE_PREFIX", "shop")
TOPIC = f"{PREFIX}-order-events"                 # SNS topic the store publishes to
ALERT_TOPIC = f"{PREFIX}-ops-alerts"             # SNS topic for operations alerts (email subscription)
CONSUMERS = ["email", "ledger", "analytics"]     # one SQS queue (and one dead-letter queue) each
MAX_RECEIVES = 4                                 # attempts before a message moves to the dead-letter queue
TABLE_LEDGER = f"{PREFIX}-ledger"                # the finance team's order sheet
TABLE_SALES = f"{PREFIX}-sales"                  # running totals per product
TABLE_DONE = f"{PREFIX}-processed"               # idempotency markers (consumer + event id)
SHOP_EMAIL = "orders@demo-shop.example"
OPS_EMAIL = "ops@demo-shop.example"

# payment gateway sandbox (modeled on Stripe)
GATEWAY_API_KEY = env("GATEWAY_API_KEY", "sk_test_demo_51shop")
WEBHOOK_SECRET = env("WEBHOOK_SECRET", "whsec_demo_shop_signing_secret")

# OAuth 2.0 (client credentials). client id -> (secret, allowed scopes)
TOKEN_KEY = env("TOKEN_KEY", "demo-token-signing-key-change-me-0123456789")
TOKEN_TTL = 900
CLIENTS = {
    "sync-workers": (env("WORKERS_SECRET", "workers-demo-secret"), {"status:write", "ops:read"}),
    "ops-dashboard": (env("DASHBOARD_SECRET", "dashboard-demo-secret"), {"ops:read", "ops:write", "ledger:read"}),
    "finance-report": (env("FINANCE_SECRET", "finance-demo-secret"), {"ledger:read"}),
}


_CLIENTS, _LOCK = {}, threading.Lock()


def aws(service):
    """One shared boto3 client per service (clients are thread-safe, creating them is slow)."""
    with _LOCK:
        if service not in _CLIENTS:
            import boto3
            _CLIENTS[service] = boto3.session.Session().client(
                service, endpoint_url=AWS_ENDPOINT, region_name=AWS_REGION,
                aws_access_key_id=AWS_KEY_ID, aws_secret_access_key=AWS_SECRET)
        return _CLIENTS[service]


def queue_name(consumer, dead=False):
    return f"{PREFIX}-{consumer}{'-dlq' if dead else ''}"
