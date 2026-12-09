"""
SMS Gateway: bridge between a USB GSM modem and MQTT.

MIT License - Copyright (c) 2023-2026 Helios (original author of sms_gateway),
see the LICENSE file. Reworked in this fork: settings are read straight from
the add-on options, secrets are not logged, the MQTT connection is restored
after an outage and wrong requests no longer stop the add-on.
"""

import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request

import paho.mqtt.client as mqtt

from gsm import gsm, USSD_RE
from ha_entities import Entities, STATUS_TOPIC, CREDIT_COMMAND_TOPIC

log = logging.getLogger("sms_gateway")

OPTIONS_FILE = os.environ.get("SMS_GATEWAY_OPTIONS", "/data/options.json")
SUPERVISOR_URL = os.environ.get("SMS_GATEWAY_SUPERVISOR", "http://supervisor")
DEFAULTS = {
    "gsm_device": "",
    "gsm_pin": "",
    "allowed_numbers": "",
    "mqtt_host": "core-mosquitto",
    "mqtt_port": 1883,
    "mqtt_username": "",
    "mqtt_password": "",
    "mqtt_send_topic": "send_sms",
    "mqtt_receive_topic": "sms_received",
    "log_level": "info",
    "entities": True,
    "credit_ussd_code": "",
    "credit_check_hours": 24,
}
# option names used up to version 1.3.x -> today's names
LEGACY = {
    "GSM_Device": "gsm_device",
    "GSM_PIN": "gsm_pin",
    "GSM_AUTH": "allowed_numbers",
    "MQTT_Host": "mqtt_host",
    "MQTT_Port": "mqtt_port",
    "MQTT_User": "mqtt_username",
    "MQTT_Password": "mqtt_password",
    "MQTT_Send": "mqtt_send_topic",
    "MQTT_Receive": "mqtt_receive_topic",
    "ADDON_Logging": "log_level",
}
LEGACY_DROPPED = ("GSM_Mode",)

stop_event = threading.Event()
exit_code = 0


def _clean(key: str, value):
    if key in ("mqtt_port", "credit_check_hours"):
        return int(value)
    if key == "entities":
        return bool(value)
    if key == "log_level":
        return str(value).strip().lower()
    return str(value)


def resolve_options(loaded: dict):
    """Returns (options under today's names, True when old names were found).

    An old-name value is used unless the new-name option was already changed
    from its default - then the user has clearly set the new one."""
    options = dict(DEFAULTS)
    for key in DEFAULTS:
        if loaded.get(key) is not None:
            options[key] = _clean(key, loaded[key])
    legacy_found = any(key in loaded for key in list(LEGACY) + list(LEGACY_DROPPED))
    for old, new in LEGACY.items():
        if loaded.get(old) is None:
            continue
        if options[new] == DEFAULTS[new]:
            options[new] = _clean(new, loaded[old])
    return options, legacy_found


def load_options():
    with open(OPTIONS_FILE, encoding="utf-8") as handle:
        return resolve_options(json.load(handle))


