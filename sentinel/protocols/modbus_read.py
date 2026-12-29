"""Opt-in Modbus TCP for simulator snapshots; FC04 only.

Register 2*station is the held input image (IW); 2*station+1 is the
commanded output image (QW), not physical feedback. Unit IDs are echoed,
not used to select stations. Importing this module starts no listener.
"""

import os
import socket
import struct
import threading
import time
from typing import Callable, Optional, Protocol, Union


_MBAP = struct.Struct("!HHH")  # The first six bytes, excluding Unit ID.
_HOST = "127.0.0.1"
_ADU_TIMEOUT = 2.0
_IO_SETUP_RESERVE = 0.001
_MAX_ADUS = 128
_ACCEPT_TIMEOUT = 0.25
_BACKLOG = 2
_STDERR_BUSY = threading.Lock()


class _Release(Protocol):
    def __call__(self, *, slack_seconds: Callable[[], float]) -> bool: ...


_Current = Callable[[], Union[bool, _Release]]


class ModbusProtocolError(ValueError):
    """An invalid TCP ADU that must not receive an exception response."""


def _header(data: bytes) -> tuple[int, int]:
    if len(data) < _MBAP.size:
        raise ModbusProtocolError("Unvollständiger Modbus-TCP-Header")
    transaction, protocol, length = _MBAP.unpack_from(data)
    if protocol != 0 or not 2 <= length <= 254:
        raise ModbusProtocolError("Ungültiger Modbus-TCP-Header")
    return transaction, length


def _registers(words) -> dict[int, int]:
    # Validate the whole snapshot before exposing any of it.
    if type(words) is not tuple or len(words) > 125:
        raise ValueError("Ungültiges Stationsabbild")
    registers = {}
    for row in words:
        if type(row) is not tuple or len(row) != 3:
            raise ValueError("Ungültiges Stationsabbild")
        address, inputs, outputs = row
        if (
            type(address) is not int or not 0 <= address <= 125 or address == 2
            or type(inputs) is not int or not 0 <= inputs <= 0xFFFF
            or type(outputs) is not int or not 0 <= outputs <= 0xFFFF
            or 2 * address in registers
        ):
            raise ValueError("Ungültiges Stationsabbild")
        registers[2 * address] = inputs
        registers[2 * address + 1] = outputs
    return registers


def reply(adu: bytes, snapshot) -> bytes:
    """Answer exactly one ADU using at most one call to snapshot()."""
    if not isinstance(adu, bytes):
        raise ModbusProtocolError("Modbus-TCP-ADU muss aus Bytes bestehen")
    transaction, length = _header(adu)
    if len(adu) != _MBAP.size + length:
        raise ModbusProtocolError("Unpassende Modbus-TCP-Länge")

    unit, function = adu[6:8]
    if not 1 <= function <= 127:
        raise ModbusProtocolError("Ungültiger Modbus-Funktionscode")

    def response(pdu):
        return _MBAP.pack(transaction, 0, len(pdu) + 1) + bytes((unit,)) + pdu

    def exception(code):
        return response(bytes((function | 0x80, code)))

    if function != 4:
        return exception(1)
    if length != 6:
        return exception(3)
    start, count = struct.unpack_from("!HH", adu, 8)
    if not 1 <= count <= 125:
        return exception(3)
    if start + count > 0x10000:
        return exception(2)

    try:
        registers = _registers(snapshot())
    except Exception:
        return exception(4)
    try:
        values = tuple(registers[i] for i in range(start, start + count))
    except KeyError:
        return exception(2)
    return response(struct.pack(f"!BB{count}H", function, count * 2, *values))


def _prepare_io(client, budget) -> Optional[float]:
    remaining = budget()
    # Leave room for setup and recheck. If setup took longer, allow one
    # correction using the newly measured budget, never a busy retry loop.
    for _ in range(2):
        if remaining <= 0:
            return None
        timeout = remaining - min(_IO_SETUP_RESERVE, remaining / 2)
        client.settimeout(timeout)
        remaining = budget()
        if timeout <= remaining:
            return timeout
    return None


def _read_exact(client, size, budget) -> Optional[bytes]:
    data = bytearray()
    while len(data) < size:
        remaining = size - len(data)
        if not _prepare_io(client, budget):
            return None
        chunk = client.recv(remaining)
        if budget() <= 0 or not chunk:
            return None
        if len(chunk) > remaining:
            raise ModbusProtocolError("Modbus-TCP-Lesegrenze überschritten")
        data.extend(chunk)
    return bytes(data)


