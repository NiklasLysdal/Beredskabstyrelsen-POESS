from flask import Flask, request, jsonify
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import threading
import xml.etree.ElementTree as ET

app = Flask(__name__)

LOG_DIR = Path(os.getenv("LOG_DIR", "/logs"))
XES_DIR = Path(os.getenv("XES_DIR", "/XES"))
LOG_DIR.mkdir(parents=True, exist_ok=True)
XES_DIR.mkdir(parents=True, exist_ok=True)

RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
EVENT_STORE = LOG_DIR / f"{RUN_ID}_events.json"
XES_FILE = XES_DIR / f"{RUN_ID}_process_log.xes"
COMPLIANCE_XES_FILE = XES_DIR / f"{RUN_ID}_compliance.xes"
STORE_LOCK = threading.Lock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_event_payload(data):
    # Both Siddhi and the workers send the payload field as JSON text.
    payload_data = json.loads(data["payload"])

    case_id = data["case_id"] or payload_data["event"]["detectionId"]

    normalized = {
        "case_id": str(case_id),
        "order_id": data["order_id"],
        "event": data["event"],
        "timestamp": data["timestamp"] or utc_now_iso(),
        "role": data["role"],
        "error": data.get("error", ""),
        "payload": payload_data,
    }
    for key in ("process_activity", "event_id"):
        if key in data:
            normalized[key] = data[key]
    return normalized


def write_json_store(events):
    temporary = EVENT_STORE.with_suffix(".json.tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2)
    temporary.replace(EVENT_STORE)


def build_xes(events, path=None, compliance_only=False):
    root = ET.Element(
        "log",
        {
            "xes.version": "1.0",
            "xes.features": "nested-attributes",
            "openxes.version": "1.0RC7",
        },
    )

    ET.SubElement(
        root,
        "extension",
        {
            "name": "concept",
            "prefix": "concept",
            "uri": "http://www.xes-standard.org/concept.xesext",
        },
    )
    ET.SubElement(
        root,
        "extension",
        {
            "name": "time",
            "prefix": "time",
            "uri": "http://www.xes-standard.org/time.xesext",
        },
    )
    ET.SubElement(
        root,
        "extension",
        {
            "name": "org",
            "prefix": "org",
            "uri": "http://www.xes-standard.org/org.xesext",
        },
    )

    global_trace = ET.SubElement(root, "global", {"scope": "trace"})
    ET.SubElement(global_trace, "string", {"key": "concept:name", "value": "name"})

    global_event = ET.SubElement(root, "global", {"scope": "event"})
    ET.SubElement(global_event, "string", {"key": "concept:name", "value": "name"})
    ET.SubElement(global_event, "date", {"key": "time:timestamp", "value": "2024-01-01T00:00:00.000+00:00"})
    if not compliance_only:
        ET.SubElement(global_event, "string", {"key": "org:resource", "value": "resource"})
    ET.SubElement(global_event, "string", {"key": "role", "value": "System"})

    ET.SubElement(root, "classifier", {"name": "Event Name", "keys": "concept:name"})

    grouped = {}
    for event in events:
        if compliance_only and (not event.get("process_activity") or event.get("error")):
            continue
        case_id = event["case_id"]
        grouped.setdefault(case_id, []).append(event)

    for case_id, case_events in grouped.items():
        trace = ET.SubElement(root, "trace")
        ET.SubElement(trace, "string", {"key": "concept:name", "value": str(case_id)})

        for event in case_events:
            event_el = ET.SubElement(trace, "event")
            ET.SubElement(event_el, "string", {"key": "concept:name", "value": event["event"]})
            ET.SubElement(event_el, "date", {"key": "time:timestamp", "value": event["timestamp"]})
            if not compliance_only:
                ET.SubElement(event_el, "string", {"key": "org:resource", "value": event["role"]})
            ET.SubElement(event_el, "string", {"key": "role", "value": event["role"]})

            # Keep the compliance log limited to the DCR activities and roles.
            # Siddhi diagnostics and callback messages remain in the full logs.
            if compliance_only:
                continue

            if event.get("order_id"):
                ET.SubElement(event_el, "string", {"key": "order_id", "value": str(event["order_id"])})
            if event.get("case_id"):
                ET.SubElement(event_el, "string", {"key": "case_id", "value": str(event["case_id"])})
            if event.get("error"):
                ET.SubElement(event_el, "string", {"key": "error", "value": str(event["error"])})

            for key, value in event["payload"].items():
                ET.SubElement(event_el, "string", {"key": f"payload:{key}", "value": str(value)})

    ET.indent(root)
    tree = ET.ElementTree(root)
    destination = path or XES_FILE
    temporary = destination.with_suffix(".xes.tmp")
    tree.write(temporary, encoding="utf-8", xml_declaration=True)
    temporary.replace(destination)


@app.route("/log", methods=["POST"])
def log_event():
    event = normalize_event_payload(request.get_json())

    # Flask handles concurrent callbacks. Serialize the entire read/modify/write
    # operation so one request cannot overwrite another request's activity.
    with STORE_LOCK:
        if EVENT_STORE.exists():
            with open(EVENT_STORE, "r", encoding="utf-8") as f:
                events = json.load(f)
        else:
            events = []
        duplicate = bool(event.get("event_id")) and any(
            old.get("event_id") == event["event_id"] and old.get("case_id") == event["case_id"]
            for old in events
        )
        if not duplicate:
            events.append(event)
            write_json_store(events)
        # Also regenerate on a retry if a previous export failed after JSON save.
        build_xes(events)
        build_xes(events, COMPLIANCE_XES_FILE, compliance_only=True)

    print(f"[XES] Logged event={event['event']} case_id={event['case_id']} ts={event['timestamp']}", flush=True)
    return jsonify({
        "status": "duplicate" if duplicate else "logged",
        "xes_file": str(XES_FILE),
        "compliance_xes_file": str(COMPLIANCE_XES_FILE),
    }), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5010)
