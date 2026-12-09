"""
Tests of the add-on against a simulated modem (a pseudo-terminal that answers
AT commands). No real modem or SIM is needed.

Run:  python3 tests/test_gsm.py
(needs pyserial; simplest inside the add-on image, see README)
"""

import logging
import os
import pty
import sys
import tempfile
import threading
import time
import tty
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sms_gateway"))

from gsm import gsm, GSM_ENCODE  # noqa: E402


def gsm_bytes(text: str) -> bytes:
    return bytes(GSM_ENCODE[c] for c in text)


class FakeModem:
    """Just enough of a Huawei-like modem for the add-on's command set."""

    def __init__(self, sim="READY", pin="1234", silent=False):
        self.master, slave = os.openpty()
        tty.setraw(self.master)
        tty.setraw(slave)
        self.path = os.ttyname(slave)
        self._slave = slave
        self.sim = sim
        self.pin = pin
        self.silent = silent
        self.echo = True
        self.commands = []
        self.stored = {}            # id -> (status, number, body bytes)
        self.sent = []              # (number, body bytes)
        self.fail_cmss = None
        self.next_id = 0
        self.text_for = None
        self.buf = b""
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        self.running = False
        for fd in (self.master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass

    def add_sms(self, number, body: bytes, status="REC UNREAD"):
        self.stored[self.next_id] = (status, number, body)
        self.next_id += 1

    def _write(self, data: bytes):
        try:
            os.write(self.master, data)
        except OSError:
            self.running = False

    def _run(self):
        while self.running:
            try:
                data = os.read(self.master, 256)
            except OSError:
                return
            if self.silent:
                continue
            self.buf += data
            while True:
                if self.text_for is not None:
                    if b"\x1a" not in self.buf:
                        break
                    body, self.buf = self.buf.split(b"\x1a", 1)
                    self.stored[self.next_id] = ("STO UNSENT", self.text_for, body)
                    self._write(b"\r\n+CMGW: %d\r\n\r\nOK\r\n" % self.next_id)
                    self.next_id += 1
                    self.text_for = None
                    continue
                if b"\r" not in self.buf:
                    break
                line, self.buf = self.buf.split(b"\r", 1)
                self._command(line.decode("latin-1"))

    def _command(self, cmd: str):
        self.commands.append(cmd)
        if self.echo:
            self._write(cmd.encode("latin-1") + b"\r")
        ok, error = b"\r\nOK\r\n", b"\r\n+CME ERROR: 11\r\n"
        if cmd == "ATE0":
            self.echo = False
            self._write(ok)
        elif cmd == "AT+CPIN?":
            self._write(b"\r\n+CPIN: " + self.sim.encode() + b"\r\n" + ok)
        elif cmd.startswith("AT+CPIN="):
            if cmd == 'AT+CPIN="%s"' % self.pin:
                self.sim = "READY"
                self._write(ok)
            else:
                self._write(b"\r\n+CME ERROR: 16\r\n")
        elif self.sim != "READY" and cmd.startswith(("AT+CM", "AT+CPMS")):
            self._write(error)
        elif cmd == 'AT+CMGL="ALL"':
            out = b""
            for index, (status, number, body) in sorted(self.stored.items()):
                out += b'\r\n+CMGL: %d,"%s","%s",,"26/12/09,10:00:00+04",145,%d\r\n' % (
                    index, status.encode(), number.encode(), len(body)) + body
                out += b"\r\n^RSSI:18"     # Huawei likes to talk in between
            self._write(out + b"\r\n" + ok if out else ok)
        elif cmd.startswith("AT+CMGD="):
            index, flag = cmd[8:].split(",")
            if flag == "4":
                self.stored.clear()
            else:
                self.stored.pop(int(index), None)
            self._write(ok)
        elif cmd.startswith("AT+CMGW="):
            self.text_for = cmd[8:].strip('"')
            self._write(b"\r\n> ")
        elif cmd.startswith("AT+CMSS="):
            index = int(cmd[8:])
            if self.fail_cmss:
                self._write(b"\r\n+CMS ERROR: %d\r\n" % self.fail_cmss)
                self.fail_cmss = None
            else:
                status, number, body = self.stored[index]
                self.stored[index] = ("STO SENT", number, body)
                self.sent.append((number, body))
                self._write(b"\r\n+CMSS: 7\r\n" + ok)
        elif cmd == "AT+CSQ":
            self._write(b"\r\n+CSQ: 18,99\r\n" + ok)
        elif cmd == "AT+CREG?":
            self._write(b"\r\n+CREG: 0,1\r\n" + ok)
        else:
            self._write(ok)


def wait_for(condition, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


class GatewayTest(unittest.TestCase):

    def setUp(self):
        self.received = []
        self.fatal = []
        self.marker = os.path.join(tempfile.mkdtemp(), "pin_rejected")
        self.modem = None
        self.gateway = None

    def tearDown(self):
        if self.gateway:
            self.gateway.stop()
        if self.modem:
            self.modem.close()

    def make(self, pin="1234", auth="+420123456789, +420 987 654 321", **modem_args):
        self.modem = FakeModem(**modem_args)
        self.gateway = gsm(self.modem.path, pin, auth,
                           lambda number, text: self.received.append((number, text)),
                           self.fatal.append, pin_marker=self.marker)
        return self.gateway

    def test_start_without_pin_request(self):
        self.assertTrue(self.make().start())
        self.assertFalse([c for c in self.modem.commands if c.startswith("AT+CPIN=")],
                         "PIN must not be sent when the SIM is already unlocked")
        for expected in ("ATZ", "ATE0", "AT+CMGF=1", 'AT+CSCS="GSM"', "AT+CMGD=0,4"):
            self.assertIn(expected, self.modem.commands)

    def test_correct_pin(self):
        self.assertTrue(self.make(sim="SIM PIN").start())
        self.assertEqual(self.modem.commands.count('AT+CPIN="1234"'), 1)
        self.assertFalse(os.path.exists(self.marker))

    def test_wrong_pin_is_tried_only_once(self):
        self.assertFalse(self.make(pin="9999", sim="SIM PIN").start())
        self.assertEqual(self.modem.commands.count('AT+CPIN="9999"'), 1)
        self.gateway.stop()
        self.modem.close()
        self.assertFalse(self.make(pin="9999", sim="SIM PIN").start())
        self.assertEqual(self.modem.commands.count('AT+CPIN="9999"'), 0,
                         "a refused PIN must never be sent again")
        self.gateway.stop()
        self.modem.close()
        # a corrected PIN is tried again
        self.assertTrue(self.make(pin="1234", sim="SIM PIN").start())

    def test_puk_locked_sim(self):
        self.assertFalse(self.make(sim="SIM PUK").start())

    def test_silent_port(self):
        started = time.monotonic()
        self.assertFalse(self.make(silent=True).start())
        self.assertLess(time.monotonic() - started, 15)

    def test_receive(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        self.modem.add_sms("+420123456789", gsm_bytes("patio on"))
        self.modem.add_sms("+420111222333", gsm_bytes("stranger"))
        self.modem.add_sms("+4201", gsm_bytes("part of an allowed number"))
        self.modem.add_sms("", gsm_bytes("hidden sender"))
        self.modem.add_sms("+420987654321", b"OK")
        self.modem.add_sms("+420987654321", gsm_bytes('He said "é@_" ') + b"\x1b\x65\xff")
        self.assertTrue(wait_for(lambda: len(self.received) == 3 and not self.modem.stored))
        time.sleep(1.5)
        self.assertEqual(self.received, [
            ("+420123456789", "patio on"),
            ("+420987654321", "OK"),
            ("+420987654321", 'He said "é@_" €?'),
        ])
        self.assertFalse(self.fatal)

    def test_send(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        self.assertTrue(gateway.sendSmsToNumber("+420 123 456 789", "Příliš žluťoučký kůň @ [x] 5 € „ok“\r\nÄé"))
        self.assertTrue(wait_for(lambda: self.modem.sent))
        number, body = self.modem.sent[0]
        self.assertEqual(number, "+420123456789")
        self.assertEqual(body, gsm_bytes('Prilis zlutoucky kun @ (x) 5 EUR "ok"\nÄé'))
        self.assertTrue(all(b < 0x80 and b not in (0x1a, 0x1b) for b in body))
        self.assertTrue(wait_for(lambda: not self.modem.stored), "sent copy should be cleaned up")

    def test_send_failure_does_not_block(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        self.modem.fail_cmss = 38
        gateway.sendSmsToNumber("+420123456789", "first")
        gateway.sendSmsToNumber("+420123456789", "second")
        self.assertTrue(wait_for(lambda: self.modem.sent))
        self.assertEqual(self.modem.sent, [("+420123456789", gsm_bytes("second"))])
        self.assertFalse(self.fatal)

    def test_long_text_is_shortened(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        gateway.sendSmsToNumber("123456789", "x" * 500)
        self.assertTrue(wait_for(lambda: self.modem.sent))
        self.assertEqual(len(self.modem.sent[0][1]), 160)

    def test_bad_requests_are_refused(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        for number in ('+420123456789"\rAT+CMGD=0,4', "abc", "", "12", None):
            self.assertFalse(gateway.sendSmsToNumber(number, "text"), number)
        self.assertFalse(gateway.sendSmsToNumber("+420123456789", ""))
        time.sleep(1.5)
        self.assertFalse(self.modem.sent)

    def test_unplugged_modem_is_reported(self):
        gateway = self.make()
        self.assertTrue(gateway.start())
        self.modem.close()
        self.assertTrue(wait_for(lambda: self.fatal, timeout=30), "loss of the modem must be reported")


if __name__ == "__main__":
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main(verbosity=2)
