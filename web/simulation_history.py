from uuid import UUID
from datetime import timezone
from flask import jsonify

DEVICE_ID = "aquareserve-software-sim"


def register_simulation_history(app, telemetry):

    def format_record(ack, record):

        result = dict(ack)
        timestamp = record.get("timestamp")

        if timestamp:
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)

            result["timestamp"] = timestamp.isoformat()

        result["device_id"] = DEVICE_ID
        result["simulated"] = True

        return result

    @app.route("/api/simulation/commands/<command_id>")
    def simulation_command_status(command_id):

        try:
            command_id = str(UUID(command_id))
        except ValueError:
            return jsonify({"error": "Invalid command ID"}), 400

        record = telemetry.find_one(
            {
                "device_id": DEVICE_ID,
                "simulated": True,
                "source": "software_simulator",
                "command_acks.command_id": command_id
            },
            sort=[("timestamp", -1)]
        )

        if record:

            for ack in record.get("command_acks", []):

                if ack.get("command_id") == command_id:
                    return jsonify(format_record(ack, record))

        return jsonify({"status": "pending"})

    @app.route("/api/simulation/commands")
    def simulation_command_history():

        records = telemetry.find({
            "device_id": DEVICE_ID,
            "simulated": True,
            "source": "software_simulator",
            "command_acks.0": {"$exists": True}
        }).sort("timestamp", -1).limit(15)

        history = []
        seen = set()

        for record in records:

            for ack in reversed(record.get("command_acks", [])):

                command_id = ack.get("command_id")

                if not command_id or command_id in seen:
                    continue

                seen.add(command_id)

                history.append(format_record(ack, record))

                if len(history) >= 15:
                    return jsonify({"history": history})

        return jsonify({"history": history})

