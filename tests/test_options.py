"""Tests of reading the settings, including the option names used up to 1.3.x."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sms_gateway"))

from sms_manager import DEFAULTS, resolve_options  # noqa: E402

OLD = {"GSM_Mode": "modem", "GSM_Device": "/dev/ttyUSB1", "GSM_PIN": "0000", "GSM_AUTH": "+420123456789,O2CZ",
       "MQTT_Host": "broker.lan", "MQTT_Port": "1884", "MQTT_User": "mqtt", "MQTT_Password": "p#ss",
       "MQTT_Receive": "in", "MQTT_Send": "out", "ADDON_Logging": "DEBUG"}
NEW = {"gsm_device": "/dev/ttyUSB1", "gsm_pin": "0000", "allowed_numbers": "+420123456789,O2CZ",
       "mqtt_host": "broker.lan", "mqtt_port": 1884, "mqtt_username": "mqtt", "mqtt_password": "p#ss",
       "mqtt_receive_topic": "in", "mqtt_send_topic": "out", "log_level": "debug"}
DEFAULTS_IN_FILE = {key: value for key, value in DEFAULTS.items() if key != "gsm_device"}


class OptionsTest(unittest.TestCase):

    def test_new_names(self):
        self.assertEqual(resolve_options(dict(NEW)), (NEW, False))

    def test_fresh_install(self):
        options, legacy = resolve_options(dict(DEFAULTS_IN_FILE))
        self.assertEqual(options, DEFAULTS)
        self.assertFalse(legacy)

    def test_old_names_only(self):
        self.assertEqual(resolve_options(dict(OLD)), (NEW, True))

    def test_right_after_update(self):
        # old names with the user's values + new names with defaults
        self.assertEqual(resolve_options({**OLD, **DEFAULTS_IN_FILE}), (NEW, True))

    def test_new_value_wins_when_user_changed_it(self):
        options, legacy = resolve_options({**OLD, **DEFAULTS_IN_FILE, "mqtt_host": "other.lan", "gsm_pin": "1111"})
        self.assertTrue(legacy)
        self.assertEqual(options["mqtt_host"], "other.lan")
        self.assertEqual(options["gsm_pin"], "1111")
        self.assertEqual(options["mqtt_username"], "mqtt")

    def test_old_mode_alone_counts_as_legacy(self):
        options, legacy = resolve_options({**NEW, "GSM_Mode": "modem"})
        self.assertEqual(options, NEW)
        self.assertTrue(legacy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
