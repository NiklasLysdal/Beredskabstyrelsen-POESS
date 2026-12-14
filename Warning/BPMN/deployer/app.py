import asyncio
import json
import os
import threading
from datetime import datetime, timezone

import grpc
import requests
from flask import Flask, jsonify, request
from pyzeebe import Job, ZeebeClient, ZeebeWorker

ZEEBE_ADDRESS = os.getenv("ZEEBE_ADDRESS", "zeebe:26500")
BPMN_FILE = os.getenv("BPMN_FILE", "/bpmn/wildfire_detection.bpmn")
SIDDHI_CALLBACK_URL = os.getenv("SIDDHI_CALLBACK_URL", "http://siddhi:7072/middleman")
LOGGING_URL = os.getenv("LOGGING_URL", "http://logging-service:5010/log")

app = Flask(__name__)
client = None
worker = None
event_loop = None


def now_iso():
    return datetime.now(timezone.utc).isoformat()

def callback(order_id, case_id, event, payload=None, error=""):
    body = {
        "order_id": order_id,
        "case_id": str(case_id),
        "event": event,
        "timestamp": now_iso(),
        "role": "camunda",
        "payload": json.dumps(payload or {}),
        "error": error,
    }
    response = requests.post(SIDDHI_CALLBACK_URL, json=body, timeout=30)
    response.raise_for_status()

async def log_activity(incident_id, job, activity, role="System", payload=None):
    """Record successful worker activity before allowing the process to advance."""
    body = {
        "case_id": str(job.process_instance_key),
        "order_id": incident_id,
        "event_id": str(job.key),
        "event": activity,
        "timestamp": now_iso(),
        "role": role,
        "process_activity": True,
        "payload": json.dumps({"detectionId": incident_id, **(payload or {})}),
    }
    response = await asyncio.to_thread(requests.post, LOGGING_URL, json=body, timeout=30)
    response.raise_for_status()


async def verify_fire_alert_task(incidentId, simulation, job: Job):
    confirmed = simulation["fireConfirmed"]
    decision = "Yes" if confirmed else "No"
    print(f"[{incidentId}] Verify Fire Alert (simulated operator)", flush=True)
    print(f"[{incidentId}] Fire Confirmed? {decision}", flush=True)
    await log_activity(incidentId, job, "Verify fire alert", "Operator", {"fireConfirmed": confirmed})
    return {"fireConfirmed": confirmed}


async def classify_fire_severity_task(incidentId, simulation, job: Job):
    severity = simulation["severity"]
    print(f"[{incidentId}] Classify fire severity (simulated operator): {severity}", flush=True)
    await log_activity(incidentId, job, "Classify fire severity", "Operator", {"severity": severity})
    return {"severity": severity}


async def register_incident_task(incidentId, event, job: Job):
    location = f"latitude={event['latitude']}, longitude={event['longitude']}"
    print(f"[{incidentId}] Potential Wildfire Detected ({location})", flush=True)
    print(f"[{incidentId}] Register Incident", flush=True)
    await log_activity(incidentId, job, "Register incident", payload=event)
    return {}


async def record_false_alarm_task(incidentId, job: Job):
    print(f"[{incidentId}] Record false alarm", flush=True)
    await log_activity(incidentId, job, "Record false alarm")
    return {}


async def notify_cep_task(incidentId, event, job: Job):
    await asyncio.to_thread(
        callback,
        incidentId,
        job.process_instance_key,
        "FalseAlarmRecorded",
        {"detectionId": incidentId, "zoneId": event["zoneId"]},
    )
    print(f"[{incidentId}] Siddhi accepted FalseAlarmRecorded", flush=True)
    await log_activity(incidentId, job, "Notify CEP of false alarm", payload={"zoneId": event["zoneId"]})
    return {}


async def request_increased_monitoring_task(incidentId, severity, event, job: Job):
    await asyncio.to_thread(
        callback,
        incidentId,
        job.process_instance_key,
        "MonitoringRequested",
        {"detectionId": incidentId, "zoneId": event["zoneId"], "severity": severity},
    )
    print(
        f"[{incidentId}] Siddhi accepted MonitoringRequested (severity={severity})",
        flush=True,
    )
    await log_activity(
        incidentId, job, "Request increased monitoring",
        payload={"zoneId": event["zoneId"], "severity": severity},
    )
    return {}


async def print_process_ended_task(incidentId, fireConfirmed):
    outcome = "Incident verified" if fireConfirmed else "Incident rejected"
    print(f"[{incidentId}] Process outcome: {outcome}", flush=True)
    return {}

def run_async(coroutine):
    future = asyncio.run_coroutine_threadsafe(coroutine, event_loop)
    return future.result(timeout=30)


async def publish_message(name, order_id, variables):
    await client.publish_message(name, str(order_id), variables)
    
@app.post("/wildfire")
def receive_wildfire():
    data = request.get_json()
    event = data["event"]
    simulation = data["simulation"]
    detection_id = event["detectionId"]

    run_async(publish_message(
        "PotentialWildfireDetected",
        detection_id,
        {
            "incidentId": detection_id,
            "event": event,
            "simulation": simulation,
        },
    ))
    return jsonify({"status": "accepted", "detectionId": detection_id}), 202

async def deploy_and_work():
    global client, worker
    channel = grpc.aio.insecure_channel(ZEEBE_ADDRESS)
    client = ZeebeClient(grpc_channel=channel)
    worker = ZeebeWorker(grpc_channel=channel)
    worker.task(
        task_type="verify_fire_alert",
        variables_to_fetch=["incidentId", "simulation"],
    )(verify_fire_alert_task)
    worker.task(
        task_type="classify_fire_severity",
        variables_to_fetch=["incidentId", "simulation"],
    )(classify_fire_severity_task)
    worker.task(task_type="register_incident", variables_to_fetch=["incidentId", "event"])(register_incident_task)
    worker.task(task_type="record_false_alarm", variables_to_fetch=["incidentId"])(record_false_alarm_task)
    worker.task(
        task_type="notify_cep",
        variables_to_fetch=["incidentId", "event"],
    )(notify_cep_task)
    worker.task(
        task_type="request_increased_monitoring",
        variables_to_fetch=["incidentId", "severity", "event"],
    )(request_increased_monitoring_task)
    worker.task(task_type="print_process_ended", variables_to_fetch=["incidentId", "fireConfirmed"])(print_process_ended_task)
    for attempt in range(1, 31):
        try:
            deployment = await client.deploy_process(BPMN_FILE)
            print(f"[Camunda] BPMN deployed: {deployment}", flush=True)
            break
        except Exception as error:
            cause = getattr(error, "__cause__", None)
            print(
                f"[Camunda] deployment attempt {attempt} failed: "
                f"{error!r}; cause={cause!r}",
                flush=True,
            )
            if attempt == 30:
                raise
            await asyncio.sleep(2)
    await worker.work()


def serve_http():
    app.run(host="0.0.0.0", port=5001, threaded=True)


async def main():
    global event_loop
    event_loop = asyncio.get_running_loop()
    threading.Thread(target=serve_http, daemon=True).start()
    await deploy_and_work()


if __name__ == "__main__":
    asyncio.run(main())
