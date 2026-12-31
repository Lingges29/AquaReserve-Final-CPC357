
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from statistics import mean

from flask import request, jsonify
from intelligence import valid_percentage

MYT = ZoneInfo("Asia/Kuala_Lumpur")

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"

ALLOWED_DEVICES = (
    "aquareserve-software-sim",
    "aquareserve-esp32-test",
    PHYSICAL_DEVICE_ID
)


def utc(timestamp):

    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)

    return timestamp


def calculate_statistics(records):

    # Existing simulator analytics: preserved.
    collection = 0
    transfer = 0
    irrigation = 0
    coverage = 0
    irrigation_cycles = 0

    for previous, current in zip(records, records[1:]):

        seconds = (
            utc(current["timestamp"])
            - utc(previous["timestamp"])
        ).total_seconds()

        if not 0 < seconds <= 15:
            continue

        if previous.get("simulated") != current.get("simulated"):
            continue

        if previous.get("source") != current.get("source"):
            continue

        coverage += seconds

        if (
            previous.get("rain_detected") is True
            and current.get("rain_detected") is True
            and previous.get("lid_status") == "OPEN"
            and current.get("lid_status") == "OPEN"
        ):
            collection += seconds

        if (
            previous.get("pump1_status") == "ON"
            and current.get("pump1_status") == "ON"
        ):
            transfer += seconds

        if (
            previous.get("pump2_status") == "ON"
            and current.get("pump2_status") == "ON"
        ):
            irrigation += seconds

        if (
            previous.get("pump2_status") == "OFF"
            and current.get("pump2_status") == "ON"
        ):
            irrigation_cycles += 1

    soil = [
        row["soil_moisture"]
        for row in records
        if valid_percentage(row.get("soil_moisture"))
    ]

    return {
        "sample_count": len(records),
        "collection_minutes": round(collection / 60, 1),
        "transfer_minutes": round(transfer / 60, 1),
        "irrigation_minutes": round(irrigation / 60, 1),
        "monitoring_minutes": round(coverage / 60, 1),
        "irrigation_cycles": irrigation_cycles,
        "average_soil_moisture": (
            round(mean(soil), 1) if soil else None
        )
    }


def calculate_physical_statistics(records):

    collection = 0
    transfer = 0
    irrigation = 0
    coverage = 0

    irrigation_cycles = 0
    supply_transitions = 0
    roof_full_transitions = 0

    supply_state_seconds = {
        "LOW": 0,
        "AVAILABLE": 0,
        "FULL": 0,
        "FAULT": 0
    }

    roof_full_seconds = 0

    for previous, current in zip(records, records[1:]):

        seconds = (
            utc(current["timestamp"])
            - utc(previous["timestamp"])
        ).total_seconds()

        # Do not estimate activity during missing telemetry.
        if not 0 < seconds <= 15:
            continue

        coverage += seconds

        # Supply tank state duration from F1/F2.
        previous_supply = previous.get("supply_state")
        current_supply = current.get("supply_state")

        if previous_supply == current_supply:
            if current_supply in supply_state_seconds:
                supply_state_seconds[current_supply] += seconds

        else:
            supply_transitions += 1

        # Roof-full state duration from F3.
        previous_f3 = previous.get("roof_tank_full")
        current_f3 = current.get("roof_tank_full")

        if previous_f3 is current_f3:
            if current_f3 is True:
                roof_full_seconds += seconds

        elif previous_f3 in (True, False) and current_f3 in (True, False):
            roof_full_transitions += 1

        # Rainwater collection activity.
        if (
            previous.get("rain_detected") is True
            and current.get("rain_detected") is True
            and previous.get("lid_status") == "OPEN"
            and current.get("lid_status") == "OPEN"
        ):
            collection += seconds

        # Pump operating durations.
        if (
            previous.get("pump1_status") == "ON"
            and current.get("pump1_status") == "ON"
        ):
            transfer += seconds

        if (
            previous.get("pump2_status") == "ON"
            and current.get("pump2_status") == "ON"
        ):
            irrigation += seconds

        if (
            previous.get("pump2_status") == "OFF"
            and current.get("pump2_status") == "ON"
        ):
            irrigation_cycles += 1

    # Soil moisture: average only valid measurements.
    soil = [
        row["soil_moisture"]
        for row in records
        if valid_percentage(row.get("soil_moisture"))
    ]

    # Roof percentage: only validated ultrasonic estimates.
    roof = [
        row["roof_tank_level"]
        for row in records
        if (
            row.get("ultrasonic_valid") is True
            and valid_percentage(row.get("roof_tank_level"))
        )
    ]

    return {
        "sample_count": len(records),

        "collection_minutes": round(collection / 60, 1),
        "transfer_minutes": round(transfer / 60, 1),
        "irrigation_minutes": round(irrigation / 60, 1),
        "monitoring_minutes": round(coverage / 60, 1),

        "irrigation_cycles": irrigation_cycles,

        "average_soil_moisture": (
            round(mean(soil), 1) if soil else None
        ),

        "average_roof_tank_level": (
            round(mean(roof), 1) if roof else None
        ),

        # No physical supply percentage is calculated.
        "average_supply_tank_level": None,

        "supply_state_duration_minutes": {
            state: round(seconds / 60, 1)
            for state, seconds in supply_state_seconds.items()
        },

        "roof_full_duration_minutes": round(
            roof_full_seconds / 60, 1
        ),

        "supply_state_transitions": supply_transitions,
        "roof_full_transitions": roof_full_transitions,

        "validated_roof_samples": len(roof),
        "valid_soil_samples": len(soil)
    }


