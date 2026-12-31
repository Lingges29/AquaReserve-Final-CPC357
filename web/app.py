import os
from pathlib import Path
from flask import Flask, jsonify, request
from pymongo import MongoClient
from getpass import getpass
from datetime import datetime, timezone

app = Flask(__name__)

# MongoDB connection
mongo = MongoClient(
    host="127.0.0.1",
    port=27017,
    username="aquareserve_web",
    password=(
        Path(os.environ["CREDENTIALS_DIRECTORY"], "web-password").read_text()
        if "CREDENTIALS_DIRECTORY" in os.environ
        else getpass("Enter web database password: ")
    ),
    authSource="aquareserve",
    tz_aware=True,
    serverSelectionTimeoutMS=5000
)

db = mongo["aquareserve"]
telemetry = db["telemetry"]

mongo.admin.command("ping")
print("Flask connected to MongoDB successfully!")

DEFAULT_DEVICE = "aquareserve-software-sim"

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"

ALLOWED_DEVICES = {
    "aquareserve-software-sim",
    "aquareserve-esp32-test",
    PHYSICAL_DEVICE_ID
}

# Convert MongoDB document into JSON
def serialize(record):
    if record is None:
        return None

    record = dict(record)
    record["_id"] = str(record["_id"])

    if isinstance(record.get("timestamp"), datetime):
        record["timestamp"] = record["timestamp"].isoformat()

    return record

# Home route
@app.route("/")
def home():
    return jsonify({
        "system": "AquaReserve",
        "status": "Backend running"
    })

# Health check
@app.route("/api/health")
def health():
    mongo.admin.command("ping")

    return jsonify({
        "api": "online",
        "database": "connected"
    })


# Latest sensor reading
@app.route("/api/telemetry/latest")
def latest():
    device_id = request.args.get("device_id", DEFAULT_DEVICE)

    if device_id not in ALLOWED_DEVICES:
        return jsonify({"error": "Invalid device"}), 400

    record = telemetry.find_one(
        {"device_id": device_id},
        sort=[("timestamp", -1)]
    )

    if record is None:
        return jsonify({"error": "No sensor data available"}), 404

    return jsonify(serialize(record))



# Historical sensor readings
@app.route("/api/telemetry/history")
def history():
    device_id = request.args.get("device_id", DEFAULT_DEVICE)

    if device_id not in ALLOWED_DEVICES:
        return jsonify({"error": "Invalid device"}), 400

    limit = request.args.get("limit", 50, type=int)
    limit = max(1, min(limit, 500))

    records = list(
        telemetry.find({"device_id": device_id})
        .sort("timestamp", -1)
        .limit(limit)
    )

    records.reverse()

    return jsonify([
        serialize(record) for record in records
    ])


# Device connection status
@app.route("/api/device/status")
def device_status():
    device_id = request.args.get("device_id", DEFAULT_DEVICE)

    if device_id not in ALLOWED_DEVICES:
        return jsonify({"error": "Invalid device"}), 400

    record = telemetry.find_one(
        {"device_id": device_id},
        sort=[("timestamp", -1)]
    )

    if record is None:
        return jsonify({
            "device_id": device_id,
            "online": False
        })

    timestamp = record.get("timestamp")

    if not isinstance(timestamp, datetime):
        return jsonify({
            "device_id": device_id,
            "online": False,
            "error": "Invalid telemetry timestamp"
        }), 409

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    age = (
        datetime.now(timezone.utc) - timestamp
    ).total_seconds()

    physical = is_physical_device(record)

    response = {
        "device_id": device_id,
        "online": 0 <= age <= 20,
        "last_seen": timestamp.isoformat(),
        "simulated": record.get("simulated", False),
        "physical": physical
    }

    if physical:
        response.update({
            "supply_state": record.get("supply_state"),
            "supply_water_sufficient": record.get(
                "supply_water_sufficient"
            ),
            "supply_tank_full": record.get("supply_tank_full"),
            "roof_tank_full": record.get("roof_tank_full"),
            "ultrasonic_valid": record.get("ultrasonic_valid"),
            "low_water_protection": record.get(
                "low_water_protection"
            ),
            "safety_reason": record.get("safety_reason", "")
        })

    return jsonify(response)

from collections import deque
from math import isfinite
from flask import render_template

