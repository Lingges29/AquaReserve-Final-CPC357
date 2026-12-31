from datetime import datetime, timezone
from math import isfinite
from flask import request, jsonify


PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"

SIMULATOR_DEVICE_ID = "aquareserve-software-sim"
TEST_DEVICE_ID = "aquareserve-esp32-test"

ALLOWED_DEVICES = {
    PHYSICAL_DEVICE_ID,
    SIMULATOR_DEVICE_ID,
    TEST_DEVICE_ID
}


# ============================================================
# COMMON VALIDATION
# ============================================================

def valid_percentage(value):

    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and 0 <= value <= 100
    )


def normalise_timestamp(timestamp):

    if not isinstance(timestamp, datetime):
        return None

    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)

    return timestamp


def is_physical_device(record):

    return (
        record is not None
        and record.get("device_id") == PHYSICAL_DEVICE_ID
        and record.get("simulated") is False
        and record.get("source") == "physical_esp32"
        and record.get("schema_version") == 2
    )


def is_recent(record, max_age=20):

    timestamp = normalise_timestamp(
        record.get("timestamp")
    )

    if timestamp is None:
        return False

    age = (
        datetime.now(timezone.utc) - timestamp
    ).total_seconds()

    return 0 <= age <= max_age


# ============================================================
# PHYSICAL ESP32 INTELLIGENCE
# ============================================================

