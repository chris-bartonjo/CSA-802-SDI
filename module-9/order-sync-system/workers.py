"""Integration workers. Three Lambda-style functions fed from their own SQS queues.

  email      sends the order confirmation through Amazon SES
  ledger     writes the order to the finance team's DynamoDB sheet
  analytics  adds the order to running sales totals per product in DynamoDB

Each handler has the AWS Lambda signature handler(event, context) and takes an SQS batch event. It returns
{"batchItemFailures": [...]}, the partial batch response Lambda uses so that only failed messages are retried.
On AWS each function would be deployed as a Lambda with an SQS trigger. Here a small poller plays the part of
that trigger (the event source mapping) so everything runs on one laptop.

Error handling
  * A failed message is retried with exponential backoff (1, 2 and 4 seconds) by changing its visibility.
  * A permanent error (bad data such as an invalid address) is not retried. The message goes straight to
    the dead-letter queue.
  * After 4 attempts SQS moves it to the dead-letter queue. A monitor sees the new dead letter, publishes an
    alert to an SNS topic that emails the operations team and raises an alert on the dashboard.
  * Every handler is idempotent. A marker per consumer and event is written in DynamoDB, so a message that is
    delivered twice (SQS is at-least-once) changes nothing the second time.
  * Every step is reported to the store's status API with an OAuth 2.0 token (client credentials).
"""
import json
import logging
import random
import threading
import time
from datetime import datetime, timezone

import httpx
from botocore.exceptions import ClientError

import config

logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","worker":"%(threadName)s","msg":"%(message)s"}')
LOG = logging.getLogger("workers")
logging.getLogger("httpx").setLevel(logging.WARNING)
FAULTS = {"email_down": False, "email_fail_rate": 0.0}
POLLERS_PER_QUEUE = 4


# ---------------------------------------------------------------- OAuth 2.0 client and status reports
class StoreClient:
    def __init__(self):
        self.http, self.token, self.expires, self.lock = httpx.Client(timeout=5), None, 0, threading.Lock()

    def _token(self):
        with self.lock:
            if not self.token or time.time() > self.expires - 60:
                secret = config.CLIENTS["sync-workers"][0]
                r = self.http.post(f"{config.STORE_URL}/oauth/token", auth=("sync-workers", secret),
                                   data={"grant_type": "client_credentials", "scope": "status:write ops:read"})
                r.raise_for_status()
                self.token, self.expires = r.json()["access_token"], time.time() + r.json()["expires_in"]
            return self.token

    def call(self, method, path, body=None):
        for _ in range(3):
            try:
                r = self.http.request(method, config.STORE_URL + path, json=body,
                                      headers={"Authorization": f"Bearer {self._token()}"})
                if r.status_code == 401:
                    self.token = None
                    continue
                r.raise_for_status()
                return r.json()
            except httpx.HTTPError as e:
                LOG.warning("store call %s failed: %s", path, e)
                time.sleep(0.5)
        return None


STORE = StoreClient()


def report(order_id, consumer, status, attempt, message, error=None, detail=None):
    STORE.call("POST", "/api/v1/sync-status", {"order_id": order_id, "consumer": consumer, "status": status,
                                                "attempt": attempt, "message": message, "error": error,
                                                "detail": detail, "at": time.time()})


# ---------------------------------------------------------------- idempotency markers
def already_done(ddb, consumer, event_id):
    r = ddb.get_item(TableName=config.TABLE_DONE, Key={"id": {"S": f"{consumer}#{event_id}"}}, ConsistentRead=True)
    return "Item" in r


def mark_done(ddb, consumer, event_id, order_id, **extra):
    item = {"id": {"S": f"{consumer}#{event_id}"}, "order_id": {"S": order_id},
            "at": {"S": datetime.now(timezone.utc).isoformat()}}
    item.update({k: {"S": str(v)} for k, v in extra.items()})
    ddb.put_item(TableName=config.TABLE_DONE, Item=item)