SMOOTH_FIELDS = [
    "supply_tank_level",
    "roof_tank_level",
    "soil_moisture"
]

WINDOW_SIZE = 5

def valid_percentage(value):
    return (
        type(value) in (int, float)
        and isfinite(value)
        and 0 <= value <= 100
    )
    
def is_physical_device(record):
    return (
        record is not None
        and record.get("device_id") == PHYSICAL_DEVICE_ID
        and record.get("simulated") is False
        and record.get("source") == "physical_esp32"
        and record.get("schema_version") == 2
    )

@app.route("/api/telemetry/smoothed")
def smoothed_telemetry():

    device_id = request.args.get(
        "device_id", DEFAULT_DEVICE
    )
    if device_id not in ALLOWED_DEVICES:
        return jsonify({"error": "Invalid device"}), 400
    
    limit = request.args.get("limit", 50, type=int)
    limit = max(1, min(limit, 500))

    records = list(
        telemetry.find({"device_id": device_id})
        .sort("timestamp", -1)
        .limit(limit + WINDOW_SIZE - 1)
    )

    records.reverse()

    windows = {
        field: deque(maxlen=WINDOW_SIZE)
        for field in SMOOTH_FIELDS
    }

    output = []
    previous = None

    for record in records:

        if previous is not None:
            gap = (
                record["timestamp"] -
                previous["timestamp"]
            ).total_seconds()

            if gap > 60 or (
                record.get("simulated") !=
                previous.get("simulated")
            ):
                for window in windows.values():
                    window.clear()

        raw = {}
        smoothed = {}

        for field in SMOOTH_FIELDS:

            value = record.get(field)

            if not valid_percentage(value):
                value = None

            raw[field] = value
            windows[field].append(value)

            values = [
                v for v in windows[field]
                if v is not None
            ]

            smoothed[field] = (
                round(sum(values) / len(values), 2)
                if values and value is not None
                else None
            )

        output.append({
            "timestamp": record["timestamp"].isoformat(),
            "simulated": record.get("simulated", False),
            "raw": raw,
            "smoothed": smoothed
        })

        previous = record

    latest = telemetry.find_one(
        {"device_id": device_id},
        sort=[("timestamp", -1)]
    )

    return jsonify({
        "device_id": device_id,
        "window_size": WINDOW_SIZE,
        "physical": is_physical_device(latest),
        "records": output[-limit:]
    })

@app.route("/dashboard")
def dashboard():
    return render_template("dashboard.html")




