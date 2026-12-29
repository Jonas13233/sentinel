"""Opt-in MQTT 3.1.1 QoS 0 publisher for local simulator station words.

Use only with a separately trusted local test broker without bridges. The
connection is plaintext; the simulator cannot control broker access or
forwarding, and sending is not evidence of delivery. Importing starts nothing.
Wire format: OASIS MQTT 3.1.1 §§1.5.3, 2.2.3, 3.1–3.3, 3.14 and 4.7.3.
"""

import json
import os
import secrets
import socket
import threading
import time


TOPIC = "sentinel/simulator/v1/words"
DISCONNECT = b"\xe0\x00"
_CONNACK = b"\x20\x02\x00\x00"
_MAX_REMAINING_LENGTH = 268435455
_HOST = "127.0.0.1"
_INTERVAL = 1.0
_TRANSFER_TIMEOUT = 2.0
_IO_SETUP_RESERVE = 0.001
_NOTICE_BUSY = threading.Lock()


def remaining_length(number: int) -> bytes:
    if type(number) is not int or not 0 <= number <= _MAX_REMAINING_LENGTH:
        raise ValueError("Ungültige MQTT-Paketlänge")
    encoded = bytearray()
    while True:
        number, digit = divmod(number, 128)
        encoded.append(digit | (0x80 if number else 0))
        if not number:
            return bytes(encoded)


def utf8_field(text: str) -> bytes:
    if type(text) is not str or len(text) > 0xFFFF:
        raise ValueError("Ungültiges MQTT-UTF-8-Feld")
    for char in text:
        cp = ord(char)
        # Also exclude the controls and noncharacters discouraged by MQTT.
        if (cp <= 0x1F or 0x7F <= cp <= 0x9F or 0xD800 <= cp <= 0xDFFF
                or 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFF) >= 0xFFFE):
            raise ValueError("Unzulässiges MQTT-Zeichen")
    data = text.encode("utf-8")  # U+FEFF, if present, is preserved.
    if len(data) > 0xFFFF:
        raise ValueError("MQTT-UTF-8-Feld zu lang")
    return len(data).to_bytes(2, "big") + data


def connect_packet(client_id: str) -> bytes:
    if (type(client_id) is not str or not 1 <= len(client_id) <= 23
            or not client_id.isascii() or not client_id.isalnum()):
        raise ValueError("Ungültige portable MQTT-Client-ID")
    body = b"\x00\x04MQTT\x04\x02\x00\x00" + utf8_field(client_id)
    return b"\x10" + remaining_length(len(body)) + body


def publish_packet(topic: str, payload: bytes) -> bytes:
    if type(topic) is not str or not topic or "+" in topic or "#" in topic:
        raise ValueError("Ungültiges MQTT-Topic")
    if type(payload) is not bytes:
        raise ValueError("MQTT-Payload muss aus Bytes bestehen")
    field = utf8_field(topic)
    return b"\x30" + remaining_length(len(field) + len(payload)) + field + payload


def _valid_address(address) -> bool:
    return type(address) is int and 0 <= address <= 125 and address != 2


def _word(value) -> bool:
    return type(value) is int and 0 <= value <= 0xFFFF


def _telemetry_payload(rows, stations) -> bytes:
    if type(rows) is not tuple or len(rows) > 125:
        raise ValueError("Ungültiges MQTT-Stationsabbild")
    records = []
    seen = set()
    for row in rows:
        if type(row) is not tuple or len(row) != 3:
            raise ValueError("Ungültiges MQTT-Stationsabbild")
        address, inputs, outputs = row
        if (not _valid_address(address) or address in seen
                or (stations is not None and address not in stations)
                or not _word(inputs) or not _word(outputs)):
            raise ValueError("Ungültiges MQTT-Stationsabbild")
        seen.add(address)
        records.append({"address": address, "inputs": inputs, "outputs": outputs})
    records.sort(key=lambda record: record["address"])
    return json.dumps({"version": 1, "stations": records}, separators=(",", ":")).encode("utf-8")


def telemetry_payload(rows) -> bytes:
    """Encode current station rows; no matching station means an empty list."""
    return _telemetry_payload(rows, None)


def telemetry_packet(rows, stations) -> bytes:
    """Validate all rows against the worker's fixed allowlist before encoding."""
    return publish_packet(TOPIC, _telemetry_payload(rows, stations))


class _Stopped(Exception):
    pass


def _check_active(is_stopping, deadline, clock):
    if is_stopping():
        raise _Stopped
    remaining = deadline - clock()
    if is_stopping():
        raise _Stopped
    if remaining <= 0:
        raise TimeoutError("MQTT-Zeitbudget abgelaufen")
    return remaining


def _prepare_io(client, is_stopping, deadline, clock):
    remaining = _check_active(is_stopping, deadline, clock)
    # Budget setup as well. If it takes too long, correct at most once.
    for _ in range(2):
        timeout = remaining - min(_IO_SETUP_RESERVE, remaining / 2)
        client.settimeout(timeout)
        remaining = _check_active(is_stopping, deadline, clock)
        if timeout <= remaining:
            return timeout
    raise TimeoutError("MQTT-I/O konnte nicht rechtzeitig beginnen")


def _write_notice(message: str) -> None:
    # Avoid buffered stderr: a stuck pipe must not hold its shutdown lock.
    os.write(2, (message + "\n").encode("utf-8"))