def analyse_physical_device(latest):

    insights = []

    def add(severity, title, message):
        insights.append({
            "severity": severity,
            "title": title,
            "message": message
        })

    # F1: supply-water-sufficient switch.
    # F2: supply-tank-full switch.
    # F3: roof-tank-full switch.
    f1 = latest.get("supply_water_sufficient")
    f2 = latest.get("supply_tank_full")
    f3 = latest.get("roof_tank_full")

    supply_state = latest.get("supply_state")
    refill_required = latest.get("refill_required")
    pump1 = latest.get("pump1_status")
    pump2 = latest.get("pump2_status")
    lid = latest.get("lid_status")
    soil_condition = latest.get("soil_condition")
    irrigation_required = latest.get("irrigation_required")
    rain = latest.get("rain_detected")

    # Critical switch validation.
    switches = {
        "F1 supply-water switch": f1,
        "F2 supply-full switch": f2,
        "F3 roof-full switch": f3
    }
    missing = [
        name for name, value in switches.items()
        if type(value) is not bool
    ]
    if missing:
        add(
            "critical",
            "Critical float-switch state unavailable",
            "Missing or invalid switch states: " + ", ".join(missing)
            + ". Hardware automation must fail safe."
        )

    if supply_state not in ("LOW", "AVAILABLE", "FULL", "FAULT"):
        add(
            "critical",
            "Unknown supply-tank state",
            "The supply-tank state is missing or unrecognised. "
            "Verify F1 and F2."
        )

    if type(f1) is bool and type(f2) is bool:
        if f1 is False and f2 is True:
            add(
                "critical",
                "Inconsistent supply float switches",
                "F1 indicates insufficient water while F2 indicates "
                "a full tank. Check the switches and wiring."
            )

        expected = (
            "LOW" if not f1 and not f2
            else "FULL" if f1 and f2
            else "AVAILABLE"
        )
        if supply_state != expected:
            add(
                "critical",
                "Supply-state mismatch",
                "The reported supply_state does not agree with "
                "the F1/F2 switch combination."
            )

    if supply_state == "FAULT":
        add(
            "critical",
            "Supply tank sensor fault",
            "The supply float-switch inputs indicate a fault. "
            "Affected pump outputs must remain OFF."
        )
    elif supply_state == "LOW":
        add(
            "warning",
            "Low supply water",
            "F1 indicates insufficient supply water. Both pumps "
            "must remain OFF until sufficient water is detected."
        )
    elif supply_state == "FULL":
        add(
            "success",
            "Supply tank full",
            "F2 indicates that the supply tank has reached its "
            "full level. The collection lid should be closed."
        )
    elif supply_state == "AVAILABLE":
        add(
            "success",
            "Supply water available",
            "F1 indicates sufficient water is available."
        )

    # F1 inhibits both pumps. F2 closes the lid but does not
    # independently inhibit either pump.
    if f1 is False and (pump1 == "ON" or pump2 == "ON"):
        add(
            "critical",
            "Pump operating during low-water condition",
            "F1 indicates insufficient supply water while a pump "
            "is ON. Both pumps must be OFF."
        )

    if f2 is True and lid == "OPEN":
        add(
            "critical",
            "Supply overflow protection violation",
            "F2 indicates a full supply tank while the collection "
            "lid is OPEN. The lid must be closed."
        )

    # F3 is the primary roof-full control input.
    if f3 is True:
        add(
            "success",
            "Roof tank full",
            "F3 indicates that the roof tank is full. Pump 1 "
            "must remain OFF."
        )
        if pump1 == "ON":
            add(
                "critical",
                "Roof tank overflow protection violation",
                "F3 indicates a full roof tank while Pump 1 is ON."
            )
    elif f3 is False:
        if refill_required is True and f1 is True:
            add(
                "info",
                "Roof tank refill required",
                "F3 indicates that the roof tank is not full and "
                "supply water is available for Pump 1."
            )
        elif refill_required is True and f1 is False:
            add(
                "warning",
                "Roof tank refill restricted",
                "The roof tank requires water, but F1 indicates "
                "insufficient supply water."
            )
        elif refill_required is not False:
            add(
                "warning",
                "Roof refill request unavailable",
                "The refill_required state is missing or invalid."
            )

    # Equal priority: both pumps may run when both demands are active.
    if (
        pump1 == "ON" and pump2 == "ON"
        and f1 is True and type(f2) is bool and f3 is False
        and supply_state == ("FULL" if f2 else "AVAILABLE")
        and refill_required is True and irrigation_required is True
        and soil_condition in ("DRY", "NORMAL")
        and latest.get("low_water_protection") is False
    ):
        add(
            "info",
            "Simultaneous pump operation",
            "Roof refill and irrigation are both active. Each pump "
            "has its own stop condition and runtime budget."
        )

    if pump1 == "ON" and (f1 is False or f3 is True):
        add(
            "critical",
            "Pump 1 interlock violation",
            "Pump 1 is ON despite insufficient supply water or "
            "an activated roof-full switch."
        )

    if pump2 == "ON":
        if f1 is not True:
            add(
                "critical",
                "Pump 2 supply interlock violation",
                "Pump 2 is ON without confirmed sufficient supply "
                "water from F1."
            )
        if soil_condition not in ("DRY", "NORMAL") or irrigation_required is not True:
            add(
                "critical",
                "Pump 2 irrigation interlock violation",
                "Pump 2 is ON without an active irrigation demand or "
                "with a soil condition that does not permit irrigation."
            )

    if pump1 not in ("ON", "OFF"):
        add(
            "critical",
            "Pump 1 state unavailable",
            "The Pump 1 state is missing or invalid."
        )
    if pump2 not in ("ON", "OFF"):
        add(
            "critical",
            "Pump 2 state unavailable",
            "The Pump 2 state is missing or invalid."
        )

    # Ultrasonic is secondary monitoring only; invalid data is
    # informational and must not override F3 or float-based refill.
    ultrasonic_valid = latest.get("ultrasonic_valid")
    distance = latest.get("ultrasonic_distance_cm")
    roof_level = latest.get("roof_tank_level")

    if ultrasonic_valid is False:
        add(
            "info",
            "Roof percentage unavailable",
            "The ultrasonic percentage is not validated; raw distance may still be available. F3 remains "
            "the primary roof-full control input."
        )
    elif ultrasonic_valid is True:
        if (
            isinstance(distance, (int, float))
            and not isinstance(distance, bool)
            and isfinite(distance)
            and distance >= 0
            and valid_percentage(roof_level)
        ):
            add(
                "info",
                "Secondary roof measurement available",
                f"The validated ultrasonic estimate is "
                f"{roof_level:.1f}%. F3 remains the primary "
                "roof-full control input."
            )
        else:
            add(
                "info",
                "Ultrasonic reading invalid",
                "The ultrasonic measurement cannot be used. "
                "Continue using the float switches."
            )
    else:
        add(
            "info",
            "Ultrasonic status unavailable",
            "No validated ultrasonic measurement is available. "
            "Float-switch control remains authoritative."
        )

    # Soil demand uses firmware hysteresis: DRY starts demand;
    # WET clears demand; NORMAL retains the firmware state.
    if soil_condition == "DRY":
        if irrigation_required is True:
            if f1 is True:
                add(
                    "info",
                    "Irrigation demand available",
                    "The soil is dry and supply water is available. "
                    "Pump 2 may operate independently of Pump 1, "
                    "subject to local hardware interlocks."
                )
            elif f1 is False:
                add(
                    "warning",
                    "Irrigation suspended",
                    "The soil is dry, but F1 indicates insufficient "
                    "supply water. Pump 2 must remain OFF."
                )
            else:
                add(
                    "critical",
                    "Irrigation supply state unknown",
                    "Soil irrigation demand exists, but F1 "
                    "availability cannot be confirmed."
                )
        else:
            add(
                "warning",
                "Dry-soil demand state mismatch",
                "Soil is DRY, but irrigation_required is not true. "
                "Verify the firmware demand state."
            )
    elif soil_condition == "NORMAL":
        add(
            "success",
            "Soil moisture normal",
            "The soil sensor indicates normal moisture conditions."
        )
    elif soil_condition == "WET":
        add(
            "success",
            "Soil moisture sufficient",
            "The soil sensor indicates wet conditions. Irrigation "
            "demand should be cleared."
        )
    elif soil_condition == "UNKNOWN":
        add(
            "warning",
            "Soil condition unavailable",
            "Soil moisture cannot currently be classified."
        )
    else:
        add(
            "warning",
            "Invalid soil condition",
            "The soil condition is missing or not recognised."
        )

    if irrigation_required not in (True, False):
        add(
            "warning",
            "Irrigation demand unavailable",
            "The firmware has not provided a valid irrigation "
            "demand state."
        )

    if soil_condition == "WET" and irrigation_required is True:
        add(
            "warning",
            "Soil demand state mismatch",
            "Irrigation is reported as required despite reaching "
            "the wet-soil stop threshold. Verify soil hysteresis logic."
        )

    # Rain and collection lid.
    if rain is True:
        if f2 is True:
            add(
                "info",
                "Rain detected; supply tank full",
                "Rain is detected, but F2 indicates the supply tank "
                "is full. The collection lid must remain closed."
            )
        elif lid == "OPEN":
            add(
                "info",
                "Rainwater collection active",
                "Rain is detected and the collection lid is OPEN."
            )
        elif lid == "CLOSED":
            add(
                "info",
                "Rain detected; collection lid closed",
                "Rain is detected, but the collection lid is CLOSED. "
                "Check the other safety conditions."
            )
        else:
            add(
                "warning",
                "Collection lid state unavailable",
                "Rain is detected, but the lid position is unknown."
            )
    elif rain is False:
        add(
            "info",
            "No rainfall detected",
            "The rain sensor currently reports no rainfall."
        )
    else:
        add(
            "warning",
            "Rain sensor state unavailable",
            "The rain sensor has not provided a valid state."
        )

    if lid not in ("OPEN", "CLOSED"):
        add(
            "critical",
            "Collection lid state invalid",
            "The collection lid state is missing or invalid. "
            "The hardware should command the lid closed."
        )

    # Hardware protection state.
    protection = latest.get("low_water_protection")
    if protection is True:
        add(
            "warning",
            "Low-water protection active",
            latest.get("safety_reason")
            or "The hardware has activated low-water protection."
        )
    elif protection is not False:
        add(
            "critical",
            "Protection state unavailable",
            "The hardware protection state is missing or invalid."
        )

    safety_reason = latest.get("safety_reason")
    if isinstance(safety_reason, str) and safety_reason.strip():
        add(
            "warning",
            "Hardware safety message",
            safety_reason
        )

    if latest.get("operation_mode") not in ("AUTO", "MANUAL"):
        add(
            "warning",
            "Operation mode unavailable",
            "The current hardware operating mode cannot be confirmed."
        )

    priority = {
        "critical": 0,
        "warning": 1,
        "info": 2,
        "success": 3
    }

    insights.sort(
        key=lambda item: priority[item["severity"]]
    )

    return insights