@app.route("/api/alerts")
def system_alerts():

    device_id = request.args.get(
        "device_id", DEFAULT_DEVICE
    )

    if device_id not in ALLOWED_DEVICES:
        return jsonify({"error": "Invalid device"}), 400

    record = telemetry.find_one(
        {"device_id": device_id},
        sort=[("timestamp", -1)]
    )

    alerts = []

    def add_alert(severity, title, message):
        alerts.append({
            "severity": severity,
            "title": title,
            "message": message
        })

    if record is None:
        add_alert(
            "critical",
            "Device unavailable",
            "No sensor readings have been received."
        )
        return jsonify({
            "alerts": alerts,
            "simulated": False
        })

    timestamp = record.get("timestamp")

    if not isinstance(timestamp, datetime):
        add_alert(
            "critical",
            "Invalid telemetry timestamp",
            "The latest device timestamp cannot be evaluated."
        )
        return jsonify({"alerts": alerts, "simulated": False})

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    age = (
        datetime.now(timezone.utc) - timestamp
    ).total_seconds()

    if age > 20 or age < 0:
        add_alert(
            "critical",
            "Device offline",
            "No recent sensor readings. Displayed data may be outdated."
        )
        return jsonify({
            "alerts": alerts,
            "simulated": record.get("simulated", False)
        })

    # ------------------------------------------------
    # PHYSICAL ESP32 ALERTS
    # ------------------------------------------------

    if is_physical_device(record):

        supply_state = record.get("supply_state")

        if supply_state == "LOW":
            add_alert(
                "critical",
                "Supply water low",
                "The supply tank float switch indicates insufficient water."
            )

        elif supply_state == "FULL":
            add_alert(
                "info",
                "Supply tank full",
                "The upper float switch indicates that the supply tank is full."
            )

        elif supply_state == "FAULT":
            add_alert(
                "critical",
                "Supply tank sensor fault",
                "The supply tank float-switch readings indicate a fault."
            )

        elif supply_state not in ("AVAILABLE",):
            add_alert(
                "warning",
                "Supply status unavailable",
                "The supply tank condition cannot be confirmed."
            )

        if record.get("supply_water_sufficient") is False:
            add_alert(
                "critical",
                "Low-water protection",
                "Insufficient supply water is reported by the hardware."
            )

        if record.get("roof_tank_full") is True:
            add_alert(
                "info",
                "Roof tank full",
                "The roof tank full-level float switch is activated."
            )

        elif record.get("roof_tank_full") is None:
            add_alert(
                "warning",
                "Roof tank status unavailable",
                "The roof tank float-switch status is unavailable."
            )

        ultrasonic_valid = record.get("ultrasonic_valid")

        if ultrasonic_valid is False:
            add_alert(
                "info",
                "Roof percentage unavailable",
                "Ultrasonic percentage is not validated. F3 remains the roof-full control input; raw distance may still be available."
            )

        elif ultrasonic_valid is True:
            roof_level = record.get("roof_tank_level")

            if not valid_percentage(roof_level):
                add_alert(
                    "critical",
                    "Invalid roof tank measurement",
                    "The ultrasonic sensor reports a valid measurement, "
                    "but the estimated water percentage is invalid."
                )

            elif roof_level <= 20:
                add_alert(
                    "warning",
                    "Roof tank water level low",
                    f"Estimated roof tank level: {roof_level}%."
                )

        soil_condition = record.get("soil_condition")

        if soil_condition == "DRY":
            add_alert(
                "warning",
                "Soil moisture low",
                "The soil sensor indicates dry conditions."
            )

        elif soil_condition == "WET":
            add_alert(
                "info",
                "Soil moisture high",
                "The soil sensor indicates wet conditions."
            )

        elif soil_condition == "UNKNOWN":
            add_alert(
                "warning",
                "Soil condition unavailable",
                "Soil moisture cannot currently be classified."
            )

        if record.get("rain_detected") is True:
            add_alert(
                "info",
                "Rain detected",
                "Rain has been detected by the physical sensor."
            )

        if record.get("low_water_protection") is True:
            add_alert(
                "critical",
                "Automatic water protection active",
                record.get("safety_reason")
                or "The hardware has activated water protection."
            )

        # No false all-clear when important measurements are missing.
        if not alerts:
            add_alert(
                "success",
                "Operating conditions normal",
                "No active hardware alerts were detected."
            )

        return jsonify({
            "device_id": device_id,
            "alerts": alerts,
            "simulated": False,
            "physical": True
        })

    # ------------------------------------------------
    # EXISTING SOFTWARE SIMULATOR ALERTS
    # ------------------------------------------------

    thresholds = [
        ("supply_tank_level", "Supply tank", 20, 90),
        ("roof_tank_level", "Roof tank", 20, 90),
        ("soil_moisture", "Soil moisture", 30, 80)
    ]

    for field, label, low, high in thresholds:

        value = record.get(field)

        if not valid_percentage(value):
            add_alert(
                "info",
                label + " unavailable",
                "No valid sensor measurement received."
            )
            continue

        if value <= low:
            add_alert(
                "warning",
                label + " low",
                f"Current reading: {value}%."
            )

        elif value >= high:
            add_alert(
                "info" if field == "soil_moisture" else "warning",
                label + " high",
                f"Current reading: {value}%."
            )

    return jsonify({
        "alerts": alerts,
        "simulated": record.get("simulated", False)
    })




from simulation_control import register_simulation_control
register_simulation_control(app, telemetry)


from authentication import register_authentication
register_authentication(app)


from simulation_history import register_simulation_history
register_simulation_history(app, telemetry)


from history_export import register_history_export
register_history_export(app, telemetry)


from intelligence import register_intelligence
register_intelligence(app, telemetry)


from anomaly_detection import register_anomaly_detection
register_anomaly_detection(app, telemetry)


from predictive_analytics import register_predictive_analytics
register_predictive_analytics(app, telemetry)


from daily_analytics import register_daily_analytics
register_daily_analytics(app, telemetry)


from telemetry_export import register_telemetry_export
register_telemetry_export(app, telemetry)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
