from datetime import datetime, timezone
from statistics import median
from math import isfinite
from flask import request, jsonify


FIELDS = {
    "supply_tank_level": "Supply tank",
    "roof_tank_level": "Roof tank",
    "soil_moisture": "Soil moisture"
}

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"
SIMULATOR_DEVICE_ID = "aquareserve-software-sim"
TEST_DEVICE_ID = "aquareserve-esp32-test"

ALLOWED_DEVICES = {
    PHYSICAL_DEVICE_ID,
    SIMULATOR_DEVICE_ID,
    TEST_DEVICE_ID
}

VALID_SUPPLY_STATES = {"LOW", "AVAILABLE", "FULL", "FAULT"}
VALID_SOIL_STATES = {"DRY", "NORMAL", "WET", "UNKNOWN"}
VALID_PUMP_STATES = {"ON", "OFF"}
VALID_LID_STATES = {"OPEN", "CLOSED"}


def valid(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and 0 <= value <= 100
    )


def utc(timestamp):
    if not isinstance(timestamp, datetime):
        return None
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


def expected_supply_state(f1, f2):
    """Return the documented F1/F2 state, or None if either is unknown."""
    if type(f1) is not bool or type(f2) is not bool:
        return None
    if not f1 and not f2:
        return "LOW"
    if f1 and not f2:
        return "AVAILABLE"
    if f1 and f2:
        return "FULL"
    return "FAULT"  # F1 false + F2 true is inconsistent.