# ============================================================
# EXISTING SOFTWARE SIMULATOR INTELLIGENCE
# ============================================================

def analyse_simulator(latest):

    supply = latest.get("supply_tank_level")
    roof = latest.get("roof_tank_level")
    soil = latest.get("soil_moisture")
    rain = latest.get("rain_detected")

    pump1 = latest.get("pump1_status")
    pump2 = latest.get("pump2_status")
    lid = latest.get("lid_status")

    insights = []

    def add(severity, title, message):

        insights.append({
            "severity": severity,
            "title": title,
            "message": message
        })

    # Water availability

    if valid_percentage(supply):

        if (
            supply <= 15
            or latest.get("low_water_protection") is True
        ):

            add(
                "critical",
                "Low-water protection",
                "Water availability is insufficient or recovery "
                "is pending. Preserve remaining stored water."
            )

        elif supply < 25:

            add(
                "warning",
                "Limited water availability",
                "Supply tank is below 25%. Avoid unnecessary "
                "water usage."
            )

        elif supply >= 90:

            add(
                "warning",
                "Supply tank nearly full",
                "Available rainwater storage capacity is limited."
            )

    else:

        add(
            "warning",
            "Supply reading unavailable",
            "Water availability cannot be evaluated."
        )

    # Roof tank management

    if valid_percentage(roof) and roof <= 35:

        if valid_percentage(supply) and supply >= 25:

            add(
                "info",
                "Roof tank refill required",
                "Roof tank level is low. " +
                (
                    "Water transfer is currently active."
                    if pump1 == "ON"
                    else "Sufficient supply is available for a refill."
                )
            )

        else:

            add(
                "warning",
                "Roof tank refill restricted",
                "Roof tank requires water, but supply availability "
                "is insufficient or unknown."
            )

    # Irrigation intelligence

    if valid_percentage(soil):

        if soil <= 30:

            if valid_percentage(supply) and supply >= 25:

                add(
                    "info",
                    "Soil requires irrigation",
                    "Soil moisture is low. " +
                    (
                        "Irrigation is currently active."
                        if pump2 == "ON"
                        else "Stored water is available for irrigation."
                    )
                )

            else:

                add(
                    "warning",
                    "Irrigation should be delayed",
                    "Soil is dry, but sufficient water availability "
                    "has not been established."
                )

        elif soil >= 60:

            add(
                "success",
                "Irrigation not required",
                "Soil moisture has reached the target range."
            )

    else:

        add(
            "warning",
            "Soil reading unavailable",
            "Irrigation requirements cannot be evaluated."
        )

    # Rainwater harvesting

    if rain is True and valid_percentage(supply):

        if supply < 85:

            add(
                "info",
                "Rainwater harvesting opportunity",
                "Rain is detected and storage capacity is available. "
                +
                (
                    "Collection lid is open."
                    if lid == "OPEN"
                    else "Collection lid is currently closed."
                )
            )

    # Normal conditions

    if not insights:

        add(
            "success",
            "Operating conditions normal",
            "No immediate issue was detected using the "
            "configured simulation thresholds."
        )

    priority = {
        "critical": 0,
        "warning": 1,
        "info": 2,
        "success": 3
    }

    insights.sort(
        key=lambda item: priority[item["severity"]]
    )

    return insights


