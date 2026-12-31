import os
from pathlib import Path
import json
import random
import time
from queue import Queue
from getpass import getpass
import paho.mqtt.client as mqtt

DEVICE_ID = "aquareserve-software-sim"
TOPIC = "aquareserve/telemetry"
CONTROL_TOPIC = "aquareserve/simulation/control"

SUPPLY_LOW = 15
SUPPLY_RECOVERY = 25
SUPPLY_FULL = 90
LID_RECOVERY = 85

ROOF_LOW = 35
ROOF_FULL = 90

SOIL_DRY = 30
SOIL_WET = 60

commands = Queue()

state = {
    "device_id": DEVICE_ID,
    "source": "software_simulator",
    "simulated": True,
    "rain_detected": False,
    "supply_tank_level": 65.0,
    "roof_tank_level": 30.0,
    "soil_moisture": 25.0,
    "lid_status": "CLOSED",
    "pump1_status": "OFF",
    "pump2_status": "OFF",
    "operation_mode": "AUTO",
    "low_water_protection": False,
    "safety_reason": ""
}

supply_blocked = False
lid_blocked = False


def clamp(value):
    return round(max(0, min(100, value)), 1)


def on_connect(client, userdata, flags, reason_code, properties):
    print("MQTT connection:", reason_code)

    if not reason_code.is_failure:
        client.subscribe(CONTROL_TOPIC, qos=1)


def on_message(client, userdata, msg):
    try:
        data = json.loads(msg.payload.decode())

        if not isinstance(data, dict):
            return

        if data.get("simulated") is not True:
            return

        if data.get("device_id") != DEVICE_ID:
            return

        commands.put(data)

    except Exception as error:
        print("Command error:", error)


def process_commands():

    processed = []


    while not commands.empty():

        data = commands.get_nowait()
        command = data.get("command")
        value = data.get("value")

        if isinstance(data.get("command_id"), str):
            processed.append(data)


        if command == "SET_MODE" and value in ("AUTO", "MANUAL"):
            state["operation_mode"] = value
            state["pump1_status"] = "OFF"
            state["pump2_status"] = "OFF"

        elif state["operation_mode"] == "MANUAL":

            if command == "SET_PUMP1" and value in ("ON", "OFF"):
                state["pump1_status"] = value

            elif command == "SET_PUMP2" and value in ("ON", "OFF"):
                state["pump2_status"] = value

            elif command == "SET_LID" and value in ("OPEN", "CLOSED"):
                state["lid_status"] = value



    return processed


def create_acknowledgements(processed):

    fields = {
        "SET_MODE": "operation_mode",
        "SET_PUMP1": "pump1_status",
        "SET_PUMP2": "pump2_status",
        "SET_LID": "lid_status"
    }

    acknowledgements = []

    for command in processed:

        action = command.get("command")
        value = command.get("value")
        field = fields.get(action)

        actual = state.get(field)

        acknowledgements.append({
            "command_id": command.get("command_id"),
            "command": action,
            "requested_value": value,
            "actual_value": actual,
            "status": "applied" if field and actual == value
                      else "not_applied",
            "reason": "" if field and actual == value
                      else state.get("safety_reason")
                      or "Requested state not reached"
        })

    return acknowledgements


def apply_automation():


    global supply_blocked, lid_blocked

    supply = state["supply_tank_level"]
    roof = state["roof_tank_level"]
    soil = state["soil_moisture"]
    rain = state["rain_detected"]

    # Low-water protection with hysteresis
    if supply <= SUPPLY_LOW:
        supply_blocked = True

    elif supply >= SUPPLY_RECOVERY:
        supply_blocked = False

    # Collection tank overflow protection
    if supply >= SUPPLY_FULL:
        lid_blocked = True

    elif supply <= LID_RECOVERY:
        lid_blocked = False

    if state["operation_mode"] == "AUTO":

        # Rainwater collection
        state["lid_status"] = (
            "OPEN" if rain and not lid_blocked
            else "CLOSED"
        )

        # Pump 1: Transfer water to roof tank
        if roof <= ROOF_LOW:
            state["pump1_status"] = "ON"

        elif roof >= ROOF_FULL:
            state["pump1_status"] = "OFF"

        # Pump 2: Irrigation
        if soil <= SOIL_DRY:
            state["pump2_status"] = "ON"

        elif soil >= SOIL_WET:
            state["pump2_status"] = "OFF"

    # Protection applies in AUTO and MANUAL modes
    reasons = []

    if supply_blocked:
        state["pump1_status"] = "OFF"
        state["pump2_status"] = "OFF"
        reasons.append("Low supply tank level")

    if roof >= ROOF_FULL:
        state["pump1_status"] = "OFF"
        reasons.append("Roof tank full")

    if soil >= SOIL_WET:
        state["pump2_status"] = "OFF"

    if lid_blocked:
        state["lid_status"] = "CLOSED"
        reasons.append("Supply tank full")

    state["low_water_protection"] = supply_blocked
    state["safety_reason"] = "; ".join(reasons)


def simulate_environment():

    supply_change = 0
    roof_change = -0.8
    soil_change = -0.7

    # Rainwater collection
    if state["rain_detected"] and state["lid_status"] == "OPEN":
        supply_change += 3.0

    # Water transfer
    if state["pump1_status"] == "ON":
        supply_change -= 2.0
        roof_change += 2.0

    # Irrigation
    if state["pump2_status"] == "ON":
        supply_change -= 1.0
        soil_change += 3.0

    state["supply_tank_level"] = clamp(
        state["supply_tank_level"] + supply_change
    )

    state["roof_tank_level"] = clamp(
        state["roof_tank_level"] + roof_change
    )

    state["soil_moisture"] = clamp(
        state["soil_moisture"] + soil_change
        + random.uniform(-0.3, 0.3)
    )


client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    client_id=DEVICE_ID
)

client.username_pw_set(
    "aquareserve_simulator",
    (
        (Path(os.environ["CREDENTIALS_DIRECTORY"])
         / "simulator-password").read_text()
        if "CREDENTIALS_DIRECTORY" in os.environ
        else getpass("Enter simulator MQTT password: ")
    )
)

client.on_connect = on_connect
client.on_message = on_message

client.connect("127.0.0.1", 1883, 60)
client.loop_start()

counter = 0

try:
    print("AquaReserve automatic simulator started!")

    while True:

        if not client.is_connected():
            time.sleep(1)
            continue

        # Apply environment changes from previous actuator state
        if counter > 0:
            simulate_environment()

        # Alternate rainfall approximately every 60 seconds
        state["rain_detected"] = (counter // 12) % 2 == 1

        processed = process_commands()
        apply_automation()

        state["command_acks"] = create_acknowledgements(processed)

        message = json.dumps(state)

        result = client.publish(
            TOPIC,
            message,
            qos=1
        )

        result.wait_for_publish(timeout=5)

        if result.is_published():
            print("Published:", message, flush=True)

        counter += 1
        time.sleep(5)

except KeyboardInterrupt:
    print("\nSimulator stopped.")

finally:
    client.disconnect()
    client.loop_stop()