def analyse_physical_records(records):
    """Hardware-aware checks. Never infer physical supply percentages."""
    anomalies = []

    def add(severity, sensor, title, message):
        anomalies.append({
            "severity": severity,
            "sensor": sensor,
            "title": title,
            "message": message
        })

    if not records:
        return anomalies

    latest = records[-1]

    # Validate the latest discrete supply inputs and their derived state.
    f1 = latest.get("supply_water_sufficient")
    f2 = latest.get("supply_tank_full")
    f3 = latest.get("roof_tank_full")
    supply_state = latest.get("supply_state")

    if type(f1) is not bool or type(f2) is not bool or type(f3) is not bool:
        add(
            "critical", "Float switches", "Unknown critical float-switch state",
            "F1, F2 and F3 must each be reported as true or false. "
            "Unknown critical switch inputs require local fail-safe protection."
        )

    expected = expected_supply_state(f1, f2)
    if expected is not None and supply_state != expected:
        add(
            "critical", "Supply tank", "Inconsistent supply float-switch state",
            f"F1/F2 imply {expected}, but supply_state reports "
            f"{supply_state!r}. Check switch inputs and firmware mapping."
        )

    if supply_state not in VALID_SUPPLY_STATES:
        add(
            "critical", "Supply tank", "Invalid supply state",
            "The supply_state value is missing or not recognised."
        )
    elif supply_state == "FAULT":
        add(
            "critical", "Supply tank", "Supply float-switch fault",
            "The supply tank inputs indicate an inconsistent or unknown "
            "condition. Both pumps must remain OFF and the collection lid closed."
        )
    elif supply_state == "LOW":
        add(
            "warning", "Supply tank", "Low supply water",
            "F1 indicates insufficient supply water. Both pumps should be OFF."
        )

    # F2 closes the collection lid; it does not independently inhibit pumps.
    if f2 is True and latest.get("lid_status") == "OPEN":
        add(
            "critical", "Collection lid", "Supply overflow interlock violation",
            "F2 indicates the supply tank is full while the lid is commanded OPEN."
        )

    # F3 is the primary roof-full switch. Numeric roof estimates are secondary.
    if f3 is True and latest.get("pump1_status") == "ON":
        add(
            "critical", "Pump 1", "Roof-full interlock violation",
            "F3 indicates the roof tank is full while Pump 1 is reported ON."
        )

    # Preserve actual reported actuator states; flag contradictions, never rewrite them.
    pump1 = latest.get("pump1_status")
    pump2 = latest.get("pump2_status")
    if pump1 not in VALID_PUMP_STATES:
        add("critical", "Pump 1", "Invalid Pump 1 state",
            "Pump 1 commanded state is missing or invalid.")
    if pump2 not in VALID_PUMP_STATES:
        add("critical", "Pump 2", "Invalid Pump 2 state",
            "Pump 2 commanded state is missing or invalid.")

    # Concurrent operation is permitted; evaluate each pump's own
    # demand and the shared safety interlocks independently.

    if f1 is not True and (pump1 == "ON" or pump2 == "ON"):
        add(
            "critical", "Pumps", "Pump command without confirmed supply",
            "F1 is not confirmed sufficient while one or both pumps are ON."
        )

    # Demand is distinct from output. Both demands may operate concurrently.
    refill_required = latest.get("refill_required")
    irrigation_required = latest.get("irrigation_required")
    soil_condition = latest.get("soil_condition")

    if refill_required not in (True, False):
        add(
            "warning", "Roof tank", "Refill demand unavailable",
            "refill_required is missing or is not a boolean."
        )

    if irrigation_required not in (True, False):
        add(
            "warning", "Soil moisture", "Irrigation demand unavailable",
            "irrigation_required is missing or is not a boolean."
        )

    if soil_condition not in VALID_SOIL_STATES:
        add(
            "warning", "Soil moisture", "Invalid soil condition",
            "soil_condition is missing or not recognised."
        )

    if pump2 == "ON":
        if soil_condition not in ("DRY", "NORMAL") or irrigation_required is not True:
            add(
                "critical", "Pump 2", "Pump 2 without irrigation demand",
                "Pump 2 is ON without an active irrigation demand or "
                "with a soil condition that does not permit irrigation."
            )

    # Ultrasonic readings are secondary. A failed reading alone is informational.
    ultrasonic_valid = latest.get("ultrasonic_valid")
    distance = latest.get("ultrasonic_distance_cm")
    roof_level = latest.get("roof_tank_level")

    if ultrasonic_valid is False:
        add(
            "info", "Ultrasonic sensor", "Roof estimate unavailable",
            "The ultrasonic percentage is not validated; raw distance may still be available. F3 remains "
            "the primary roof-full and Pump 1 control input."
        )
    elif ultrasonic_valid is True:
        distance_ok = (
            isinstance(distance, (int, float))
            and not isinstance(distance, bool)
            and isfinite(distance)
            and distance >= 0
        )
        if not distance_ok:
            add(
                "warning", "Ultrasonic sensor", "Validity flag/value mismatch",
                "ultrasonic_valid is true, but the distance is not a valid "
                "finite non-negative number."
            )
        elif roof_level is not None and not valid(roof_level):
            add(
                "warning", "Roof tank", "Invalid ultrasonic percentage estimate",
                "The roof percentage estimate is outside the valid 0–100 range."
            )
    else:
        add(
            "info", "Ultrasonic sensor", "Ultrasonic status unavailable",
            "No validated ultrasonic estimate is available. Continue using F3."
        )

    # Soil percentage is a meaningful relative measurement; apply statistical
    # checks only to valid, continuous soil readings below.
    soil_value = latest.get("soil_moisture")
    if soil_value is not None and not valid(soil_value):
        add(
            "warning", "Soil moisture", "Invalid soil reading",
            "The relative soil-moisture value is not a finite percentage from 0 to 100."
        )

    # Rain/lid states are useful diagnostics, not remote control decisions.
    if latest.get("rain_detected") not in (True, False):
        add(
            "warning", "Rain sensor", "Rain state unavailable",
            "rain_detected is missing or is not a boolean."
        )
    if latest.get("lid_status") not in VALID_LID_STATES:
        add(
            "critical", "Collection lid", "Invalid lid command state",
            "The commanded lid state is missing or invalid."
        )

    # Compare consecutive physical records for state transitions and command evidence.
    if len(records) >= 2:
        previous = records[-2]

        for field, label in (
            ("supply_state", "Supply state"),
            ("soil_condition", "Soil condition"),
            ("roof_tank_full", "F3 roof-full switch"),
            ("supply_water_sufficient", "F1 supply switch"),
            ("supply_tank_full", "F2 supply-full switch"),
        ):
            old = previous.get(field)
            new = latest.get(field)
            if old is not None and new is not None and old != new:
                add(
                    "info", label, f"{label} changed",
                    f"Reported state changed from {old!r} to {new!r}."
                )

        # A commanded Pump 1 ON state with F3 full, or a pump ON state
        # with F1 insufficient, is already flagged above as critical.
        # Keep transitions visible without interpreting commands as feedback.
        for field, label in (
            ("pump1_status", "Pump 1 commanded state"),
            ("pump2_status", "Pump 2 commanded state"),
            ("lid_status", "Collection lid commanded state"),
        ):
            old = previous.get(field)
            new = latest.get(field)
            if old in ("ON", "OFF", "OPEN", "CLOSED") \
                    and new in ("ON", "OFF", "OPEN", "CLOSED") \
                    and old != new:
                add(
                    "info", label, f"{label} changed",
                    f"Reported commanded state changed from {old} to {new}."
                )

    # Telemetry gaps: physical data should arrive approximately every 5 seconds.
    for previous, current in zip(records, records[1:]):
        t0 = utc(previous.get("timestamp"))
        t1 = utc(current.get("timestamp"))
        if t0 is None or t1 is None:
            continue
        gap = (t1 - t0).total_seconds()
        if gap > 30:
            add(
                "warning", "Device", "Telemetry interruption",
                f"A reporting gap of {gap:.0f} seconds was detected."
            )
            break

    # Soil statistical checks only. Supply has no physical percentage;
    # identical float-switch states are normal; roof numeric checks require
    # a validated ultrasonic estimate.
    recent = records[-11:]
    if len(recent) == 11:
        soil_rows = [row.get("soil_moisture") for row in recent]
        timestamps = [utc(row.get("timestamp")) for row in recent]
        continuous = (
            all(valid(value) for value in soil_rows)
            and all(t is not None for t in timestamps)
            and all(
                0 <= (b - a).total_seconds() <= 20
                for a, b in zip(timestamps, timestamps[1:])
            )
        )

        if continuous:
            baseline = median(soil_rows[:-1])
            mad = median(abs(value - baseline) for value in soil_rows[:-1])
            threshold = max(12.0, 6 * 1.4826 * mad)
            if (
                abs(soil_rows[-1] - baseline) >= threshold
                and abs(soil_rows[-1] - soil_rows[-2]) >= 12
            ):
                add(
                    "warning", "Soil moisture", "Sudden soil reading fluctuation",
                    f"Latest relative moisture is {soil_rows[-1]:.1f}%, "
                    f"compared with a recent median of {baseline:.1f}%."
                )

            if (
                abs(soil_rows[-2] - soil_rows[-3]) >= 15
                and abs(soil_rows[-1] - soil_rows[-3]) <= 3
            ):
                add(
                    "warning", "Soil moisture", "Possible transient soil sensor error",
                    "A sudden soil-moisture fluctuation followed by immediate "
                    "recovery was detected."
                )

    # Roof numeric anomaly checks are allowed only for validated ultrasonic samples.
    roof_rows = [
        row for row in records[-11:]
        if row.get("ultrasonic_valid") is True
        and valid(row.get("roof_tank_level"))
    ]
    if len(roof_rows) >= 5:
        levels = [row["roof_tank_level"] for row in roof_rows]
        if levels[-4] - levels[-1] >= 15:
            add(
                "warning", "Roof tank", "Rapid estimated roof-level decrease",
                "The validated secondary ultrasonic estimate decreased rapidly. "
                "Check the sensor reading; F3 remains the primary control input."
            )

    # Sort critical faults first while retaining all reported evidence.
    priority = {"critical": 0, "warning": 1, "info": 2}
    anomalies.sort(key=lambda item: priority.get(item["severity"], 3))
    return anomalies


