"""Creates the cloud resources (infrastructure as code). Safe to run more than once.

SNS topic  shop-order-events
  -> SQS shop-email      (dead letters to shop-email-dlq)
  -> SQS shop-ledger     (dead letters to shop-ledger-dlq)
  -> SQS shop-analytics  (dead letters to shop-analytics-dlq)
DynamoDB   shop-ledger, shop-sales, shop-processed
SNS topic  shop-ops-alerts (email subscription for the operations team)
SES        verified sender addresses

Run against the emulator (default) or a real AWS account by setting AWS_ENDPOINT and real credentials.
"""
import json

import config


def setup():
    sns, sqs, ddb, ses = (config.aws(s) for s in ("sns", "sqs", "dynamodb", "ses"))
    topic = sns.create_topic(Name=config.TOPIC)["TopicArn"]
    queues = {}
    for c in config.CONSUMERS:
        dlq = sqs.create_queue(QueueName=config.queue_name(c, dead=True),
                               Attributes={"MessageRetentionPeriod": "1209600"})["QueueUrl"]
        dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        url = sqs.create_queue(QueueName=config.queue_name(c), Attributes={
            "VisibilityTimeout": "10",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn,
                                         "maxReceiveCount": str(config.MAX_RECEIVES)})})["QueueUrl"]
        arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        # only the topic may send to the queue
        sqs.set_queue_attributes(QueueUrl=url, Attributes={"Policy": json.dumps({
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"},
                           "Action": "sqs:SendMessage", "Resource": arn,
                           "Condition": {"ArnEquals": {"aws:SourceArn": topic}}}]})})
        subs = sns.list_subscriptions_by_topic(TopicArn=topic)["Subscriptions"]
        if not any(s["Endpoint"] == arn for s in subs):
            sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=arn, Attributes={"RawMessageDelivery": "true"})
        queues[c] = {"url": url, "dlq": dlq}

    existing = ddb.list_tables()["TableNames"]
    for name, key in [(config.TABLE_LEDGER, "order_id"), (config.TABLE_SALES, "product"),
                      (config.TABLE_DONE, "id")]:
        if name not in existing:
            ddb.create_table(TableName=name, BillingMode="PAY_PER_REQUEST",
                             AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                             KeySchema=[{"AttributeName": key, "KeyType": "HASH"}])
    for addr in (config.SHOP_EMAIL, config.OPS_EMAIL):
        ses.verify_email_identity(EmailAddress=addr)
    alerts = sns.create_topic(Name=config.ALERT_TOPIC)["TopicArn"]
    if not sns.list_subscriptions_by_topic(TopicArn=alerts)["Subscriptions"]:
        sns.subscribe(TopicArn=alerts, Protocol="email", Endpoint=config.OPS_EMAIL)
    return topic, queues


if __name__ == "__main__":
    topic, queues = setup()
    print("topic", topic)
    for c, q in queues.items():
        print(f"{c:10s} {q['url']}  dead letters {q['dlq']}")