# ---------------------------------------------------------------- business logic, one function per consumer
def send_confirmation(evt):
    o = evt["order"]
    ses, ddb = config.aws("ses"), config.aws("dynamodb")
    if already_done(ddb, "email", evt["event_id"]):
        return "already sent earlier, skipped"
    if FAULTS["email_down"]:
        raise ConnectionError("SES endpoint did not answer (simulated outage)")
    if random.random() < FAULTS["email_fail_rate"]:
        raise TimeoutError("SES call timed out (simulated flaky service)")
    lines = "\n".join(f"  {i['qty']} x {i['name']}  KES {i['qty'] * i['price']:,}" for i in o["items"])
    body = (f"Hello {o['name']},\n\nThank you for your order {o['order_id']}. Your payment of "
            f"KES {o['total_kes']:,} was received.\n\n{lines}\n\nDemo Shop")
    subject = f"Order {o['order_id']} confirmed"
    msg_id = ses.send_email(Source=config.SHOP_EMAIL, Destination={"ToAddresses": [o["email"]]},
                            Message={"Subject": {"Data": subject}, "Body": {"Text": {"Data": body}}})["MessageId"]
    # the marker keeps the SES message id and a copy of the email for the dashboard
    mark_done(ddb, "email", evt["event_id"], o["order_id"], ses_id=msg_id, to=o["email"], subject=subject, body=body)
    return f"confirmation emailed to {o['email']} (SES {msg_id[:10]})"


def write_ledger(evt):
    o, ddb = evt["order"], config.aws("dynamodb")
    # keyed by order id, so writing the same order again leaves one row
    ddb.put_item(TableName=config.TABLE_LEDGER, Item={
        "order_id": {"S": o["order_id"]}, "customer": {"S": o["name"]}, "email": {"S": o["email"]},
        "items": {"S": ", ".join(f"{i['qty']} x {i['name']}" for i in o["items"])},
        "total_kes": {"N": str(o["total_kes"])}, "payment_id": {"S": o["payment_id"]},
        "paid_at": {"S": datetime.fromtimestamp(evt["occurred_at"], timezone.utc).isoformat(timespec="seconds")},
        "synced_at": {"S": datetime.now(timezone.utc).isoformat(timespec="seconds")}})
    return "row written to the ledger table"


def add_to_sales(evt):
    o, ddb = evt["order"], config.aws("dynamodb")
    ops = [{"Put": {"TableName": config.TABLE_DONE, "Item": {"id": {"S": f"analytics#{evt['event_id']}"},
                                                             "order_id": {"S": o["order_id"]}},
                    "ConditionExpression": "attribute_not_exists(id)"}}]
    for i in o["items"]:
        ops.append({"Update": {"TableName": config.TABLE_SALES, "Key": {"product": {"S": i["name"]}},
                               "UpdateExpression": "ADD units :q, revenue_kes :r",
                               "ExpressionAttributeValues": {":q": {"N": str(i["qty"])},
                                                             ":r": {"N": str(i["qty"] * i["price"])}}}})
    try:
        # the marker and the totals change together or not at all
        ddb.transact_write_items(TransactItems=ops)
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException" and \
                "ConditionalCheckFailed" in str(e.response.get("CancellationReasons", e)):
            return "already counted earlier, skipped"
        raise
    return f"sales totals updated for {len(o['items'])} product{'s' if len(o['items']) > 1 else ''}"


# ---------------------------------------------------------------- Lambda-style handlers
PERMANENT = {"InvalidParameterValue", "MessageRejected", "ValidationException"}


def is_permanent(e):
    """Errors that will fail the same way every time (bad data), so retrying cannot help."""
    if isinstance(e, ClientError):
        return e.response["Error"]["Code"] in PERMANENT
    return isinstance(e, (KeyError, TypeError, ValueError))


def park(consumer, body):
    """Send a message straight to the dead-letter queue (used for permanent errors)."""
    sqs = config.aws("sqs")
    sqs.send_message(QueueUrl=sqs.get_queue_url(QueueName=config.queue_name(consumer, dead=True))["QueueUrl"],
                     MessageBody=body)


