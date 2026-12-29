"""Opt-in, anonymous, unencrypted OPC UA read lab on IPv4 loopback.

IW is the held simulator input image; QW is the commanded simulator output
image (zero in STOP), not physical feedback. No client roles are certified;
local processes can read the exposed words. Importing starts nothing.
"""

import sys
import threading
import uuid

from sentinel.protocols.modbus_read import report_to_stderr


_HOST = "127.0.0.1"
_NAMESPACE = "urn:sentinel:simulator:words"
_SDK_VERSION = "3.0.1"
_INTERVAL = 0.25
_JOIN_TIMEOUT = 0.5


def _address(value):
    return type(value) is int and 0 <= value <= 125 and value != 2


def _word(value):
    return type(value) is int and 0 <= value <= 0xFFFF


def _sample(rows, stations):
    """Validate the entire copy before exposing any word; None means unusable."""
    if type(rows) is not tuple or len(rows) > len(stations):
        return None
    words = {}
    for row in rows:
        if type(row) is not tuple or len(row) != 3:
            return None
        address, inputs, outputs = row
        if (not _address(address) or address not in stations or address in words
                or not _word(inputs) or not _word(outputs)):
            return None
        words[address] = (inputs, outputs)
    return words


def _bad(ua, code):
    return ua.DataValue(StatusCode=ua.StatusCode(code))