def analyse_simulator_records(records):
    """Retain the original numeric simulator anomaly logic."""
    anomalies = []

    def add(severity, sensor, title, message):
        anomalies.append({
            "severity": severity,
            "sensor": sensor,
            "title": title,
            "message": message
        })

    if not records:
        return anomalies

    latest = records[-1]

    for field, label in FIELDS.items():
        value = latest.get(field)
        if value is not None and not valid(value):
            add(
                "warning", label, "Invalid sensor reading",
                "The reading is outside the valid percentage range."
            )

    for previous, current in zip(records[-6:], records[-5:]) \
            if len(records) >= 6 else zip(records, records[1:]):
        t0 = utc(previous.get("timestamp"))
        t1 = utc(current.get("timestamp"))
        if t0 is None or t1 is None:
            continue
        gap = (t1 - t0).total_seconds()
        if gap > 30:
            add(
                "warning", "Device", "Telemetry interruption",
                f"A recent reporting gap of {gap:.0f} seconds was detected."
            )
            break

    for field, label in FIELDS.items():
        recent = records[-11:]
        if len(recent) < 11:
            continue
        if not all(valid(row.get(field)) for row in recent):
            continue

        timestamps = [utc(row.get("timestamp")) for row in recent]
        if any(t is None for t in timestamps):
            continue
        if any(
            (b - a).total_seconds() > 20
            for a, b in zip(timestamps, timestamps[1:])
        ):
            continue

        values = [row[field] for row in recent]
        baseline = median(values[:-1])
        mad = median(abs(value - baseline) for value in values[:-1])
        threshold = max(12.0, 6 * 1.4826 * mad)

        if (
            abs(values[-1] - baseline) >= threshold
            and abs(values[-1] - values[-2]) >= 12
        ):
            add(
                "warning", label, "Sudden sensor fluctuation",
                f"Latest reading is {values[-1]:.1f}%, compared with a "
                f"recent median of {baseline:.1f}%. Verify the sensor "
                "and operating conditions."
            )

        if (
            abs(values[-2] - values[-3]) >= 15
            and abs(values[-1] - values[-3]) <= 3
        ):
            add(
                "warning", label, "Possible transient sensor error",
                "A sudden fluctuation followed by immediate recovery was detected."
            )

        if field == "supply_tank_level":
            window = recent[-7:]
            levels = [row[field] for row in window]
            pumps_off = all(
                row.get("pump1_status") == "OFF"
                and row.get("pump2_status") == "OFF"
                for row in window
            )
            declining = sum(
                b < a for a, b in zip(levels, levels[1:])
            ) >= 4
            if pumps_off and declining and levels[0] - levels[-1] >= 8:
                add(
                    "warning", label, "Unexpected water loss",
                    "Supply level decreased while both pumps reported OFF. "
                    "Investigate possible leakage or sensor error."
                )

        if field == "roof_tank_level" and values[-4] - values[-1] >= 15:
            add(
                "warning", label, "Rapid roof tank depletion",
                "Roof tank level decreased rapidly. Check water demand "
                "and sensor accuracy."
            )

        stable = records[-60:]
        if len(stable) >= 60 and all(
            valid(row.get(field)) for row in stable
        ):
            stable_times = [utc(row.get("timestamp")) for row in stable]
            if all(stable_times):
                duration = (stable_times[-1] - stable_times[0]).total_seconds()
                if duration >= 240 and all(
                    row.get(field) == stable[0].get(field) for row in stable
                ):
                    add(
                        "info", label, "Unchanged sensor readings",
                        "Readings have remained identical for several minutes. "
                        "This may be normal or indicate a stagnant sensor."
                    )

    return anomalies