class MqttPublisher:
    """One-shot worker with a fixed station allowlist and no pending samples.

    The optional current callback returns a bool or a sample-bound guard.
    The simulator guard also checks the time left after reacquiring its lock.
    Checks are best effort: scheduling can intervene before connect/sendall,
    so runtime replacement or stop is not atomic with socket calls. The software
    deadline limits new I/O and does not cancel calls already in progress.
    A failing connection ends the worker.
    """

    def __init__(self, port, stations, snapshot, *, stopping=None, current=None,
                 socket_factory=None, report=_write_notice, encode=telemetry_packet):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Der MQTT-Port muss zwischen 1024 und 65535 liegen.")
        if (type(stations) not in (tuple, frozenset, list, set)
                or not 1 <= len(stations) <= 125):
            raise ValueError("Ungültige MQTT-Stationsfreigabe")
        selected = tuple(stations)
        if not all(map(_valid_address, selected)):
            raise ValueError("Ungültige MQTT-Stationsfreigabe")
        allowed = frozenset(selected)
        if not 1 <= len(allowed) <= 125 or len(allowed) != len(selected):
            raise ValueError("Ungültige MQTT-Stationsfreigabe")
        if (not callable(snapshot) or (stopping is not None and not callable(stopping))
                or (current is not None and not callable(current))
                or (socket_factory is not None and not callable(socket_factory))
                or not callable(report) or not callable(encode)):
            raise ValueError("Ungültiger MQTT-Callback")
        self._port = port
        self._stations = allowed
        self._snapshot = snapshot
        self._encode = encode
        self._stopping = stopping
        self._current = current
        self._socket_factory = socket_factory
        self._report_callback = report
        self._connect = connect_packet(secrets.token_hex(11))
        self._stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._thread = None

    def _is_stopping(self) -> bool:
        if not self._stop.is_set() and self._stopping is not None and self._stopping():
            self._stop.set()
        return self._stop.is_set()

    def _report(self, message: str) -> None:
        # At most one asynchronous notice globally, no queue and no data values.
        if not _NOTICE_BUSY.acquire(blocking=False):
            return

        def notice():
            try:
                self._report_callback(message)
            except Exception:
                pass
            finally:
                _NOTICE_BUSY.release()

        try:
            threading.Thread(target=notice, name="mqtt-notice", daemon=True).start()
        except Exception:
            _NOTICE_BUSY.release()

    def start(self) -> None:
        try:
            if self._is_stopping():
                return
            with self._lifecycle:
                if self._thread is not None or self._stop.is_set():
                    return
                thread = threading.Thread(target=self._run, name="mqtt-publisher", daemon=True)
                self._thread = thread
            if not self._is_stopping():
                thread.start()
        except Exception:
            self._stop.set()
            self._report("MQTT: Der lokale Publisher konnte nicht gestartet werden.")

    def close(self) -> None:
        """Request stop; an in-flight call is not cancelled. The worker owns its socket."""
        self._stop.set()
        with self._lifecycle:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=0.5)
            except RuntimeError:
                pass  # Start failed, or close raced with thread.start().

    def _run(self) -> None:
        try:
            while self._publish_once():
                if self._stop.wait(_INTERVAL):
                    return
        except Exception:
            if not self._stop.is_set():
                self._report("MQTT: Der lokale Publisher wurde wegen eines Fehlers beendet.")
        finally:
            self._stop.set()

    def _publish_once(self, *, clock=time.monotonic) -> bool:
        """One connection; return False on stop, let any failure end the worker."""
        deadline = clock() + _TRANSFER_TIMEOUT
        stopping = self._is_stopping
        factory = socket.socket if self._socket_factory is None else self._socket_factory

        def prepare(client):
            return _prepare_io(client, stopping, deadline, clock)

        try:
            _check_active(stopping, deadline, clock)
            client = factory(socket.AF_INET, socket.SOCK_STREAM)
            try:
                prepare(client)
                client.connect((_HOST, self._port))
                prepare(client)
                client.sendall(self._connect)

                received = 0
                while received < len(_CONNACK):
                    prepare(client)
                    chunk = client.recv(len(_CONNACK) - received)
                    _check_active(stopping, deadline, clock)
                    end = received + len(chunk)
                    if not chunk or chunk != _CONNACK[received:end]:
                        raise ValueError("Ungültiger MQTT-CONNACK")
                    received = end

                _check_active(stopping, deadline, clock)
                rows = self._snapshot()
                _check_active(stopping, deadline, clock)
                if rows is not None:
                    packet = self._encode(rows, self._stations)
                    send = client.sendall
                    timeout = prepare(client)
                    guard = self._current is None or self._current()
                    remaining = _check_active(stopping, deadline, clock)
                    if timeout <= remaining:
                        # Unter der Simulatorsperre nur die Zeit ablesen,
                        # nie den Socket anfassen oder neu abtasten.
                        def slack_seconds():
                            return deadline - clock() - timeout

                        if callable(guard):
                            guard = guard(slack_seconds=slack_seconds)
                        if guard is True and not self._stop.is_set():
                            send(packet)
                prepare(client)
                client.sendall(DISCONNECT)
            finally:
                client.close()
            _check_active(stopping, deadline, clock)
            return True
        except _Stopped:
            return False
