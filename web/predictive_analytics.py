
from datetime import datetime, timezone
from statistics import mean
from flask import request, jsonify
from intelligence import valid_percentage

HORIZON_MINUTES = 5

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"

ALLOWED_DEVICES = (
    "aquareserve-software-sim",
    "aquareserve-esp32-test",
    PHYSICAL_DEVICE_ID
)

TANKS = {
    "supply_tank_level": {
        "label": "Supply tank",
        "low": 15,
        "high": 90
    },
    "roof_tank_level": {
        "label": "Roof tank",
        "low": 35,
        "high": 90
    }
}

OPERATING_FIELDS = (
    "rain_detected",
    "lid_status",
    "pump1_status",
    "pump2_status",
    "operation_mode",
    "simulated",
    "source"
)


def utc(timestamp):

    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)

    return timestamp


def is_physical_record(record):
    return (
        record.get("device_id") == PHYSICAL_DEVICE_ID
        and record.get("simulated") is False
        and record.get("source") == "physical_esp32"
        and record.get("schema_version") == 2
    )


def continuous_window(records):

    if not records:
        return []

    result = [records[-1]]

    for previous in reversed(records[:-1]):

        current = result[0]

        gap = (
            utc(current["timestamp"])
            - utc(previous["timestamp"])
        ).total_seconds()

        if not 0 < gap <= 15:
            break

        keys = OPERATING_FIELDS
        if is_physical_record(current):
            keys += (
                "supply_state", "supply_water_sufficient", "roof_tank_full",
                "refill_required", "irrigation_required", "low_water_protection",
                "safety_reason"
            )
        if any(
            previous.get(key) != current.get(key)
            for key in keys
        ):
            break

        result.insert(0, previous)

    return result


def predict_tank(records, field, low, high):

    result = {
        "status": "insufficient_data",
        "trend": "Unknown",
        "rate": None,
        "r_squared": None,
        "target": None,
        "minutes_remaining": None,
        "samples": 0
    }

    window = []

    for row in reversed(continuous_window(records)):

        if not valid_percentage(row.get(field)):
            break

        window.insert(0, row)

    result["samples"] = len(window)

    if len(window) < 6:
        return result

    start = utc(window[0]["timestamp"])

    x = [
        (utc(row["timestamp"]) - start).total_seconds() / 60
        for row in window
    ]

    y = [row[field] for row in window]

    current = y[-1]

    result["current"] = current

    if x[-1] < 0.4:
        return result

    x_mean = mean(x)
    y_mean = mean(y)

    denominator = sum(
        (value - x_mean) ** 2 for value in x
    )

    if denominator == 0:
        return result

    slope = sum(
        (a - x_mean) * (b - y_mean)
        for a, b in zip(x, y)
    ) / denominator

    intercept = y_mean - slope * x_mean

    fitted = [
        intercept + slope * value for value in x
    ]

    total_variation = sum(
        (value - y_mean) ** 2 for value in y
    )

    residual_variation = sum(
        (actual - estimate) ** 2
        for actual, estimate in zip(y, fitted)
    )

    r_squared = (
        1 - residual_variation / total_variation
        if total_variation > 0 else 1
    )

    result["rate"] = round(slope, 2)
    result["r_squared"] = round(r_squared, 3)

    if abs(slope) < 0.2 or max(y) - min(y) < 2:

        result["status"] = "stable"
        result["trend"] = "Stable"

        return result

    result["trend"] = (
        "Increasing" if slope > 0 else "Decreasing"
    )

    if r_squared < 0.75 or abs(current - fitted[-1]) > 5:

        result["status"] = "uncertain"

        return result

    target = high if slope > 0 else low

    result["target"] = target

    remaining = (target - current) / slope

    if remaining <= 0:

        result["status"] = "threshold_reached"
        result["minutes_remaining"] = 0

        return result

    if remaining > HORIZON_MINUTES:

        result["status"] = "beyond_horizon"

        return result

    result["status"] = "predicted"
    result["minutes_remaining"] = round(remaining, 2)

    return result


def register_predictive_analytics(app, telemetry):

    @app.route("/api/intelligence/predictions")
    def water_predictions():

        device_id = request.args.get(
            "device_id",
            "aquareserve-software-sim"
        )

        if device_id not in ALLOWED_DEVICES:
            return jsonify({"error": "Invalid device"}), 400

        records = list(
            telemetry.find({"device_id": device_id})
            .sort("timestamp", -1)
            .limit(60)
        )

        records.reverse()

        if not records:

            return jsonify({
                "status": "no_data",
                "device_id": device_id,
                "predictions": []
            })

        latest = records[-1]

        age = (
            datetime.now(timezone.utc)
            - utc(latest["timestamp"])
        ).total_seconds()

        if not 0 <= age <= 20:

            return jsonify({
                "status": "offline",
                "device_id": device_id,
                "predictions": []
            })

        # Physical ESP32:
        # Float switches provide discrete states, not
        # measurable supply tank percentages.
        # Do not use simulator rates or estimate time-to-empty.

        if device_id == PHYSICAL_DEVICE_ID:

            # Physical roof percentage is a calibrated secondary estimate.
            # F3 and other local safety inputs remain authoritative.
            # Never extrapolate the supply tank's discrete float states.
            if not is_physical_record(latest):
                return jsonify({
                    "status": "no_data", "device_id": device_id,
                    "simulated": False, "predictions": []
                })

            rows = []
            for record in reversed(records):
                if not is_physical_record(record):
                    break
                row = dict(record)
                distance = row.get("ultrasonic_distance_cm")
                if not (
                    row.get("ultrasonic_valid") is True
                    and isinstance(distance, (int, float))
                    and not isinstance(distance, bool)
                    and 2.50 <= distance <= 16.04
                    and valid_percentage(row.get("roof_tank_level"))
                ):
                    row["roof_tank_level"] = None
                if row.get("soil_condition") not in ("DRY", "NORMAL", "WET"):
                    row["soil_moisture"] = None
                rows.append(row)
            rows.reverse()

            predictions = []
            for field, label, low, high in (
                ("roof_tank_level", "Estimated roof water level", 35, 90),
                ("soil_moisture", "Relative soil moisture", 30, 60)
            ):
                result = predict_tank(rows, field, low, high)
                result["label"] = label
                if not valid_percentage(rows[-1].get(field)):
                    result["status"] = "measurement_unavailable"
                predictions.append(result)

            return jsonify({
                "status": "online",
                "device_id": device_id,
                "simulated": False,
                "forecast_horizon_minutes": HORIZON_MINUTES,
                "predictions": predictions
            })

        # Preserve the existing protection for other
        # non-simulated device records.

        if latest.get("simulated") is not True:

            return jsonify({
                "status": "calibration_required",
                "device_id": device_id,
                "simulated": False,
                "predictions": []
            })

        # Existing software simulator forecasting.

        predictions = []

        for field, settings in TANKS.items():

            result = predict_tank(
                records,
                field,
                settings["low"],
                settings["high"]
            )

            result["label"] = settings["label"]
            predictions.append(result)

        return jsonify({
            "status": "online",
            "device_id": device_id,
            "simulated": True,
            "forecast_horizon_minutes": HORIZON_MINUTES,
            "predictions": predictions
        })
