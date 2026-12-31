# AquaReserve - CPC357 IoT & Smart Application

Universiti Sains Malaysia | Final IoT prototype

AquaReserve automatically harvests rainwater, transfers supply water to a roof tank and irrigates soil. An ESP32 reads sensors and manages actuators locally, while a Google Cloud Compute Engine VM receives and processes MQTT telemetry, stores it in MongoDB and provides an authenticated Flask dashboard.

## Repository contents

The Python, HTML, JavaScript, CSS and SVG files are preserved byte-for-byte from the final VM source review archive. The Arduino sketch is preserved byte-for-byte from the final Auto firmware saved during development. The original runtime directory structure is restored.

- `mqtt_ingest.py` — MQTT receiver, telemetry validation and database ingestion.
- `web/app.py` — Flask API and dashboard entry point.
- `web/authentication.py` — dashboard authentication and session protection.
- `web/intelligence.py`, `web/anomaly_detection.py`, `web/predictive_analytics.py`, `web/daily_analytics.py` — recommendations, anomalies, conditional forecasts and daily statistics.
- `web/telemetry_export.py` — CSV sensor export.
- `web/templates/` and `web/static/` — dashboard, login, history, styles, charts and logo.
- `device_simulator.py`, `web/simulation_control.py`, `web/simulation_history.py`, `web/history_export.py` — retained legacy software testing functionality and dependencies; the simulator is not required for real hardware operation.
- `firmware/AquaReserve_Final_Auto/` — final Arduino sketch, public CA header and a local credential template.
- `ca.crt` — public project CA certificate.
- `requirements.txt` — Python dependencies recorded on the VM.
- `.gitignore` — prevents accidental inclusion of local credentials, backups and generated files.

Old patches, duplicate dashboards, backups, database contents, passwords and private keys are not included. The firmware retains the original broker address; this is intentional to preserve source integrity. Do not publish the actual `secrets.h` or any live credential files.

## Run the real system on the existing GCP VM

These commands are for the configured project VM, where Mosquitto, MongoDB, credentials, service definitions and the software are already installed. Use the existing VS Code Remote SSH connection or VM SSH terminal.

```bash
cd ~/aquareserve_dev

# Disable simulation without removing any source files.
sudo systemctl disable --now aquareserve-simulator

# Start only the four services used by the real hardware.
sudo systemctl start mongod mosquitto aquareserve aquareserve-web

sudo systemctl is-active mongod mosquitto aquareserve aquareserve-web
sudo systemctl is-active aquareserve-simulator
curl -s http://127.0.0.1:5000/api/health
```

Expected: four active services, simulator inactive, health API online and database connected. The simulator's inactive status is intentional. To verify physical telemetry:

```bash
sudo journalctl -u aquareserve --since "2 minutes ago" --no-pager | grep "aquareserve-esp32-01"
```

Forward remote port 5000 using VS Code Remote SSH, then open `http://localhost:5000/dashboard` and log in. The device selector contains the physical ESP32. The real device must be powered and connected to Wi-Fi for live data.

## Architecture and implementation

ESP32 → Wi-Fi → MQTT over TLS (8883) → Mosquitto on GCP → local Python ingestion → MongoDB → Flask/Gunicorn → authenticated browser dashboard.

The real device uses `aquareserve-esp32-01`, `aquareserve/telemetry`, schema version 2 and source `physical_esp32`. The backend assigns receipt timestamps, validates physical readings, preserves null values for unavailable measurements, and stores telemetry. The dashboard updates approximately every five seconds.

The supply tank uses discrete float states, not fabricated percentage readings. The roof and soil series use validated estimates; moving averages and telemetry gap handling support data preprocessing. Alerts, rule-based recommendations and anomaly detection identify abnormal conditions. Conditional roof-level and relative-soil-moisture forecasts use recent trends within a five-minute horizon and are withheld when insufficient or unreliable. Daily analytics summarize observed operation and history can be exported to CSV. Predictions do not remotely control hardware.

## Hardware and firmware

The sketch is intended for the existing Cytron Maker Feather AIoT S3 configuration. Install the ESP32 Arduino board package and PubSubClient, then open the firmware sketch in Arduino IDE. Copy `secrets.example.h` to `secrets.h` alongside the sketch (never commit it) and enter the correct Wi-Fi and device MQTT credentials. The bundled public root CA is used to verify the original TLS broker. For a different broker, the configured host and trusted CA must correspond to its certificate.

| Component | GPIO |
|---|---:|
| Supply sufficient float (F1) | 6 |
| Supply full float (F2) | 5 |
| Roof full float (F3) | 4 |
| Rain sensor | 10 |
| Soil moisture sensor | 9 |
| Ultrasonic trigger / echo | 38 / 39 |
| Collection lid servo | 21 |
| Pump 1 / Pump 2 relays | 17 / 18 |

Both pumps draw from the supply tank and may run simultaneously when their individual demands and safety conditions permit. Pump 1 serves the roof tank and Pump 2 serves irrigation. Soil calibration: dry 4090, wet 2200; start/stop thresholds 30%/60%. Roof ultrasonic calibration: empty 16.04 cm, full 2.50 cm. The original local float protections and restart delays remain. Fixed cumulative pump runtime cutoffs were removed in the final firmware.

The firmware starts disarmed. Use Serial Monitor at 115200 baud: A arms automatic operation, S stops the system, R resets runtime counters and leaves it disarmed. Hardware operates in AUTO only; actuator status on the dashboard is the commanded state, not independent feedback. The firmware explicitly identifies the F1 wire-break limitation; this is a supervised prototype, not an unattended safety-certified system. Verify electrical/pump safety before energizing; do not run pumps dry.

## Cloud setup and security

The original deployment uses Ubuntu on Google Compute Engine with a static external IP, Eclipse Mosquitto, MongoDB, Python, Flask, Gunicorn and systemd. Python dependency versions are listed in `requirements.txt`. For a new deployment, install these packages in a Python virtual environment, install Mosquitto and a MongoDB version supported by the selected OS, and configure the following before starting the application:

- Mosquitto: local listener TCP 1883 bound to 127.0.0.1; external TLS listener TCP 8883. Disable anonymous access; configure per-user passwords and topic ACLs. Provision a TLS server certificate and private key matching the broker address. Only public CA material belongs in the repository.
- MQTT device account: `aquareserve_device` publishes telemetry; ingestion account `aquareserve` subscribes. The optional simulator uses a separate account and control topic.
- MongoDB: localhost port 27017, authentication enabled, database `aquareserve`, collection `telemetry`. Create `aquareserve_app` with read/write access and `aquareserve_web` with read access. Protect database credentials.
- systemd ingestion service: run `mqtt_ingest.py` with credential `credentials.json` containing `mqtt_password` and `mongodb_password`. Web service: working directory `web/`, run Gunicorn with `--bind 127.0.0.1:5000 --workers 1 --threads 4 app:app`. Load credentials named `web-password` (database password, no trailing newline), `web-auth` (JSON with username, password_hash and secret_key), and `control-password` for the retained simulator-only endpoint. Never commit actual values. A new environment needs its own database users, broker credentials, systemd units and secure credential files.
- GCP firewall: restrict external MQTT TLS to the trusted client network's public IPv4 /32. Restrict SSH to trusted sources; do not expose MongoDB, internal MQTT or Gunicorn to the public internet.
- Login uses hashed passwords, protected cookies, CSRF checks and rate limiting. Use SSH port forwarding or an appropriately secured HTTPS reverse proxy rather than publishing the backend directly.

This repository contains source, not a VM image or a copy of its private configuration. The existing deployed services remain unchanged.