def process_batch(event, consumer, fn):
    failures = []
    for rec in event["Records"]:
        attempt = int(rec["attributes"]["ApproximateReceiveCount"])
        order_id = "unknown"
        try:
            evt = json.loads(rec["body"])
            order_id = evt["order"]["order_id"]
            result = fn(evt)
            report(order_id, consumer, "done", attempt, f"{result[0].upper()}{result[1:]}.", detail=result)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            if is_permanent(e):
                park(consumer, rec["body"])          # not added to failures, so the poller deletes the original
                report(order_id, consumer, "dead", attempt,
                       f"Attempt {attempt} failed with a permanent error ({err}). Sent to the dead-letter queue "
                       "without retrying.", error=err)
                continue
            failures.append({"itemIdentifier": rec["messageId"]})
            if attempt >= config.MAX_RECEIVES:
                report(order_id, consumer, "dead", attempt,
                       f"Attempt {attempt} failed ({err}). Moved to the dead-letter queue.", error=err)
            else:
                wait = 2 ** (attempt - 1)
                report(order_id, consumer, "retry", attempt,
                       f"Attempt {attempt} failed ({err}). Retrying in {wait} s.", error=err)
    return {"batchItemFailures": failures}


def email_handler(event, context=None):
    return process_batch(event, "email", send_confirmation)


def ledger_handler(event, context=None):
    return process_batch(event, "ledger", write_ledger)


def analytics_handler(event, context=None):
    return process_batch(event, "analytics", add_to_sales)


HANDLERS = {"email": email_handler, "ledger": ledger_handler, "analytics": analytics_handler}


# ---------------------------------------------------------------- local stand-in for the SQS trigger
def poll(consumer):
    sqs = config.aws("sqs")
    url = sqs.get_queue_url(QueueName=config.queue_name(consumer))["QueueUrl"]
    while True:
        try:
            msgs = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1,
                                       AttributeNames=["ApproximateReceiveCount", "SentTimestamp"]).get("Messages", [])
        except Exception as e:
            LOG.warning("receive failed: %s", e)
            time.sleep(1)
            continue
        if not msgs:
            continue
        event = {"Records": [{"messageId": m["MessageId"], "receiptHandle": m["ReceiptHandle"], "body": m["Body"],
                              "attributes": m["Attributes"], "eventSource": "aws:sqs"} for m in msgs]}
        failed = {f["itemIdentifier"] for f in HANDLERS[consumer](event)["batchItemFailures"]}
        for m in msgs:
            if m["MessageId"] not in failed:
                sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
            else:
                attempt = int(m["Attributes"]["ApproximateReceiveCount"])
                wait = 0 if attempt >= config.MAX_RECEIVES else 2 ** (attempt - 1)
                sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"], VisibilityTimeout=wait)


def watch_dead_letters():
    """Alert the operations team when a dead-letter queue grows."""
    sqs, sns = config.aws("sqs"), config.aws("sns")
    topic = sns.create_topic(Name=config.ALERT_TOPIC)["TopicArn"]        # returns the existing topic
    urls = {c: sqs.get_queue_url(QueueName=config.queue_name(c, dead=True))["QueueUrl"] for c in config.CONSUMERS}
    seen = {c: None for c in urls}
    while True:
        for c, url in urls.items():
            a = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"])["Attributes"]
            n = int(a["ApproximateNumberOfMessages"])
            if seen[c] is not None and n > seen[c]:
                text = (f"{n - seen[c]} new message{'s' if n - seen[c] > 1 else ''} in {config.queue_name(c, True)} "
                        f"({n} waiting). Check the {c} service, then replay from the dashboard.")
                try:        # SNS emails the subscribed operations address
                    sns.publish(TopicArn=topic, Subject=f"ALERT dead letters in {c} queue", Message=text)
                except Exception as e:
                    LOG.warning("alert publish failed: %s", e)
                STORE.call("POST", "/api/v1/alerts", {"message": text})
            seen[c] = n
        time.sleep(1)


def watch_faults():
    while True:
        f = STORE.call("GET", "/api/v1/ops/faults")
        if f is not None:
            FAULTS.update(f)
        time.sleep(1)


def main():
    for _ in range(60):          # wait for the store, which creates the queues on start
        try:
            httpx.get(f"{config.STORE_URL}/healthz", timeout=1).raise_for_status()
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    threads = [threading.Thread(target=watch_faults, name="faults", daemon=True),
               threading.Thread(target=watch_dead_letters, name="dlq-monitor", daemon=True)]
    for c in config.CONSUMERS:
        threads += [threading.Thread(target=poll, args=(c,), name=f"{c}-{i}", daemon=True)
                    for i in range(POLLERS_PER_QUEUE)]
    for t in threads:
        t.start()
    LOG.info("workers running")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
