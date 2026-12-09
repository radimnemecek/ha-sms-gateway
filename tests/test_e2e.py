"""
End-to-end test: real Mosquitto broker + the add-on's main program + simulated
modem. Checks sending, receiving and that the add-on recovers after the broker
restarts. Run inside the add-on image with mosquitto installed (see README).
"""

import json
import os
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


def main():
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
        json.dump({"GSM_Mode": "modem", "GSM_Device": modem.path, "GSM_PIN": PIN,
                   "GSM_AUTH": "+420123456789", "MQTT_Host": "127.0.0.1", "MQTT_Port": "1884",
                   "MQTT_User": "smsuser", "MQTT_Password": SECRET,
                   "MQTT_Receive": "sms_received", "MQTT_Send": "send_sms",
                   "ADDON_Logging": "INFO"}, handle)
    log_path = os.path.join(workdir, "addon.log")
    addon = subprocess.Popen([sys.executable, "-u", APP], env=dict(os.environ, SMS_GATEWAY_OPTIONS=options),
                             stdout=open(log_path, "w"), stderr=subprocess.STDOUT)

    received = []
    # persistent session: the broker keeps messages for the helper while it reconnects
    helper = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-helper", clean_session=False)
    helper.reconnect_delay_set(min_delay=1, max_delay=2)
    helper.username_pw_set("smsuser", SECRET)
    helper.on_connect = lambda c, *_: c.subscribe("sms_received", qos=1)
    helper.on_message = lambda c, u, m: received.append(json.loads(m.payload))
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

        helper.publish("send_sms", json.dumps({"to": "+420123456789", "txt": 'Ahoj "světe"'}))
        check("SMS is sent", wait_for(lambda: modem.sent == [("+420123456789", gsm_bytes('Ahoj "svete"'))]))

        modem.add_sms("+420123456789", gsm_bytes('say "hi"'))
        check("received SMS is published as clean JSON",
              wait_for(lambda: received == [{"from": "+420123456789", "txt": 'say "hi"'}]))

        helper.publish("send_sms", json.dumps({"ussd": "*104*#"}))
        check("USSD answer (credit) is published",
              wait_for(lambda: {"from": "USSD", "txt": "Vas kredit je 123,45 Kc.\nPlatnost do 1.1.2027"} in received))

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

        modem.sim = "SIM PIN"
        addon = subprocess.Popen([sys.executable, "-u", APP],
                                 env=dict(os.environ, SMS_GATEWAY_OPTIONS=options),
                                 stdout=open(log_path, "w"), stderr=subprocess.STDOUT)
        check("add-on starts again", wait_for(lambda: "Connected to MQTT" in log_text(), 30))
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
