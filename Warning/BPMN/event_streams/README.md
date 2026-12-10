# Wildfire event streams

`send_stream.py` sends wildfire events to Siddhi at `http://localhost:7071/wildfire`.
Each JSON or JSONL event must contain an `event` object with a non-empty
`detectionId` and `zoneId`, and a `simulation` object with a boolean
`fireConfirmed`. Confirmed fires also require a `severity`.

From this directory's parent (`Warning/BPMN`), run:

```bash
python3 event_streams/send_stream.py event_streams/test_confirmed_fire.jsonl
python3 event_streams/send_stream.py event_streams/test_false_alarm.jsonl
python3 event_streams/send_stream.py event_streams/test_single_read.jsonl
```

Siddhi activates the BPMN on the second read with the same `zoneId` within two
minutes. The second read is forwarded; further activations for that zone are
suppressed for two hours. This cooldown is held in memory and resets when
Siddhi restarts. The three test files use separate `zoneId`s so you can run each
case independently. The single-read case should not start a process.

To validate the input without sending it:

```bash
python3 event_streams/send_stream.py event_streams/test_events.jsonl --dry-run
```

Override the endpoint with `--url` or the `SIDDHI_URL` environment variable.
To view received and activated event logs, run `docker compose logs -f
logging-service` in another terminal.
