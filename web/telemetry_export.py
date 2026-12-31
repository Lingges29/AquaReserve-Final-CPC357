
import csv
import io
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

from flask import request, jsonify, Response, stream_with_context

MYT = ZoneInfo("Asia/Kuala_Lumpur")

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"

ALLOWED_DEVICES = (
    "aquareserve-software-sim",
    "aquareserve-esp32-test",
    PHYSICAL_DEVICE_ID
)

COMMON_FIELDS = [
    "device_id",
    "simulated",
    "source",
    "rain_detected",
    "lid_status",
    "pump1_status",
    "pump2_status",
    "operation_mode",
    "low_water_protection",
    "safety_reason"
]

SIMULATOR_FIELDS = [
    "supply_tank_level",
    "roof_tank_level",
    "soil_moisture"
]

PHYSICAL_FIELDS = [
    "schema_version",
    "supply_water_sufficient",
    "supply_tank_full",
    "supply_state",
    "roof_tank_full",
    "refill_required",
    "roof_tank_level",
    "ultrasonic_distance_cm",
    "ultrasonic_valid",
    "soil_moisture",
    "soil_condition",
    "irrigation_required"
]


def register_telemetry_export(app, telemetry):

    @app.route("/api/telemetry/export")
    def export_telemetry():

        device_id = request.args.get(
            "device_id", "aquareserve-software-sim"
        )

        period = request.args.get("period", "today")

        if device_id not in ALLOWED_DEVICES:
            return jsonify({"error": "Invalid device"}), 400

        if period not in ("today", "7days", "all"):
            return jsonify({"error": "Invalid period"}), 400

        physical = device_id == PHYSICAL_DEVICE_ID

        now = datetime.now(MYT)

        query = {"device_id": device_id}

        if physical:
            query.update({
                "simulated": False,
                "source": "physical_esp32",
                "schema_version": 2
            })

        if period == "today":

            start = now.replace(
                hour=0, minute=0, second=0, microsecond=0
            )

            query["timestamp"] = {
                "$gte": start.astimezone(timezone.utc)
            }

        elif period == "7days":

            query["timestamp"] = {
                "$gte": (
                    now - timedelta(days=7)
                ).astimezone(timezone.utc)
            }

        fields = (
            COMMON_FIELDS + PHYSICAL_FIELDS
            if physical
            else COMMON_FIELDS + SIMULATOR_FIELDS
        )

        projection = {
            field: 1 for field in fields
        }

        projection["timestamp"] = 1

        def safe(value):

            value = "" if value is None else str(value)

            if value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value

            return value

        def generate():

            output = io.StringIO()
            writer = csv.writer(output)

            yield "\ufeff"

            writer.writerow([
                "Timestamp (MYT)", *fields
            ])

            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

            cursor = telemetry.find(
                query, projection
            ).sort("timestamp", 1)

            try:

                for row in cursor:

                    timestamp = row.get("timestamp")

                    if isinstance(timestamp, datetime):

                        if timestamp.tzinfo is None:
                            timestamp = timestamp.replace(
                                tzinfo=timezone.utc
                            )

                        timestamp = timestamp.astimezone(
                            MYT
                        ).isoformat()

                    else:
                        timestamp = ""

                    writer.writerow([
                        timestamp,
                        *[safe(row.get(field)) for field in fields]
                    ])

                    yield output.getvalue()
                    output.seek(0)
                    output.truncate(0)

            finally:
                cursor.close()

        return Response(
            stream_with_context(generate()),
            content_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition":
                    f"attachment; filename=AquaReserve_{device_id}_{period}.csv"
            }
        )
