"""
Serial transport for the GSM modem: sends AT commands and collects replies.

MIT License - Copyright (c) 2023-2026 Helios (original author of sms_gateway),
see the LICENSE file. Reworked in this fork: every command has a time limit,
modem errors are detected and unexpected bytes can no longer stop the reader.
"""

import logging
import threading
import time

import serial

log = logging.getLogger("sms_gateway")

# A line that follows one of these headers is SMS text. It must never be
# taken for the modem's final "OK", even when somebody texts just "OK".
SMS_HEADERS = (b"+CMGL:", b"+CMGR:")
ERROR_PREFIXES = (b"ERROR", b"+CME ERROR", b"+CMS ERROR")


class ModemLost(Exception):
    """The serial device stopped working (unplugged modem and the like)."""


class Reply:
    def __init__(self, ok: bool, lines: list, timed_out: bool = False, prompt: bool = False):
        self.ok = ok
        self.lines = lines
        self.timed_out = timed_out
        self.prompt = prompt

    def error_text(self) -> str:
        if self.timed_out:
            return "no answer from the modem (timeout)"
        for line in reversed(self.lines):
            if line.startswith(ERROR_PREFIXES):
                return line.decode("ascii", "replace")
        return "unknown error"

    def find(self, prefix: bytes):
        """Text after the first line starting with prefix, or None."""
        for line in self.lines:
            if line.startswith(prefix):
                return line[len(prefix):].strip().decode("ascii", "replace")
        return None


class gsm_io:

    def __init__(self, device: str):
        self.GsmDevice = device
        self.GsmSerial = serial.Serial()
        self.Opened = False
        self._cond = threading.Condition()
        self._lines = []
        self._final = None          # None, "ok", "error" or "prompt"
        self._want_prompt = False
        self._text_next = False
        self._lost = None
        self._running = False
        self._thread = None

    # ---------------------------------------------------------------- device

    def openGsmIoDevice(self) -> bool:
        try:
            log.info("Opening modem on %s", self.GsmDevice)
            self.GsmSerial.port = self.GsmDevice
            self.GsmSerial.baudrate = 115200
            self.GsmSerial.parity = serial.PARITY_NONE
            self.GsmSerial.bytesize = serial.EIGHTBITS
            self.GsmSerial.stopbits = serial.STOPBITS_ONE
            self.GsmSerial.xonxoff = False
            self.GsmSerial.rtscts = False
            self.GsmSerial.dsrdtr = False
            self.GsmSerial.timeout = 0.2
            self.GsmSerial.write_timeout = 5
            self.GsmSerial.open()
            self.Opened = self.GsmSerial.is_open
        except (serial.SerialException, OSError, ValueError) as err:
            log.error("Cannot open %s: %s", self.GsmDevice, err)
            self.Opened = False
        return self.Opened

    def closeGsmIoDevice(self):
        try:
            self.GsmSerial.close()
        except (serial.SerialException, OSError):
            pass
        self.Opened = False
        log.info("Modem closed")

    def startGsmIoActivity(self):
        self._running = True
        self._thread = threading.Thread(target=self._reader, name="gsm-io", daemon=True)
        self._thread.start()

    def stopGsmIoActivity(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2)

    # --------------------------------------------------------------- reading

    def _reader(self):
        buf = b""
        while self._running:
            try:
                data = self.GsmSerial.read(1)
                if data:
                    waiting = self.GsmSerial.in_waiting
                    if waiting:
                        data += self.GsmSerial.read(waiting)
            except (serial.SerialException, OSError, TypeError) as err:
                if self._running:
                    with self._cond:
                        self._lost = str(err) or err.__class__.__name__
                        self._cond.notify_all()
                return
            if not data:
                continue
            buf += data
            while b"\r\n" in buf:
                line, buf = buf.split(b"\r\n", 1)
                self._on_line(line)
            if self._want_prompt and buf.lstrip(b"\r\n").startswith(b">"):
                buf = b""
                with self._cond:
                    self._final = "prompt"
                    self._cond.notify_all()

    def _on_line(self, line: bytes):
        with self._cond:
            if self._text_next:
                # first line after an SMS header is always SMS text
                self._text_next = False
                self._lines.append(line)
                self._cond.notify_all()
                return
            stripped = line.strip()
            self._lines.append(stripped)
            if stripped.startswith(SMS_HEADERS):
                self._text_next = True
            elif stripped == b"OK":
                self._final = "ok"
            elif stripped.startswith(ERROR_PREFIXES):
                self._final = "error"
            self._cond.notify_all()

    # --------------------------------------------------------------- writing

    def _exchange(self, data: bytes, timeout: float, want_prompt: bool) -> Reply:
        with self._cond:
            if self._lost:
                raise ModemLost(self._lost)
            self._lines = []
            self._final = None
            self._text_next = False
            self._want_prompt = want_prompt
        try:
            self.GsmSerial.write(data)
            self.GsmSerial.flush()
        except (serial.SerialException, OSError) as err:
            raise ModemLost(str(err)) from err
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._final is None and not self._lost:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self._lost:
                raise ModemLost(self._lost)
            final = self._final
            lines = [line for line in self._lines]
            self._want_prompt = False
        return Reply(ok=final in ("ok", "prompt"), lines=lines,
                     timed_out=final is None, prompt=final == "prompt")

    def command(self, text: str, timeout: float = 10, want_prompt: bool = False) -> Reply:
        """Send one AT command and wait for OK / ERROR (or the '>' prompt)."""
        return self._exchange(text.encode("ascii") + b"\r", timeout, want_prompt)

    def wait_unsolicited(self, pattern, timeout: float):
        """Wait until something the modem said since the last command matches
        the compiled bytes pattern (lines joined by \\n). Returns the match or None."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if self._lost:
                    raise ModemLost(self._lost)
                match = pattern.search(b"\n".join(self._lines))
                if match:
                    return match
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def send_raw(self, data: bytes, timeout: float = 10) -> Reply:
        """Send raw bytes (SMS text ending with Ctrl-Z) and wait for OK / ERROR."""
        return self._exchange(data, timeout, False)