def serve_client(client, snapshot, stop, *, clock=time.monotonic, codec=reply,
                 stopping: Optional[Callable[[], bool]] = None,
                 current: Optional[_Current] = None) -> None:
    """Serve a bounded connection; the caller owns and closes the socket."""
    def is_stopping():
        return stop.is_set() or (stopping is not None and stopping())

    def budget():
        # Include the external stop check in the ADU budget. Check the
        # worker's own event even if it was set during the clock read.
        if stop.is_set():
            return 0.0
        now = clock()
        if not now < deadline:
            return 0.0
        if stopping is not None:
            if stopping():
                return 0.0
            after = clock()
            if not (now <= after < deadline):
                return 0.0
            now = after
        return 0.0 if stop.is_set() else deadline - now

    def capture():
        nonlocal captured
        words = snapshot()
        captured = words is not None
        return words

    try:
        for _ in range(_MAX_ADUS):
            if is_stopping():
                return
            # One software budget for header, body, snapshot and reply. I/O
            # already in progress is not cancelled by this check or by stop.
            deadline = clock() + _ADU_TIMEOUT
            header = _read_exact(client, _MBAP.size, budget)
            if header is None:
                return
            _, length = _header(header)
            body = _read_exact(client, length, budget)
            if body is None or budget() <= 0:
                return
            captured = False
            answer = codec(header + body, snapshot if current is None else capture)
            send = client.sendall
            timeout = _prepare_io(client, budget)
            if not timeout:
                return
            if current is not None:
                # Exceptions carry no station words. Never use an earlier
                # transaction's sample to authorize a data response.
                if type(answer) is not bytes or len(answer) < 9:
                    return
                if answer[7] == 4:
                    if not captured:
                        return
                    guard = current()
                    if guard is not True and not callable(guard):
                        return
                    if not (timeout <= budget()):
                        return
                    # The simulator consumes this ADU's guard under its lock.
                    # Only read the clock there; never touch the transport.
                    if callable(guard):
                        guard = guard(slack_seconds=lambda: deadline - clock() - timeout)
                    if guard is not True or stop.is_set():
                        return
                elif len(answer) != 9 or answer[7] != (body[1] | 0x80):
                    return
            send(answer)
            if budget() <= 0:
                return
    except (OSError, ModbusProtocolError):
        return


def report_to_stderr(message: str) -> None:
    """Drop notices while another write is pending, without changing fd flags."""
    if not _STDERR_BUSY.acquire(blocking=False):
        return

    def write_notice():
        try:
            # A full pipe can block this daemon, but not the listener or the
            # interpreter's buffered stderr flush at shutdown.
            os.write(2, (message + "\n").encode("utf-8"))
        except Exception:
            pass
        finally:
            _STDERR_BUSY.release()

    try:
        threading.Thread(target=write_notice, name="modbus-notice", daemon=True).start()
    except Exception:
        _STDERR_BUSY.release()


class ModbusReader:
    """One-shot, loopback-only listener, explicitly started by its owner."""

    def __init__(self, port, snapshot, *, socket_factory=None, report=report_to_stderr, codec=reply,
                 stopping: Optional[Callable[[], bool]] = None,
                 current: Optional[_Current] = None):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Der Modbus-TCP-Port muss zwischen 1024 und 65535 liegen.")
        self._port = port
        self._snapshot = snapshot
        self._current = current
        self._codec = codec
        self._socket_factory = socket_factory
        self._report_callback = report
        self._stopping = stopping
        self._stop = threading.Event()
        self._lifecycle = threading.RLock()
        self._attempted = False
        self._thread = None

    def _is_stopping(self) -> bool:
        return self._stop.is_set() or (self._stopping is not None and self._stopping())

    def start(self) -> None:
        try:
            with self._lifecycle:
                if self._attempted or self._stop.is_set():
                    return
                self._attempted = True
                thread = threading.Thread(target=self._run, name="modbus-reader", daemon=True)
                self._thread = thread
            if not self._is_stopping():
                thread.start()
        except Exception:
            self._stop.set()
            self._report("Der Modbus-TCP-Worker konnte nicht gestartet werden.")

    def close(self) -> None:
        """Request stop; the worker closes its own sockets as it exits."""
        self._stop.set()
        with self._lifecycle:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=0.5)
            except RuntimeError:
                # No join is possible if start failed or close won the race.
                pass

    def _report(self, message: str) -> None:
        try:
            self._report_callback(message)
        except Exception:
            pass  # Reporting failures must not affect simulator or cleanup.

    def _run(self) -> None:
        listener = None
        ready = False
        failure = None
        try:
            factory = self._socket_factory if self._socket_factory is not None else socket.socket
            if self._is_stopping():
                return
            listener = factory(socket.AF_INET, socket.SOCK_STREAM)
            if self._is_stopping():
                return
            listener.bind((_HOST, self._port))
            if self._is_stopping():
                return
            listener.listen(_BACKLOG)
            listener.settimeout(_ACCEPT_TIMEOUT)
            if self._is_stopping():
                return
            ready = True
            self._report("Der Modbus-TCP-Adapter ist auf 127.0.0.1 aktiv.")
            while not self._is_stopping():
                try:
                    client, peer = listener.accept()
                except (socket.timeout, TimeoutError):
                    continue
                try:
                    if not self._is_stopping() and peer[0] == _HOST:
                        serve_client(client, self._snapshot, self._stop,
                                     stopping=self._stopping, codec=self._codec, current=self._current)
                finally:
                    client.close()
        except Exception:
            if not self._stop.is_set():
                if ready:
                    failure = "Der Modbus-TCP-Adapter wurde wegen eines Fehlers beendet."
                else:
                    failure = "Der Modbus-TCP-Adapter konnte den lokalen Port nicht öffnen."
        finally:
            if listener is not None:
                try:
                    listener.close()
                except Exception:
                    failure = "Der Modbus-TCP-Listener konnte nicht geschlossen werden."
            if failure is not None:
                self._report(failure)
