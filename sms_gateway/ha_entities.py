"""
Entities in Home Assistant (MQTT discovery): signal, network, last received
and last sent SMS, SIM credit and a button to check it.

MIT License, see the LICENSE file.
"""

import datetime
import json
import logging
import re

log = logging.getLogger("sms_gateway")

BASE = "sms_gateway"
STATUS_TOPIC = BASE + "/status"
CREDIT_COMMAND_TOPIC = BASE + "/command/check_credit"
DISCOVERY_PREFIX = "homeassistant"

NETWORK_STATES = {"0": "nepřihlášen", "1": "domácí síť", "2": "hledá síť",
                  "3": "přihlášení odmítnuto", "4": "neznámý stav", "5": "roaming"}

_AMOUNT = r"(-?\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|-?\d+(?:[.,]\d+)?)"
_CREDIT_WITH_CURRENCY = re.compile(_AMOUNT + r"\s*(?:Kc|Kč|CZK|,-|EUR|€)", re.I)
# a number with decimals that is not a part of a date such as 31.12.2026
_CREDIT_DECIMAL = re.compile(r"(?<![\d.,])(-?\d+[.,]\d{1,2})(?!\d|[.,]\d)")


def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def parse_credit(text: str):
    """Find the amount of money in the operator's answer; None when there is none."""
    match = _CREDIT_WITH_CURRENCY.search(text) or _CREDIT_DECIMAL.search(text)
    if not match:
        return None
    number = re.sub(r"[  ]", "", match.group(1)).replace(",", ".")
    try:
        return round(float(number), 2)
    except ValueError:
        return None


def signal_percent(csq):
    """'+CSQ: 20,99' answer text ('20,99') -> 0-100 %, None when unknown."""
    try:
        rssi = int(str(csq).split(",")[0])
    except (ValueError, AttributeError):
        return None
    if not 0 <= rssi <= 31:
        return None
    return round(rssi * 100 / 31)


def network_state(creg):
    """'+CREG: 0,1' answer text ('0,1') -> words."""
    try:
        return NETWORK_STATES.get(str(creg).split(",")[1].strip(), "neznámý stav")
    except (IndexError, AttributeError):
        return None


class Entities:

    def __init__(self, publish, enabled: bool, version: str, credit_enabled: bool):
        self._publish = publish          # publish(topic, payload, retain)
        self.enabled = enabled
        self.version = version
        self.credit_enabled = credit_enabled
        self._states = {}                # topic -> payload, sent again after every reconnect

    # ------------------------------------------------------------ discovery

    def _device(self) -> dict:
        return {"identifiers": [BASE], "name": "SMS modem", "manufacturer": "SMS Gateway",
                "model": "USB GSM modem", "sw_version": self.version}

    def _configs(self) -> dict:
        def entity(kind, key, name, **extra):
            config = {"name": name, "unique_id": BASE + "_" + key,
                      "default_entity_id": "%s.%s_%s" % (kind, BASE, key),
                      "availability_topic": STATUS_TOPIC, "device": self._device()}
            config.update(extra)
            return "%s/%s/%s/%s/config" % (DISCOVERY_PREFIX, kind, BASE, key), config

        modem, received, sent, credit = (BASE + "/modem", BASE + "/last_received",
                                         BASE + "/last_sent", BASE + "/credit")
        configs = dict([
            entity("sensor", "signal", "Signál", state_topic=modem, unit_of_measurement="%",
                   value_template="{{ value_json.signal }}", state_class="measurement",
                   icon="mdi:signal", entity_category="diagnostic"),
            entity("sensor", "network", "Síť", state_topic=modem, value_template="{{ value_json.network }}",
                   icon="mdi:radio-tower", entity_category="diagnostic"),
            entity("sensor", "last_received", "Poslední přijatá SMS", state_topic=received,
                   value_template="{{ value_json.txt[:250] }}", json_attributes_topic=received,
                   icon="mdi:message-arrow-left"),
            entity("sensor", "last_sent", "Poslední odeslaná SMS", state_topic=sent,
                   value_template="{{ value_json.txt[:250] }}", json_attributes_topic=sent,
                   icon="mdi:message-arrow-right"),
        ])
        credit_configs = dict([
            entity("sensor", "credit", "Kredit", state_topic=credit, unit_of_measurement="Kč",
                   value_template="{{ value_json.credit }}", json_attributes_topic=credit,
                   state_class="measurement", icon="mdi:cash"),
            entity("button", "check_credit", "Zjistit kredit", command_topic=CREDIT_COMMAND_TOPIC,
                   icon="mdi:cash-refresh"),
        ])
        if self.credit_enabled:
            configs.update(credit_configs)
        else:
            configs.update({topic: None for topic in credit_configs})   # remove if they existed
        return configs

    def announce(self):
        """Call after every (re)connect to the broker."""
        for topic, config in self._configs().items():
            if self.enabled and config is not None:
                self._publish(topic, json.dumps(config, ensure_ascii=False), True)
            else:
                self._publish(topic, "", True)
        self._publish(STATUS_TOPIC, "online", True)
        for topic, payload in self._states.items():
            self._publish(topic, payload, True)

    def _set(self, name: str, data: dict):
        topic = BASE + "/" + name
        payload = json.dumps(data, ensure_ascii=False)
        self._states[topic] = payload
        if self.enabled:
            self._publish(topic, payload, True)

    # --------------------------------------------------------------- events

    def modem_status(self, csq, creg):
        self._set("modem", {"signal": signal_percent(csq), "network": network_state(creg)})

    def sms_received(self, number: str, text: str):
        self._set("last_received", {"txt": text, "from": number, "time": now()})

    def sms_sent(self, number: str, text: str, ok: bool):
        self._set("last_sent", {"txt": text, "to": number, "time": now(),
                                "result": "odesláno" if ok else "neodesláno"})

    def credit_answer(self, text: str):
        credit = parse_credit(text)
        if credit is None:
            log.warning("No amount of money found in the operator's answer, the credit entity is not updated: %s",
                        text)
            return
        log.info("SIM credit: %s", credit)
        self._set("credit", {"credit": credit, "text": text, "time": now()})
