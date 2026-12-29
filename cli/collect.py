"""Take one queue or Prometheus reading, then push it to a single BumbleCD service."""

import argparse
import base64
import json
import math
import os
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

if __package__:
    from .bumblecd import Client, NoRedirect, fetch, origin
else:
    from bumblecd import Client, NoRedirect, fetch, origin


def gauge(value):
    reading = float(value)
    if not math.isfinite(reading) or not 0 <= reading <= 1e15:
        raise ValueError("Expected a nonnegative finite reading.")
    return reading


def prometheus(query):
    path = origin(os.environ["PROMETHEUS_URL"]) + "/api/v1/query?" + urlencode({"query": query})
    response = fetch(path, os.getenv("PROMETHEUS_TOKEN"), None)
    data = response["data"]
    if response["status"] == "success" and not response.get("warnings"):
        if data["resultType"] == "scalar":
            return gauge(data["result"][1])
        if data["resultType"] == "vector" and len(data["result"]) == 1:
            return gauge(data["result"][0]["value"][1])
    raise ValueError("Query must return one complete scalar or vector sample.")


def rabbitmq(queue):
    base = origin(os.environ["RABBITMQ_URL"])
    vhost = quote(os.getenv("RABBITMQ_VHOST", "/"), safe="")
    credentials = os.environ["RABBITMQ_USER"] + ":" + os.environ["RABBITMQ_PASSWORD"]
    auth = base64.b64encode(credentials.encode()).decode("ascii")
    request = Request(f"{base}/api/queues/{vhost}/{quote(queue, safe='')}", headers={"Authorization": "Basic " + auth})
    with build_opener(NoRedirect()).open(request, timeout=10) as reply:
        return gauge(json.load(reply)["messages"])


def collect(args):
    if args.metric == "redis":
        from redis import Redis

        with Redis.from_url(os.environ["REDIS_URL"], socket_timeout=5, socket_connect_timeout=5) as redis:
            return gauge(redis.llen(args.source))
    if args.metric == "rabbitmq":
        return rabbitmq(args.source)
    return prometheus(args.source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context")
    parser.add_argument("id", type=int)
    parser.add_argument("metric", choices=["redis", "rabbitmq", "connections", "custom"])
    parser.add_argument("source", help="Queue name, or PromQL for connections and custom")
    args = parser.parse_args()
    try:
        client = Client.from_environment(args.context)
        value = collect(args)
        client.signal(args.id, args.metric, value)
    except Exception as exc:
        # Backend errors can include sensitive URLs. Failure never reports a zero.
        sys.exit(f"Collection or delivery failed ({type(exc).__name__}).")


if __name__ == "__main__":
    main()
