"""Replay wildfire fixtures through Siddhi."""

import argparse
import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen


def load_events(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def send_event(url, event, timeout):
    body = json.dumps(event).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        response_body = response.read().decode("utf-8")
        return response.status, response_body


def parse_args():
    parser = argparse.ArgumentParser(
        description="Send an ordered JSON/JSONL event stream to Siddhi."
    )
    parser.add_argument("file", type=Path, help="JSON array or JSONL event stream file")
    parser.add_argument(
        "--url",
        default=os.getenv("SIDDHI_URL", "http://localhost:7071/wildfire"),
        help="Siddhi wildfire endpoint (default: %(default)s)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds to wait between events (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP timeout in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print events without sending them",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    events = load_events(args.file)
    total = len(events)
    print(f"Loaded {total} event(s) from {args.file}")

    for index, event in enumerate(events, start=1):
        detection_id = event["event"]["detectionId"]
        if args.dry_run:
            print(f"[{index}/{total}] {detection_id} {json.dumps(event['simulation'])}")
        else:
            status, response = send_event(args.url, event, args.timeout)
            print(f"[{index}/{total}] {detection_id} -> HTTP {status} {response}".rstrip())

        if index < total and args.delay:
            time.sleep(args.delay)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
