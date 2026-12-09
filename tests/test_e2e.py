"""
End-to-end test: real Mosquitto broker + the add-on's main program + simulated
modem. Checks sending, receiving and that the add-on recovers after the broker
restarts. Run inside the add-on image with mosquitto installed (see README).
"""

import http.server
import json
import os
import threading
import subprocess
import sys
import tempfile
import time

import paho.mqtt.client as mqtt

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_gsm import FakeModem, gsm_bytes, wait_for  # noqa: E402

APP = os.environ.get("SMS_GATEWAY_APP", os.path.join(HERE, "..", "sms_gateway", "sms_manager.py"))
SECRET = "pa ss'w\"ord$1"
PIN = "4321"


def start_broker(workdir):
    return subprocess.Popen(["mosquitto", "-c", os.path.join(workdir, "mosquitto.conf")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class FakeSupervisor(http.server.BaseHTTPRequestHandler):
    """Stands in for the Supervisor: records what the add-on stores as its options."""
    calls = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeSupervisor.calls.append((self.path, self.headers.get("Authorization"), body))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"result": "ok", "data": {}}')

    def log_message(self, *args):
        pass


def main():
    supervisor = http.server.HTTPServer(("127.0.0.1", 8099), FakeSupervisor)
    threading.Thread(target=supervisor.serve_forever, daemon=True).start()
    addon_env = dict(os.environ, SMS_GATEWAY_SUPERVISOR="http://127.0.0.1:8099", SUPERVISOR_TOKEN="test-token")
    workdir = tempfile.mkdtemp()
    os.chmod(workdir, 0o755)
    passwd = os.path.join(workdir, "passwd")
    subprocess.run(["mosquitto_passwd", "-b", "-c", passwd, "smsuser", SECRET], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(passwd, 0o644)
    with open(os.path.join(workdir, "mosquitto.conf"), "w") as conf:
        conf.write("listener 1884 127.0.0.1\nallow_anonymous false\npassword_file %s\nuser root\n"
                   "persistence true\npersistence_location %s/\n" % (passwd, workdir))
    broker = start_broker(workdir)
    time.sleep(1)

    modem = FakeModem(sim="SIM PIN", pin=PIN)
    options = os.path.join(workdir, "options.json")
    with open(options, "w") as handle:
        # what the add-on sees right after updating from 1.3.x: the user's values
        # under the old names plus the new names filled with defaults
        json.dump({"GSM_Mode": "modem", "GSM_Device": modem.path, "GSM_PIN": PIN,
                   "GSM_AUTH": "+420123456789", "MQTT_Host": "127.0.0.1", "MQTT_Port": "1884",
                   "MQTT_User": "smsuser", "MQTT_Password": SECRET,
                   "MQTT_Receive": "sms_received", "MQTT_Send": "send_sms",
                   "ADDON_Logging": "INFO",
                   "gsm_pin": "", "allowed_numbers": "", "mqtt_host": "core-mosquitto", "mqtt_port": 1883,
                   "mqtt_username": "", "mqtt_password": "", "mqtt_send_topic": "send_sms",
                   "mqtt_receive_topic": "sms_received", "log_level": "info",
                   "entities": True, "credit_ussd_code": "*104*#", "credit_check_hours": 24}, handle)
    log_path = os.path.join(workdir, "addon.log")
    addon = subprocess.Popen([sys.executable, "-u", APP], env=dict(addon_env, SMS_GATEWAY_OPTIONS=options),
                             stdout=open(log_path, "w"), stderr=subprocess.STDOUT)

    received = []
    # persistent session: the broker keeps messages for the helper while it reconnects
    helper = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-helper", clean_session=False)
    helper.reconnect_delay_set(min_delay=1, max_delay=2)
    helper.username_pw_set("smsuser", SECRET)
    topics = {}          # everything else the add-on publishes: discovery and entity states

    def on_helper_message(_c, _u, m):
        if m.topic == "sms_received":
            received.append(json.loads(m.payload))
        else:
            topics[m.topic] = m.payload.decode()

    helper.on_connect = lambda c, *_: c.subscribe([("sms_received", 1), ("sms_gateway/#", 1), ("homeassistant/#", 1)])
    helper.on_message = on_helper_message

    def state(name):
        return json.loads(topics.get("sms_gateway/" + name) or "{}")
    helper.connect("127.0.0.1", 1884)
    helper.loop_start()

    def log_text():
        return open(log_path).read()

    def check(name, ok):
        print(("ok    " if ok else "FAIL  ") + name)
        if not ok:
            print(log_text())
            raise SystemExit(1)

    try:
        check("add-on connects to MQTT", wait_for(lambda: "Connected to MQTT" in log_text(), 30))

        expected = {"gsm_device": modem.path, "gsm_pin": PIN, "allowed_numbers": "+420123456789",
                    "mqtt_host": "127.0.0.1", "mqtt_port": 1884, "mqtt_username": "smsuser",
                    "mqtt_password": SECRET, "mqtt_send_topic": "send_sms",
                    "mqtt_receive_topic": "sms_received", "log_level": "info",
                    "entities": True, "credit_ussd_code": "*104*#", "credit_check_hours": 24}
        check("old option names are converted and stored through the Supervisor",
              wait_for(lambda: FakeSupervisor.calls == [("/addons/self/options", "Bearer test-token",
                                                         {"options": expected})]))

        helper.publish("send_sms", json.dumps({"to": "+420123456789", "txt": 'Ahoj "světe"'}))
        check("SMS is sent", wait_for(lambda: modem.sent == [("+420123456789", gsm_bytes('Ahoj "svete"'))]))

        modem.add_sms("+420123456789", gsm_bytes('say "hi"'))
        check("received SMS is published as clean JSON",
              wait_for(lambda: received == [{"from": "+420123456789", "txt": 'say "hi"'}]))

        helper.publish("send_sms", json.dumps({"ussd": "*104*#"}))
        check("USSD answer (credit) is published",
              wait_for(lambda: {"from": "USSD", "txt": "Vas kredit je 123,45 Kc.\nPlatnost do 1.1.2027"} in received))

        check("entities are announced to Home Assistant",
              wait_for(lambda: all("homeassistant/%s/sms_gateway/%s/config" % pair in topics for pair in (
                  ("sensor", "signal"), ("sensor", "network"), ("sensor", "last_received"),
                  ("sensor", "last_sent"), ("sensor", "credit"), ("button", "check_credit")))
                  and topics.get("sms_gateway/status") == "online"))
        check("signal and network entities have values",
              wait_for(lambda: state("modem") == {"signal": 58, "network": "domácí síť"}))
        check("last received / last sent SMS entities have values",
              wait_for(lambda: state("last_received").get("txt") == 'say "hi"'
                       and state("last_received").get("from") == "+420123456789"
                       and state("last_sent").get("txt") == 'Ahoj "svete"'
                       and state("last_sent").get("result") == "odesláno"))
        check("credit entity has the amount from the operator's answer",
              wait_for(lambda: state("credit").get("credit") == 123.45))
        modem.ussd_answer = "Vas kredit je 99,90 Kc."
        modem.ussd_codes.clear()
        helper.publish("sms_gateway/command/check_credit", "PRESS")
        check("the 'check credit' button asks again and updates the entity",
              wait_for(lambda: state("credit").get("credit") == 99.9 and modem.ussd_codes == ["*104*#"]))
        modem.ussd_answer = "Vas kredit je 77,00 Kc."
        check("credit is checked by itself shortly after the start",
              wait_for(lambda: state("credit").get("credit") == 77.0, 40))

        helper.publish("send_sms", "this is not json")
        helper.publish("send_sms", json.dumps({"to": "x", "txt": "bad number"}))
        helper.publish("send_sms", json.dumps(["wrong", "shape"]))
        time.sleep(2)
        check("bad requests do not stop the add-on", addon.poll() is None and len(modem.sent) == 1)

        broker.terminate()
        broker.wait()
        modem.add_sms("+420123456789", gsm_bytes("while broker was down"))
        time.sleep(4)
        broker = start_broker(workdir)
        check("SMS received during a broker outage is delivered afterwards",
              wait_for(lambda: {"from": "+420123456789", "txt": "while broker was down"} in received, 60))
        helper.publish("send_sms", json.dumps({"to": "123456789", "txt": "after restart"}))
        check("sending works again after the broker restarts",
              wait_for(lambda: ("123456789", gsm_bytes("after restart")) in modem.sent, 30))

        text = log_text()
        check("password and PIN are not in the log", SECRET not in text and PIN not in text)

        addon.terminate()
        check("add-on stops cleanly on request", addon.wait(timeout=15) == 0)
        check("entities become unavailable when the add-on stops",
              wait_for(lambda: topics.get("sms_gateway/status") == "offline"))

        modem.sim = "SIM PIN"
        with open(options, "w") as handle:      # second start: the converted settings only
            json.dump(expected, handle)
        addon = subprocess.Popen([sys.executable, "-u", APP],
                                 env=dict(addon_env, SMS_GATEWAY_OPTIONS=options),
                                 stdout=open(log_path, "w"), stderr=subprocess.STDOUT)
        check("add-on starts again", wait_for(lambda: "Connected to MQTT" in log_text(), 30))
        check("settings under the new names are not converted again", len(FakeSupervisor.calls) == 1)
        modem.close()
        check("add-on exits with an error when the modem disappears", addon.wait(timeout=40) == 1)
        print("--- last add-on log ---")
        print(log_text())
    finally:
        if addon.poll() is None:
            addon.kill()
        broker.kill()


if __name__ == "__main__":
    main()