def migrate_options(options: dict) -> bool:
    """Store the settings under today's names through the Supervisor, so the
    old names disappear from the add-on's configuration. Never fatal."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        log.warning("Settings still use the old option names and cannot be converted "
                    "automatically (no access to the Supervisor). They keep working.")
        return False
    payload = {key: value for key, value in options.items() if not (key == "gsm_device" and not value)}
    request = urllib.request.Request(
        SUPERVISOR_URL + "/addons/self/options",
        data=json.dumps({"options": payload}).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.loads(response.read().decode("utf-8") or "{}")
        if answer.get("result", "ok") != "ok":
            raise ValueError(str(answer.get("message", answer))[:300])
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:300]
        log.warning("Could not convert the settings to the new option names (%s %s). "
                    "The old ones keep working; it will be tried again at the next start.", err.code, detail)
        return False
    except (OSError, ValueError) as err:
        log.warning("Could not convert the settings to the new option names (%s). "
                    "The old ones keep working; it will be tried again at the next start.", err)
        return False
    log.info("Settings were converted to the new option names (see the Configuration tab). Nothing else changed.")
    return True


def fatal(message: str):
    global exit_code
    log.error(message)
    exit_code = 1
    stop_event.set()


def main() -> int:
    options, legacy_found = load_options()
    level = getattr(logging, options["log_level"].upper(), logging.INFO)
    logging.basicConfig(format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", level=level, stream=sys.stdout)

    send_topic = options["mqtt_send_topic"].strip()
    recv_topic = options["mqtt_receive_topic"].strip()
    host = options["mqtt_host"].strip()
    port = options["mqtt_port"]
    user = options["mqtt_username"]
    password = options["mqtt_password"]
    pin = options["gsm_pin"].strip()
    device = options["gsm_device"].strip()
    allowed = options["allowed_numbers"]

    log.info("SMS Gateway starting")
    log.info("... device: %s", device or "(not set)")
    log.info("... SIM PIN: %s", "set" if pin else "not set")
    log.info("... numbers allowed to send SMS to Home Assistant: %s", allowed or "none")
    log.info("... MQTT: %s:%s, user %s, password %s", host, port, user or "(none)",
             "set" if password else "not set")
    log.info("... topic for sending: %s, topic for received SMS: %s", send_topic, recv_topic)

    credit_code = "".join(options["credit_ussd_code"].split())
    if credit_code and not USSD_RE.match(credit_code):
        log.error("The code for checking credit '%s' does not look like *104*#, credit will not be checked",
                  credit_code)
        credit_code = ""
    credit_every = max(1, options["credit_check_hours"]) * 3600
    log.info("... entities in Home Assistant: %s, credit check: %s",
             "on" if options["entities"] else "off",
             "%s every %s h" % (credit_code, options["credit_check_hours"]) if credit_code else "off")

    if not device:
        log.error("No modem selected. Choose the modem's serial port in the add-on configuration (gsm_device).")
        return 1

    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if user:
        client.username_pw_set(user, password or None)
    client.will_set(STATUS_TOPIC, "offline", qos=1, retain=True)

    entities = Entities(lambda topic, payload, retain: client.publish(topic, payload, qos=1, retain=retain),
                        options["entities"], os.environ.get("BUILD_VERSION", ""), bool(credit_code))

    def on_sms(number: str, text: str):
        client.publish(recv_topic, json.dumps({"from": number, "txt": text}), qos=1)
        if number != "USSD":
            entities.sms_received(number, text)

    def on_event(kind: str, data: dict):
        if kind == "status":
            entities.modem_status(data["csq"], data["creg"])
        elif kind == "sent":
            entities.sms_sent(data["number"], data["text"], data["ok"])
        elif kind == "ussd" and credit_code and data["code"] == credit_code:
            entities.credit_answer(data["text"])

    gateway = gsm(device, pin, allowed, on_sms, fatal)
    gateway.OnEvent = on_event

    def on_connect(_client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            log.error("MQTT broker refused the connection: %s (check the MQTT user name and password)", reason_code)
            return
        log.info("Connected to MQTT, waiting for requests on topic '%s'", send_topic)
        client.subscribe(send_topic, qos=1)
        if credit_code:
            client.subscribe(CREDIT_COMMAND_TOPIC, qos=1)
        entities.announce()

    def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
        if not stop_event.is_set():
            log.warning("MQTT connection lost (%s), reconnecting", reason_code)

    def on_message(_client, _userdata, msg):
        if msg.topic == CREDIT_COMMAND_TOPIC:
            if credit_code:
                gateway.sendUssd(credit_code)
            return
        try:
            request = json.loads(msg.payload)
            if "ussd" in request:
                gateway.sendUssd(request["ussd"])
                return
            number = request["to"]
            text = request["txt"]
        except (ValueError, KeyError, TypeError):
            log.error('Request ignored, expected JSON like {"to": "+420123456789", "txt": "text"} '
                      'or {"ussd": "*104*#"}, got: %r', msg.payload[:200])
            return
        gateway.sendSmsToNumber(number, text if isinstance(text, str) else str(text))

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    if not gateway.start():
        return 1
    if legacy_found:
        migrate_options(options)

    client.reconnect_delay_set(min_delay=1, max_delay=30)
    while not stop_event.is_set():
        try:
            client.connect(host, port, keepalive=60)
            break
        except (OSError, ValueError) as err:
            log.error("Cannot reach MQTT broker %s:%s (%s), next try in 10 s", host, port, err)
            stop_event.wait(10)
    client.loop_start()

    next_credit = time.monotonic() + 20          # first check shortly after start
    while not stop_event.wait(5):
        if credit_code and time.monotonic() >= next_credit:
            next_credit = time.monotonic() + credit_every
            gateway.sendUssd(credit_code)
    log.info("Stopping SMS Gateway")
    gateway.stop()
    client.publish(STATUS_TOPIC, "offline", qos=1, retain=True)
    time.sleep(0.3)   # let the last message leave
    client.disconnect()
    client.loop_stop()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
