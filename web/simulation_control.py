from uuid import uuid4
import os
import json
import threading
from pathlib import Path
from datetime import datetime, timezone

from flask import jsonify, request
import paho.mqtt.client as mqtt

DEVICE_ID = "aquareserve-software-sim"
TOPIC = "aquareserve/simulation/control"

ALLOWED_COMMANDS = {
    "SET_MODE": ("AUTO", "MANUAL"),
    "SET_PUMP1": ("ON", "OFF"),
    "SET_PUMP2": ("ON", "OFF"),
    "SET_LID": ("OPEN", "CLOSED")
}


def register_simulation_control(app, telemetry):

    @app.route("/api/simulation/control", methods=["POST"])
    def simulation_control():

        if request.headers.get("X-AquaReserve-Control") != "1":
            return jsonify({"error": "Invalid control request"}), 403

        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({"error": "Invalid JSON"}), 400

        if data.get("device_id") != DEVICE_ID:
            return jsonify({"error": "Only software simulation is allowed"}), 403

        if data.get("simulated") is not True:
            return jsonify({"error": "Simulation mode required"}), 403

        command = data.get("command")
        value = data.get("value")

        if not isinstance(command, str):
            return jsonify({"error": "Invalid command"}), 400

        if command not in ALLOWED_COMMANDS:
            return jsonify({"error": "Invalid command"}), 400

        if value not in ALLOWED_COMMANDS[command]:
            return jsonify({"error": "Invalid command value"}), 400

        latest = telemetry.find_one(
            {"device_id": DEVICE_ID},
            sort=[("timestamp", -1)]
        )

        if not latest:
            return jsonify({"error": "No simulator data"}), 409

        if latest.get("simulated") is not True:
            return jsonify({"error": "Simulation data required"}), 403

        if latest.get("source") != "software_simulator":
            return jsonify({"error": "Invalid simulator source"}), 403

        timestamp = latest.get("timestamp")

        if not isinstance(timestamp, datetime):
            return jsonify({"error": "Invalid device timestamp"}), 409

        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        age = (
            datetime.now(timezone.utc) - timestamp
        ).total_seconds()

        if not 0 <= age <= 20:
            return jsonify({"error": "Simulator is offline"}), 409

        if command != "SET_MODE":
            if latest.get("operation_mode") != "MANUAL":
                return jsonify({
                    "error": "Switch to MANUAL mode first"
                }), 409

        command_id = str(uuid4())

        connected = threading.Event()
        acknowledged = threading.Event()
        result = {}

        def on_connect(client, userdata, flags, reason_code, properties):
            result["connected"] = not reason_code.is_failure
            connected.set()

        def on_publish(client, userdata, mid, reason_code, properties):
            result["accepted"] = reason_code == 0
            acknowledged.set()

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            protocol=mqtt.MQTTv5
        )

        client.on_connect = on_connect
        client.on_publish = on_publish

        try:
            password = (
                Path(os.environ["CREDENTIALS_DIRECTORY"])
                / "control-password"
            ).read_text()

            client.username_pw_set(
                "aquareserve_control", password
            )

            client.connect("127.0.0.1", 1883, 60)
            client.loop_start()

            if not connected.wait(5) or not result.get("connected"):
                return jsonify({"error": "MQTT connection failed"}), 503

            client.publish(
                TOPIC,
                json.dumps({
                    "device_id": DEVICE_ID,
                    "simulated": True,
                    "command_id": command_id, "command": command,
                    "value": value
                }),
                qos=1,
                retain=False
            )

            if not acknowledged.wait(5) or not result.get("accepted"):
                return jsonify({"error": "MQTT command not confirmed"}), 503

            return jsonify({
                "status": "accepted",
                "command_id": command_id, "command": command,
                "value": value,
                "simulated": True
            }), 202

        except Exception:
            return jsonify({"error": "Control service unavailable"}), 503

        finally:
            client.disconnect()
            client.loop_stop()
