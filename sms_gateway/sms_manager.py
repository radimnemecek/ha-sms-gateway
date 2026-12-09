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

import paho.mqtt.client as mqtt

from gsm import gsm

log = logging.getLogger("sms_gateway")

OPTIONS_FILE = os.environ.get("SMS_GATEWAY_OPTIONS", "/data/options.json")
DEFAULTS = {
    "GSM_Mode": "modem",
    "GSM_Device": "",
    "GSM_PIN": "",
    "GSM_AUTH": "",
    "MQTT_Host": "core-mosquitto",
    "MQTT_Port": 1883,
    "MQTT_User": "",
    "MQTT_Password": "",
    "MQTT_Receive": "sms_received",
    "MQTT_Send": "send_sms",
    "ADDON_Logging": "INFO",
}

stop_event = threading.Event()
exit_code = 0


def load_options() -> dict:
    with open(OPTIONS_FILE, encoding="utf-8") as handle:
        loaded = json.load(handle)
    options = dict(DEFAULTS)
    for key, value in loaded.items():
        if value is not None:
            options[key] = value
    return options


def fatal(message: str):
    global exit_code
    log.error(message)
    exit_code = 1
    stop_event.set()


def main() -> int:
    options = load_options()
    level = getattr(logging, str(options["ADDON_Logging"]).upper(), logging.INFO)
    logging.basicConfig(format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", level=level, stream=sys.stdout)

    send_topic = str(options["MQTT_Send"]).strip()
    recv_topic = str(options["MQTT_Receive"]).strip()
    host = str(options["MQTT_Host"]).strip()
    port = int(options["MQTT_Port"])
    user = str(options["MQTT_User"])
    password = str(options["MQTT_Password"])
    pin = str(options["GSM_PIN"]).strip()
    device = str(options["GSM_Device"]).strip()

    log.info("SMS Gateway starting")
    log.info("... device: %s", device)
    log.info("... SIM PIN: %s", "set" if pin else "not set")
    log.info("... numbers allowed to send SMS to Home Assistant: %s", options["GSM_AUTH"] or "none")
    log.info("... MQTT: %s:%s, user %s, password %s", host, port, user or "(none)",
             "set" if password else "not set")
    log.info("... topic for sending: %s, topic for received SMS: %s", send_topic, recv_topic)

    if str(options["GSM_Mode"]) != "modem":
        log.warning("GSM_Mode '%s' is not supported, using 'modem'", options["GSM_Mode"])
    if not device:
        log.error("GSM_Device is not set")
        return 1

    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if user:
        client.username_pw_set(user, password or None)

    def on_sms(number: str, text: str):
        client.publish(recv_topic, json.dumps({"from": number, "txt": text}), qos=1)

    gateway = gsm(device, pin, str(options["GSM_AUTH"]), on_sms, fatal)

    def on_connect(_client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            log.error("MQTT broker refused the connection: %s (check MQTT_User and MQTT_Password)", reason_code)
            return
        log.info("Connected to MQTT, waiting for requests on topic '%s'", send_topic)
        client.subscribe(send_topic, qos=1)

    def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
        if not stop_event.is_set():
            log.warning("MQTT connection lost (%s), reconnecting", reason_code)

    def on_message(_client, _userdata, msg):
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

    client.reconnect_delay_set(min_delay=1, max_delay=30)
    while not stop_event.is_set():
        try:
            client.connect(host, port, keepalive=60)
            break
        except (OSError, ValueError) as err:
            log.error("Cannot reach MQTT broker %s:%s (%s), next try in 10 s", host, port, err)
            stop_event.wait(10)
    client.loop_start()

    stop_event.wait()
    log.info("Stopping SMS Gateway")
    gateway.stop()
    time.sleep(0.2)   # let the last message leave
    client.disconnect()
    client.loop_stop()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