class OpcUaReader:
    """A one-shot daemon worker with a fixed, independent station allowlist.

    current() consumes the sample once. The simulator returns False or a
    nonblocking guard to check before each node and after the last write.
    External reads and SDK calls already in flight cannot be recalled.
    """

    def __init__(self, port, stations, snapshot, *, current, stopping,
                 report=report_to_stderr):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Der OPC-UA-Port muss zwischen 1024 und 65535 liegen.")
        if type(stations) not in (tuple, list, set, frozenset) or not 1 <= len(stations) <= 125:
            raise ValueError("Ungültige OPC-UA-Stationsfreigabe")
        selected = tuple(stations)
        if not all(map(_address, selected)) or len(set(selected)) != len(selected):
            raise ValueError("Ungültige OPC-UA-Stationsfreigabe")
        if not all(map(callable, (snapshot, current, stopping, report))):
            raise ValueError("Ungültiger OPC-UA-Callback")
        self._port = port
        self._stations = frozenset(selected)
        self._snapshot = snapshot
        self._current = current
        self._stopping = stopping
        self._report_callback = report
        self._stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._attempted = False
        self._thread = None

    def _is_stopping(self):
        return self._stop.is_set() or self._stopping()

    def _report(self, message):
        try:
            self._report_callback(f"OPC UA: {message}")
        except Exception:
            pass  # Diagnostics must not disrupt simulator or cleanup.

    def start(self) -> None:
        try:
            if self._is_stopping():
                return
            with self._lifecycle:
                if self._attempted or self._stop.is_set():
                    return
                self._attempted = True
                thread = threading.Thread(target=self._run, name="opcua-reader", daemon=True)
                self._thread = thread
            if not self._is_stopping():
                thread.start()
        except Exception:
            self._stop.set()
            self._report("Der lokale Worker konnte nicht gestartet werden.")

    def close(self) -> None:
        """Request stop and join for at most 0.5 s, not an SDK I/O deadline.

        The worker owns SDK cleanup. This does not cancel an in-flight call
        or guarantee the listener has already been released when close returns.
        """
        self._stop.set()
        with self._lifecycle:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=_JOIN_TIMEOUT)
            except RuntimeError:
                pass  # Thread.start failed or close raced with it.

    def _run(self):
        try:
            if self._is_stopping():
                return
            from importlib import metadata

            try:
                installed = metadata.version("asyncua")
            except metadata.PackageNotFoundError:
                installed = None
            if self._is_stopping():
                return
            if installed != _SDK_VERSION or sys.version_info < (3, 11):
                self._report("Adapter bleibt aus: Python ab 3.11 und separat bereitgestelltes "
                             f"asyncua=={_SDK_VERSION} sind erforderlich.")
                return

            import asyncio
            from asyncua import Server, ua

            if not self._is_stopping():
                asyncio.run(self._serve(Server, ua, asyncio.sleep))
        except Exception:
            if not self._stop.is_set():
                self._report("Der lokale Adapter konnte nicht ausgeführt werden.")
        finally:
            self._stop.set()

    async def _publish(self, ua, nodes, words):
        # The simulator supplies a guard bound to this single publication.
        # A plain boolean is the original one-shot callback contract.
        guard = self._current() if words is not None else False
        if callable(guard) or guard is True:
            for address, index, node in nodes:
                if self._is_stopping():
                    return
                pair = words.get(address)
                write = node.write_data_value
                if pair is None:
                    value = _bad(ua, ua.StatusCodes.BadNoCommunication)
                else:
                    value = ua.DataValue(Value=ua.Variant(pair[index], ua.VariantType.UInt16),
                                         StatusCode=ua.StatusCode(ua.StatusCodes.Good))
                if guard is not True and guard() is not True:
                    break
                if self._is_stopping():
                    return
                await write(value)
            else:
                # The last await can itself span a STOP or replacement.
                if self._is_stopping() or guard is True or guard() is True:
                    return

        # Also invalidate earlier Good writes. Never resample mid-round.
        for _, _, node in nodes:
            if self._is_stopping():
                return
            write = node.write_data_value
            value = _bad(ua, ua.StatusCodes.BadNoCommunication)
            if self._is_stopping():
                return
            await write(value)

    async def _serve(self, Server, ua, sleep):
        """Run one SDK instance through the internal SDK/test-double seam."""
        server = None
        started = False
        failure = None
        try:
            if self._is_stopping():
                return
            server = Server()
            if self._is_stopping():
                return
            await server.init()
            if self._is_stopping():
                return
            await server.set_application_uri(f"urn:uuid:{uuid.uuid4()}")
            if self._is_stopping():
                return
            server.allow_remote_admin(False)
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            server.set_identity_tokens([ua.AnonymousIdentityToken])
            server.set_endpoint(f"opc.tcp://{_HOST}:{self._port}/sentinel/")
            server.socket_address = (_HOST, self._port)
            if self._is_stopping():
                return
            idx = await server.register_namespace(_NAMESPACE)

            nodes = []
            for address in sorted(self._stations):
                for index, suffix in enumerate(("IW", "QW")):
                    if self._is_stopping():
                        return
                    name = f"S{address}.{suffix}"
                    node = await server.nodes.objects.add_variable_with_id(
                        ua.NodeId(name, idx), ua.QualifiedName(name, idx),
                        ua.Variant(0, ua.VariantType.UInt16))
                    if self._is_stopping():
                        return
                    await node.set_read_only()
                    if self._is_stopping():
                        return
                    write = node.write_data_value
                    waiting = _bad(ua, ua.StatusCodes.BadWaitingForInitialData)
                    if self._is_stopping():
                        return
                    await write(waiting)
                    nodes.append((address, index, node))

            if self._is_stopping():
                return
            await server.start()
            started = True
            while not self._is_stopping():
                words = _sample(self._snapshot(), self._stations)
                if self._is_stopping():
                    return
                await self._publish(ua, nodes, words)
                if self._is_stopping():
                    return
                await sleep(_INTERVAL)
        except Exception:
            failure = ("Der lokale Adapter wurde wegen eines Fehlers beendet." if started
                       else "Der lokale Adapter konnte nicht gestartet werden.")
        finally:
            try:
                if server is not None:
                    await server.stop()
            except Exception:
                cleanup = "Die Freigabe des SDK-Servers konnte nicht bestätigt werden."
                failure = f"{failure} {cleanup}" if failure else cleanup
            finally:
                self._stop.set()
                if failure is not None:
                    self._report(failure)
