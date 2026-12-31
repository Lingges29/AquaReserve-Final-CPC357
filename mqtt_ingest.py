
import json
import os
import math
from pathlib import Path
from datetime import datetime, timezone
from getpass import getpass

import paho.mqtt.client as mqtt
from pymongo import MongoClient


# ============================================================
# AQUARESERVE MQTT CONFIGURATION
# ============================================================

MQTT_HOST = "127.0.0.1"
MQTT_PORT = 1883
MQTT_TOPIC = "aquareserve/telemetry"
MQTT_USER = "aquareserve"

PHYSICAL_DEVICE_ID = "aquareserve-esp32-01"
SIMULATOR_DEVICE_ID = "aquareserve-software-sim"
TEST_DEVICE_ID = "aquareserve-esp32-test"

ALLOWED_DEVICES = {
    PHYSICAL_DEVICE_ID,
    SIMULATOR_DEVICE_ID,
    TEST_DEVICE_ID
}

credentials_dir = os.environ.get("CREDENTIALS_DIRECTORY")

if credentials_dir:
    credentials = json.loads(
        (Path(credentials_dir) / "credentials.json").read_text()
    )
    MQTT_PASSWORD = credentials["mqtt_password"]
else:
    MQTT_PASSWORD = getpass("Enter MQTT password: ")


# ============================================================
# MONGODB CONFIGURATION
# ============================================================

DB_USER = "aquareserve_app"

if credentials_dir:
    DB_PASSWORD = credentials["mongodb_password"]
else:
    DB_PASSWORD = getpass("Enter MongoDB password: ")

mongo = MongoClient(
    host="127.0.0.1",
    port=27017,
    username=DB_USER,
    password=DB_PASSWORD,
    authSource="aquareserve",
    serverSelectionTimeoutMS=5000
)

database = mongo["aquareserve"]
collection = database["telemetry"]

mongo.admin.command("ping")
print("MongoDB connected successfully!")


# ============================================================
# VALIDATION HELPERS
# ============================================================

def is_boolean_or_null(value):
    return value is None or isinstance(value, bool)


def is_percentage(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= 100
    )


def validate_enum(data, field, allowed):
    value = data.get(field)
    return isinstance(value, str) and value in allowed



def validate_physical_payload(data):
    """
    Validate AquaReserve physical ESP32 schema version 2.

    Invalid telemetry is rejected.
    Logical safety contradictions are preserved
    for downstream critical-alert detection.
    """

    errors = []

    def require(condition, message):
        if not condition:
            errors.append(message)

    # --------------------------------------------------------
    # 1. DEVICE IDENTITY AND SCHEMA
    # --------------------------------------------------------

    require(
        data.get("simulated") is False,
        "Physical device must have simulated=false"
    )

    require(
        data.get("source") == "physical_esp32",
        "Invalid physical device source"
    )

    require(
        type(data.get("schema_version")) is int
        and data["schema_version"] == 2,
        "Physical device requires schema_version=2"
    )

    require(
        "command_acks" not in data,
        "Physical telemetry must not contain simulator command acknowledgements"
    )

    # --------------------------------------------------------
    # 2. SUPPLY TANK FLOAT SWITCHES
    # --------------------------------------------------------

    require(
        data.get("supply_tank_level") is None,
        "Physical supply_tank_level must be null"
    )

    for field in (
        "supply_water_sufficient",
        "supply_tank_full",
        "roof_tank_full",
        "refill_required",
        "rain_detected",
        "irrigation_required"
    ):
        require(
            is_boolean_or_null(data.get(field)),
            field + " must be boolean or null"
        )

    require(
        validate_enum(
            data,
            "supply_state",
            {"LOW", "AVAILABLE", "FULL", "FAULT"}
        ),
        "Invalid supply_state"
    )

    # --------------------------------------------------------
    # 3. ROOF TANK AND ULTRASONIC SENSOR
    # --------------------------------------------------------

    roof_level = data.get("roof_tank_level")
    distance = data.get("ultrasonic_distance_cm")
    ultrasonic_valid = data.get("ultrasonic_valid")

    require(
        isinstance(ultrasonic_valid, bool),
        "ultrasonic_valid must be boolean"
    )

    if roof_level is not None:
        require(
            is_percentage(roof_level),
            "Invalid roof_tank_level percentage"
        )

    if distance is not None:
        require(
            isinstance(distance, (int, float))
            and not isinstance(distance, bool)
            and math.isfinite(distance)
            and 2 <= distance <= 400,
            "Invalid ultrasonic distance"
        )

    if ultrasonic_valid is True:

        require(
            is_percentage(roof_level),
            "Valid ultrasonic estimate requires roof_tank_level"
        )

        require(
            isinstance(distance, (int, float))
            and not isinstance(distance, bool)
            and math.isfinite(distance)
            and 2 <= distance <= 400,
            "Valid ultrasonic estimate requires positive distance"
        )

    if ultrasonic_valid is False:

        require(
            roof_level is None,
            "Invalid ultrasonic estimate must not provide roof percentage"
        )

        # Raw echo distance is independent of percentage calibration.
        # The distance was validated above; only the percentage must be null.

    # --------------------------------------------------------
    # 4. SOIL MOISTURE
    # --------------------------------------------------------

    soil = data.get("soil_moisture")

    if soil is not None:
        require(
            is_percentage(soil),
            "Invalid soil_moisture percentage"
        )

    require(
        validate_enum(
            data,
            "soil_condition",
            {"DRY", "NORMAL", "WET", "UNKNOWN"}
        ),
        "Invalid soil_condition"
    )

    # --------------------------------------------------------
    # 5. ACTUATOR COMMAND STATES
    # --------------------------------------------------------

    require(
        validate_enum(
            data,
            "lid_status",
            {"OPEN", "CLOSED"}
        ),
        "Invalid lid_status"
    )

    require(
        validate_enum(
            data,
            "pump1_status",
            {"ON", "OFF"}
        ),
        "Invalid pump1_status"
    )

    require(
        validate_enum(
            data,
            "pump2_status",
            {"ON", "OFF"}
        ),
        "Invalid pump2_status"
    )

    require(
        data.get("operation_mode") == "AUTO",
        "Physical device must operate in AUTO mode"
    )

    # --------------------------------------------------------
    # 6. SAFETY STATUS
    # --------------------------------------------------------

    require(
        isinstance(data.get("low_water_protection"), bool),
        "low_water_protection must be boolean"
    )

    require(
        isinstance(data.get("safety_reason"), str),
        "safety_reason must be a string"
    )

    # --------------------------------------------------------
    # 7. RETURN VALIDATION RESULTS
    # --------------------------------------------------------

    return errors