# ============================================================
# API REGISTRATION
# ============================================================

def register_intelligence(app, telemetry):

    @app.route("/api/intelligence/insights")
    def intelligent_insights():

        device_id = request.args.get(
            "device_id",
            SIMULATOR_DEVICE_ID
        )

        if device_id not in ALLOWED_DEVICES:

            return jsonify({
                "error": "Invalid device"
            }), 400

        latest = telemetry.find_one(
            {"device_id": device_id},
            sort=[("timestamp", -1)]
        )

        if not latest:

            return jsonify({
                "device_id": device_id,
                "online": False,
                "insights": [{
                    "severity": "warning",
                    "title": "No sensor data",
                    "message": "Waiting for device telemetry."
                }]
            })

        if not is_recent(latest):

            return jsonify({
                "device_id": device_id,
                "online": False,
                "insights": [{
                    "severity": "warning",
                    "title": "Device offline",
                    "message": (
                        "Recommendations paused because "
                        "sensor data is outdated."
                    )
                }]
            })

        simulated = latest.get("simulated") is True

        if is_physical_device(latest):

            insights = analyse_physical_device(latest)

            return jsonify({
                "device_id": device_id,
                "online": True,
                "simulated": False,
                "physical": True,
                "timestamp": normalise_timestamp(
                    latest["timestamp"]
                ).isoformat(),
                "insights": insights
            })

        if simulated:

            insights = analyse_simulator(latest)

            return jsonify({
                "device_id": device_id,
                "online": True,
                "simulated": True,
                "physical": False,
                "timestamp": normalise_timestamp(
                    latest["timestamp"]
                ).isoformat(),
                "insights": insights
            })

        # Physical-looking records that do not satisfy the
        # complete schema must not be treated as simulator data.

        return jsonify({
            "device_id": device_id,
            "online": True,
            "simulated": False,
            "physical": False,
            "insights": [{
                "severity": "warning",
                "title": "Device schema not recognised",
                "message": (
                    "The latest telemetry does not match the "
                    "supported physical-device or simulator "
                    "schema. Intelligent recommendations "
                    "have been withheld."
                )
            }]
        })