def register_daily_analytics(app, telemetry):

    @app.route("/api/analytics/daily")
    def daily_statistics():

        device_id = request.args.get(
            "device_id",
            "aquareserve-software-sim"
        )

        if device_id not in ALLOWED_DEVICES:
            return jsonify({"error": "Invalid device"}), 400

        now = datetime.now(MYT)

        start = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        latest = telemetry.find_one(
            {"device_id": device_id},
            sort=[("timestamp", -1)]
        )

        if not latest:

            return jsonify({
                "status": "no_data",
                "device_id": device_id,
                "date": now.strftime("%Y-%m-%d")
            })

        physical = device_id == PHYSICAL_DEVICE_ID

        if physical and (
            latest.get("simulated") is not False
            or latest.get("source") != "physical_esp32"
            or latest.get("schema_version") != 2
        ):

            return jsonify({
                "status": "schema_mismatch",
                "device_id": device_id,
                "error": "Physical telemetry schema mismatch"
            }), 409

        simulated = latest.get("simulated") is True

        query = {
            "device_id": device_id,
            "timestamp": {
                "$gte": start.astimezone(timezone.utc),
                "$lte": now.astimezone(timezone.utc)
            }
        }

        if physical:
            query.update({
                "simulated": False,
                "source": "physical_esp32",
                "schema_version": 2
            })
        else:
            query["simulated"] = simulated

        projection = {
            "timestamp": 1,
            "simulated": 1,
            "source": 1,
            "rain_detected": 1,
            "lid_status": 1,
            "pump1_status": 1,
            "pump2_status": 1,
            "soil_moisture": 1
        }

        if physical:
            projection.update({
                "schema_version": 1,
                "supply_water_sufficient": 1,
                "supply_tank_full": 1,
                "supply_state": 1,
                "roof_tank_full": 1,
                "roof_tank_level": 1,
                "ultrasonic_valid": 1,
                "ultrasonic_distance_cm": 1,
                "soil_condition": 1,
                "irrigation_required": 1,
                "refill_required": 1
            })

        records = list(
            telemetry.find(
                query,
                projection
            ).sort("timestamp", 1).limit(30001)
        )

        if len(records) > 30000:
            return jsonify({
                "error": "Daily record limit exceeded"
            }), 503

        if physical:
            statistics = calculate_physical_statistics(records)
        else:
            statistics = calculate_statistics(records)

        statistics.update({
            "status": "success",
            "device_id": device_id,
            "simulated": simulated,
            "physical": physical,
            "date": now.strftime("%Y-%m-%d"),
            "timezone": "Asia/Kuala_Lumpur"
        })

        return jsonify(statistics)
