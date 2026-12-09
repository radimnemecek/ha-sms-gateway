"""
GSM modem logic: start-up, sending and receiving SMS in text mode.

MIT License - Copyright (c) 2023-2026 Helios (original author of sms_gateway),
see the LICENSE file. The AT command sequence is the original one; this fork
adds error handling, a safe SIM PIN check, exact matching of allowed numbers
and replacement of characters that SMS text mode cannot carry.
"""

import hashlib
import logging
import os
import queue
import re
import threading
import time
import unicodedata

from gsm_io import gsm_io, ModemLost

log = logging.getLogger("sms_gateway")

#                 0-----------------------------------2f
sms_alpha     = ("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ"
                 " !\"#¤%&'()*+,-./0123456789:;<=>?"
                 "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§"
                 "¿abcdefghijklmnopqrstuvwxyzäöñüà")

# characters of the GSM extension table (sent by phones as ESC + code)
sms_alpha_ext = {0x0a: "\n", 0x14: "^", 0x28: "{", 0x29: "}", 0x2f: "\\",
                 0x3c: "[", 0x3d: "~", 0x3e: "]", 0x40: "|", 0x65: "€"}

GSM_ENCODE = {char: code for code, char in enumerate(sms_alpha) if char != "\x1b"}

# The extension table needs ESC, which cancels the message in text mode,
# so these characters are replaced by something close when sending.
SEND_REPLACE = {"€": "EUR", "[": "(", "]": ")", "{": "(", "}": ")", "\\": "/",
                "|": "/", "~": "-", "^": "?", "`": "'", "\t": " ", "\r": "",
                "„": '"', "“": '"', "”": '"', "‚": "'", "‘": "'", "’": "'",
                "–": "-", "—": "-", "…": "...", "\u00a0": " "}

SMS_MAX_CHARS = 160
STATUS_EVERY = 300          # seconds between signal / network checks
NUMBER_RE = re.compile(r"^\+?[0-9]{3,15}$")
PIN_RE = re.compile(r"^[0-9]{4,8}$")
PIN_MARKER = "/data/pin_rejected"
USSD_RE = re.compile(r"^[*#][0-9*#]{1,40}#$")
CUSD_RE = re.compile(rb'\+CUSD: ?(\d)(?:, ?"(.*?)", ?(\d+))?(?:\n|$)', re.S)
HEX_RE = re.compile(rb"^(?:[0-9A-Fa-f]{2}){4,}$")
USSD_SENDER = "USSD"


def pack7(septets: bytes) -> bytes:
    """Pack 7-bit GSM characters into bytes (some modems want USSD codes this way)."""
    out = bytearray()
    acc = 0
    bits = 0
    for septet in septets:
        acc |= septet << bits
        bits += 7
        while bits >= 8:
            out.append(acc & 0xff)
            acc >>= 8
            bits -= 8
    if bits:
        out.append(acc & 0xff)
    return bytes(out)


def unpack7(data: bytes) -> bytes:
    out = bytearray()
    acc = 0
    bits = 0
    for byte in data:
        acc |= byte << bits
        bits += 8
        while bits >= 7:
            out.append(acc & 0x7f)
            acc >>= 7
            bits -= 7
    return bytes(out).rstrip(b"\x00\r")


def normalize_number(number) -> str:
    return re.sub(r"[\s\-()./]", "", str(number))


def comparable_number(number: str) -> str:
    """Form used to compare senders: no spaces, no leading + or 00."""
    number = normalize_number(number)
    if number.startswith("+"):
        return number[1:]
    if number.startswith("00"):
        return number[2:]
    return number