def validate_payload(data):
    """
    Maintain legacy simulator and test compatibility.
    Apply strict version 2 validation to the real device.
    """

    if not isinstance(data, dict):
        return ["Expected a JSON object"]

    device_id = data.get("device_id")

    if not isinstance(device_id, str):
        return ["Missing or invalid device_id"]

    if device_id not in ALLOWED_DEVICES:
        return ["Unrecognised device_id"]

    if device_id == PHYSICAL_DEVICE_ID:
        return validate_physical_payload(data)

    if device_id == SIMULATOR_DEVICE_ID:
        if data.get("simulated") is not True:
            return ["Software simulator must have simulated=true"]

        if data.get("source") != "software_simulator":
            return ["Invalid software simulator source"]

    # The existing ESP32 test identity retains its legacy
    # payload compatibility. It is not the production device.
    return []


# ============================================================
# MQTT CONNECTION CALLBACK
# ============================================================

def on_connect(client, userdata, flags, reason_code, properties):

    if reason_code == 0:
        print("MQTT connected successfully!")

        client.subscribe(MQTT_TOPIC, qos=1)

        print("Subscribed to:", MQTT_TOPIC)

    else:
        print("MQTT connection failed:", reason_code)


# ============================================================
# RECEIVE AND STORE TELEMETRY
# ============================================================

def on_message(client, userdata, message):

    try:
        payload = message.payload.decode("utf-8")
        data = json.loads(payload)

        errors = validate_payload(data)

        if errors:
            print("Rejected telemetry:")

            for error in errors:
                print(" -", error)

            return

        # Always use the backend reception timestamp.
        # Never trust a device-supplied timestamp.
        data.pop("timestamp", None)

        data["timestamp"] = datetime.now(timezone.utc)
        data["mqtt_topic"] = message.topic

        result = collection.insert_one(data)

        print(
            "Stored telemetry:",
            data["device_id"],
            result.inserted_id
        )

        print("-" * 50)

    except UnicodeDecodeError:
        print("Rejected telemetry: Invalid UTF-8 payload")

    except json.JSONDecodeError:
        print("Rejected telemetry: Invalid JSON")

    except Exception as error:
        print("Error processing telemetry:", error)


# ============================================================
# MQTT CLIENT
# ============================================================

client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    client_id="aquareserve-ingestion"
)

client.username_pw_set(MQTT_USER, MQTT_PASSWORD)

client.on_connect = on_connect
client.on_message = on_message

client.connect(MQTT_HOST, MQTT_PORT, 60)

print("Waiting for AquaReserve sensor data...")

try:
    client.loop_forever()

except KeyboardInterrupt:
    print("\nStopping AquaReserve ingestion...")

finally:
    client.disconnect()
    mongo.close()