def analyse_records(records, physical=False):
    if physical:
        return analyse_physical_records(records)
    return analyse_simulator_records(records)


def register_anomaly_detection(app, telemetry):

    @app.route("/api/intelligence/anomalies")
    def sensor_anomalies():

        device_id = request.args.get(
            "device_id",
            SIMULATOR_DEVICE_ID
        )

        if device_id not in ALLOWED_DEVICES:
            return jsonify({"error": "Invalid device"}), 400

        latest = telemetry.find_one(
            {"device_id": device_id},
            sort=[("timestamp", -1)]
        )

        if not latest:
            return jsonify({
                "device_id": device_id,
                "status": "no_data",
                "anomaly_count": 0,
                "records_analysed": 0,
                "anomalies": []
            })

        timestamp = utc(latest.get("timestamp"))
        if timestamp is None:
            return jsonify({
                "device_id": device_id,
                "status": "invalid_timestamp",
                "anomaly_count": 0,
                "records_analysed": 0,
                "anomalies": []
            }), 409

        age = (datetime.now(timezone.utc) - timestamp).total_seconds()
        if not 0 <= age <= 20:
            return jsonify({
                "device_id": device_id,
                "status": "offline",
                "anomaly_count": 0,
                "records_analysed": 0,
                "anomalies": []
            })

        physical = (
            device_id == PHYSICAL_DEVICE_ID
            and is_physical_record(latest)
        )

        if device_id == PHYSICAL_DEVICE_ID and not physical:
            return jsonify({
                "device_id": device_id,
                "status": "schema_mismatch",
                "anomaly_count": 0,
                "records_analysed": 0,
                "anomalies": [{
                    "severity": "critical",
                    "sensor": "Device",
                    "title": "Physical telemetry schema mismatch",
                    "message": (
                        "The real device record does not match the required "
                        "physical identity, source and schema version."
                    )
                }]
            }), 409

        simulated = latest.get("simulated") is True

        query = {"device_id": device_id}
        if physical:
            query.update({
                "simulated": False,
                "source": "physical_esp32",
                "schema_version": 2
            })
        else:
            query["simulated"] = simulated

        records = list(
            telemetry.find(query)
            .sort("timestamp", -1)
            .limit(60)
        )
        records.reverse()

        anomalies = analyse_records(records, physical=physical)

        if physical:
            status = "attention" if anomalies else "normal"
        else:
            status = (
                "insufficient_data" if len(records) < 11
                else "attention" if anomalies
                else "normal"
            )

        return jsonify({
            "device_id": device_id,
            "simulated": simulated,
            "physical": physical,
            "status": status,
            "records_analysed": len(records),
            "anomaly_count": len(anomalies),
            "anomalies": anomalies
        })