class gsm(gsm_io):

    ATZ = "ATZ"  # reset modem
    ATE0 = "ATE0"  # set echo off
    ATCPINQ = "AT+CPIN?"  # is the SIM waiting for a PIN ?
    ATCLIP = "AT+CLIP?"  # get calling line identification presentation
    ATCSCS = "AT+CSCS=\"GSM\""  # force GSM mode for SMS
    ATCMGF = "AT+CMGF=1"  # enable sms in text mode
    ATCSDH = "AT+CSDH=1"  # enable more fields in sms read
    ATCMGD = "AT+CMGD="  # delete messages: =0,4 -> delete all SMS from the storage
    ATCMGL = "AT+CMGL="  # list all messages
    ATCMGW = "AT+CMGW="  # write message to storage
    ATCMSS = "AT+CMSS="  # send message by index in storage
    ATCPMS = "AT+CPMS=\"ME\",\"ME\",\"ME\""  # storage is Mobile
    ATCSQ = "AT+CSQ"  # signal strength
    ATCREG = "AT+CREG?"  # registered on network ?
    ATCNMI = "AT+CNMI=2,1,0,0,0"  # when sms arrives CMTI send to pc

    def __init__(self, device: str, pin: str, auth: str, on_sms, on_fatal, pin_marker: str = PIN_MARKER):
        gsm_io.__init__(self, device)
        self.GsmPIN = (pin or "").strip()
        self.Auth = {comparable_number(n) for n in (auth or "").split(",") if normalize_number(n)}
        self.OnSms = on_sms          # called with (number, text) for every accepted SMS
        self.OnFatal = on_fatal      # called with a message when the modem is lost
        self.OnEvent = None          # optional: called with (kind, dict) for status, sent SMS, USSD answers
        self._next_status = 0.0
        self.PinMarker = pin_marker
        self.Ready = False
        self.Outgoing = queue.Queue()
        self._ussd_prepared = False
        self._worker = None
        self._running = False

    # ------------------------------------------------------------ life cycle

    def start(self) -> bool:
        if not self.openGsmIoDevice():
            return False
        self.startGsmIoActivity()
        try:
            if not self.initGsmDevice():
                self.stop()
                return False
        except ModemLost as err:
            log.error("Modem stopped responding during start: %s", err)
            self.stop()
            return False
        self.Ready = True
        self._running = True
        self._worker = threading.Thread(target=self._work, name="gsm-worker", daemon=True)
        self._worker.start()
        return True

    def stop(self):
        self._running = False
        self.Ready = False
        if self._worker is not None and self._worker is not threading.current_thread():
            self._worker.join(timeout=5)
        self.stopGsmIoActivity()
        if self.Opened:
            self.closeGsmIoDevice()

    # --------------------------------------------------------------- start-up

    def _init_command(self, text: str, timeout: float = 10) -> bool:
        reply = self.command(text, timeout)
        if reply.ok:
            log.debug("... %s ok", text)
        else:
            # same as the original add-on: a refused setting is not fatal
            log.warning("... %s refused by the modem: %s", text, reply.error_text())
        return reply.ok

    def initGsmDevice(self) -> bool:
        log.info("Initialising modem")
        reply = self.command(gsm.ATZ, 5)
        if reply.timed_out:
            reply = self.command(gsm.ATZ, 5)
        if reply.timed_out:
            log.error("The modem does not answer on %s. Is the selected port the right one? "
                      "(USB modems usually offer several ports, try the others.)", self.GsmDevice)
            return False
        self._init_command(gsm.ATE0)
        if not self._unlock_sim():
            return False
        self._init_command(gsm.ATCMGF)
        self._init_command(gsm.ATCNMI)
        self._init_command(gsm.ATCSCS)
        # right after the PIN the SIM can be busy for a few seconds
        for attempt in range(10):
            if self._init_command(gsm.ATCPMS):
                break
            time.sleep(2)
        self._init_command(gsm.ATCLIP)
        self._init_command(gsm.ATCSDH)
        self._init_command(gsm.ATCMGD + "0,4", 30)
        signal, network = self.readStatus()
        log.info("Modem ready (signal +CSQ: %s, network +CREG: %s)", signal, network)
        return True

    def _event(self, kind: str, **data):
        if self.OnEvent is not None:
            try:
                self.OnEvent(kind, data)
            except Exception:  # an entity update must never stop the gateway
                log.exception("Could not process the event '%s'", kind)

    def readStatus(self):
        """Ask the modem for signal strength and network registration."""
        signal = self.command(gsm.ATCSQ, 5).find(b"+CSQ:")
        network = self.command(gsm.ATCREG, 5).find(b"+CREG:")
        self._next_status = time.monotonic() + STATUS_EVERY
        self._event("status", csq=signal, creg=network)
        return signal, network

    def _pin_hash(self) -> str:
        return hashlib.sha256(("sms_gateway:" + self.GsmPIN).encode()).hexdigest()

    def _unlock_sim(self) -> bool:
        """Enter the PIN only when the SIM asks for it, and never repeat a wrong one."""
        state = None
        for attempt in range(8):
            state = self.command(gsm.ATCPINQ, 5).find(b"+CPIN:")
            if state is not None:
                break
            time.sleep(2)
        if state is None:
            log.warning("Cannot read the SIM state (no SIM card?). Continuing without entering the PIN.")
            return True
        if state == "READY":
            log.info("SIM is unlocked, PIN not needed")
            return True
        if state != "SIM PIN":
            log.error("SIM is in state '%s'. Unlock it in a phone (PUK) and start again.", state)
            return False
        if not PIN_RE.match(self.GsmPIN):
            log.error("SIM asks for a PIN, but the PIN in the configuration is empty or is not 4-8 digits.")
            return False
        try:
            with open(self.PinMarker, encoding="ascii") as marker:
                if marker.read().strip() == self._pin_hash():
                    log.error("The SIM already refused this PIN. It will NOT be tried again, "
                              "so that the SIM does not get blocked. Correct the PIN in the configuration.")
                    return False
        except OSError:
            pass
        reply = self.command('AT+CPIN="' + self.GsmPIN + '"', 20)
        if not reply.ok:
            log.error("The SIM refused the PIN (%s). It will not be tried again until the PIN in the configuration changes.",
                      reply.error_text())
            if not reply.timed_out:
                try:
                    with open(self.PinMarker, "w", encoding="ascii") as marker:
                        marker.write(self._pin_hash())
                except OSError:
                    pass
            return False
        try:
            os.remove(self.PinMarker)
        except OSError:
            pass
        log.info("PIN accepted")
        for attempt in range(15):
            if self.command(gsm.ATCPINQ, 5).find(b"+CPIN:") == "READY":
                break
            time.sleep(1)
        return True

    # --------------------------------------------------------------- sending

    def sendSmsToNumber(self, number, message) -> bool:
        """Queue an SMS. Returns False when the request is not valid."""
        number = normalize_number(number)
        if not NUMBER_RE.match(number):
            log.error("SMS not sent: '%s' is not a valid phone number", number)
            return False
        if not isinstance(message, str) or message == "":
            log.error("SMS not sent: the text is empty")
            return False
        self.Outgoing.put((number, message))
        return True

    def _send(self, number: str, message: str):
        data, shown = self.encodeUTF8toGSM7(message)
        if len(data) > SMS_MAX_CHARS:
            log.warning("SMS text has %d characters, shortened to %d", len(data), SMS_MAX_CHARS)
            data = data[:SMS_MAX_CHARS]
            shown = shown[:SMS_MAX_CHARS]
        log.info("Sending SMS to %s: %s", number, shown)
        sent = self._send_encoded(number, data)
        self._event("sent", number=number, text=shown, ok=sent)

    def _send_encoded(self, number: str, data: bytes) -> bool:
        reply = self.command(gsm.ATCMGW + '"' + number + '"', 10, want_prompt=True)
        if not reply.prompt:
            log.error("... SMS not sent, the modem did not accept the number: %s", reply.error_text())
            return False
        reply = self.send_raw(data + b"\x1a", 20)
        message_id = reply.find(b"+CMGW:")
        if not reply.ok or message_id is None or not message_id.isdigit():
            if reply.timed_out:
                self.send_raw(b"\x1b", 2)   # leave text entry
            log.error("... SMS not sent, the modem did not store the text: %s", reply.error_text())
            return False
        reply = self.command(gsm.ATCMSS + message_id, 90)
        # the stored copy is removed by the next readNewSms()
        if reply.ok:
            log.info("... SMS sent")
            return True
        log.error("... SMS not sent, refused by the modem or network: %s", reply.error_text())
        return False

    # ------------------------------------------------------------------ USSD

    def sendUssd(self, code) -> bool:
        """Queue a USSD code such as *104*# (credit check). The network's answer
        is handed over like a received SMS from the sender "USSD"."""
        code = re.sub(r"\s", "", str(code))
        if not USSD_RE.match(code):
            log.error("USSD code not sent: '%s' does not look like *123# (only digits, * and #)", code)
            return False
        self.Outgoing.put((None, code))
        return True

    def _ussd(self, code: str):
        log.info("Sending USSD code %s", code)
        if not self._ussd_prepared:
            self._ussd_prepared = True
            self.command("AT^USSDMODE=0", 5)   # Huawei: let the modem do the text coding; others refuse, no harm
        reply = self.command('AT+CUSD=1,"' + code + '",15', 15)
        if not reply.ok and not reply.timed_out:
            # some modems only take the code packed into 7-bit hex
            packed = pack7(code.encode("ascii")).hex().upper()
            reply = self.command('AT+CUSD=1,"' + packed + '",15', 15)
        if not reply.ok:
            log.error("... USSD code refused by the modem: %s", reply.error_text())
            return
        match = self.wait_unsolicited(CUSD_RE, 45)
        if match is None:
            log.error("... no answer to the USSD code from the network")
            self.command("AT+CUSD=2", 5)
            return
        status, raw, coding = match.group(1), match.group(2), match.group(3)
        if raw is None:
            log.error("... the network ended the USSD request without an answer (status %s)",
                      status.decode("ascii"))
            return
        text = self.decodeUssd(raw, int(coding))
        if status == b"1":
            self.command("AT+CUSD=2", 5)       # the network waits for a reply; close the dialogue
        log.info("... USSD answer: %s", text)
        self._event("ussd", code=code, text=text)
        self.OnSms(USSD_SENDER, text)

    @staticmethod
    def decodeUssd(raw: bytes, coding: int) -> str:
        raw = raw.strip()
        if HEX_RE.match(raw):
            data = bytes.fromhex(raw.decode("ascii"))
            if coding & 0x0c == 0x08:                       # UCS2
                return data.decode("utf-16-be", "replace").strip()
            return gsm.decodeGSM7toUTF8(unpack7(data)).strip()
        return gsm.decodeGSM7toUTF8(raw).strip()

    @staticmethod
    def encodeUTF8toGSM7(message: str):
        """Returns (bytes for the modem, the text as it will really be sent)."""
        codes = bytearray()
        shown = []
        for char in message:
            for piece in gsm._to_gsm_chars(char):
                codes.append(GSM_ENCODE[piece])
                shown.append(piece)
        return bytes(codes), "".join(shown)

    @staticmethod
    def _to_gsm_chars(char: str) -> str:
        if char in SEND_REPLACE:
            return SEND_REPLACE[char]
        if char in GSM_ENCODE:
            return char
        # letters with accents GSM does not know (ě š č ř ž ý á í ů ...) lose the accent
        plain = "".join(c for c in unicodedata.normalize("NFKD", char) if not unicodedata.combining(c))
        if plain and all(c in GSM_ENCODE for c in plain):
            return plain
        return "?"

    # ------------------------------------------------------------- receiving

    @staticmethod
    def decodeGSM7toUTF8(data: bytes) -> str:
        result = []
        escape = False
        for code in data:
            if escape:
                escape = False
                result.append(sms_alpha_ext.get(code, "?"))
            elif code == 0x1b:
                escape = True
            elif code < len(sms_alpha):
                result.append(sms_alpha[code])
            else:
                result.append("?")
        return "".join(result)

    def isAuthorized(self, number: str) -> bool:
        return comparable_number(number) in self.Auth

    def readNewSms(self) -> list:
        """Read everything stored in the modem, delete it, return accepted SMS."""
        reply = self.command(gsm.ATCMGL + '"ALL"', 20)
        if not reply.ok:
            log.debug("Listing SMS failed: %s", reply.error_text())
            return []
        stored = []
        current = None
        for line in reply.lines:
            if line.startswith(b"+CMGL:") and (current is None or current["text"]):
                fields = line[len(b"+CMGL:"):].decode("ascii", "replace").split(",")
                if len(fields) >= 3 and fields[0].strip().isdigit():
                    current = {"id": fields[0].strip(), "status": fields[1].strip().strip('"'),
                               "number": fields[2].strip().strip('"'), "text": []}
                    stored.append(current)
                    continue
            if current is not None and not (current["text"] and line.startswith(b"^")):
                current["text"].append(line)
        accepted = []
        for sms in stored:
            lines = sms["text"]
            if sms is stored[-1] and lines and lines[-1].strip() == b"OK":
                lines = lines[:-1]
            body = b"\r\n".join(lines).rstrip(b"\r\n")
            if sms["status"] in ("REC UNREAD", "REC READ"):
                if self.isAuthorized(sms["number"]):
                    accepted.append((sms["number"], self.decodeGSM7toUTF8(body)))
                else:
                    log.warning("SMS from %s ignored, the number is not among the allowed numbers", sms["number"])
            if not self.command(gsm.ATCMGD + sms["id"] + ",0", 10).ok:
                log.warning("Could not delete SMS %s from the modem", sms["id"])
        return accepted

    # ----------------------------------------------------------------- worker

    def _work(self):
        try:
            while self._running:
                try:
                    number, message = self.Outgoing.get(timeout=1)
                    if number is None:
                        self._ussd(message)
                    else:
                        self._send(number, message)
                    continue
                except queue.Empty:
                    pass
                if time.monotonic() >= self._next_status:
                    self.readStatus()
                for number, text in self.readNewSms():
                    log.info("SMS received from %s: %s", number, text)
                    self.OnSms(number, text)
        except ModemLost as err:
            if self._running:
                self.OnFatal("Connection to the modem was lost: %s" % err)
        except Exception as err:  # never die silently
            log.exception("Unexpected error")
            self.OnFatal("Unexpected error: %s" % err)
