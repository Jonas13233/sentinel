"""GET-Aufbereitung leer bis Überlauf, ohne Socket, TLS, Scan oder reale Identität."""

from hashlib import sha256
import json
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from sentinel.monitoring.alarm_store import AlarmStore
from benchmarks.bench_state_poll import Poll, TimedLock
from sentinel.monitoring.event_store import EventStore
from hmi_service import HMIHandler
from sentinel.services.live_access import Principal
from runtime import Runtime
from tests.services.test_hmi_service import station


class OperatorPoll(HMIHandler, Poll):
    def __init__(self):
        self.server = station()
        self.server.watch.clock = lambda: self.server.watch.last
        self.path = "/api/hmi/state"
        self.wfile = self
        self.user = Principal("Beispiel", "Leitung")

    def _local(self):
        return True

    def _principal(self):
        return self.user


def sample(count):
    poll = Poll(Runtime([5], clock_ns=lambda: 0))
    poll.client_address = ("127.0.0.1", 12345)
    operator = OperatorPoll()
    events = EventStore(clock_ms=lambda: 1798000000123)
    alarms = AlarmStore(clock_ms=lambda: 1798000000123)
    events._project_id, alarms._project_id = "a" * 32, "b" * 32
    for _ in range(count):
        events.tick("STOP", "STOP", True, "INPUT")
        alarms.tick(failed=True, running=False)
        events.mode_change("STOP", "RUN")
        events.tick("RUN", "RUN", False)
        alarms.tick(failed=False, running=True)
        events.mode_change("RUN", "STOP")
    for reader in (poll, operator):
        reader.server.alarms = alarms
        reader.server.local_alarms = True
        reader.server.events = events
        reader.server.lock = TimedLock()
        with reader.server.lock:
            reader._run_epoch_locked()
            reader.server.run_epoch = "c" * 32
    return (("Ereignisse", poll, poll._events), ("Status", poll, poll._get_state),
            ("HMI", operator, operator.do_GET))


def measure(count, blocks=6, repeats=512):
    for title, reader, invoke in sample(count):
        lock = reader.server.lock
        # Nur für die Byteprobe feste synthetische Ticketfelder. In der Messung
        # selbst auch die normale Erzeugung der Angebote mitzählen.
        with patch("hmi_service.secrets.token_hex", return_value="d" * 32):
            invoke()
        assert reader.status == 200
        digest = sha256(reader.data).hexdigest()
        body = json.loads(reader.data)
        if title == "Ereignisse":
            assert len(body["events"]) == min(count * 4, 128)
            assert body["discarded"] == max(0, count * 4 - 128)
        else:
            assert len(body["alarm_status"]["alarms"]) == min(count, 32)
            assert body["alarm_status"]["revision"] == 2 * count
            if title == "HMI":
                assert bool(body["ack_ticket"]) == bool(count)

        totals, holds = [], []
        for _ in range(blocks):
            lock.total = 0
            start = perf_counter_ns()
            for _ in range(repeats):
                invoke()
                assert reader.status == 200
            totals.append((perf_counter_ns() - start) / repeats / 1000)
            holds.append(lock.total / repeats / 1000)
        yield title, digest, median(holds), median(totals)


def mutations(blocks=6, repeats=4096):
    """Je ein vollständiges Öffnen, Quittieren und Beheben bei vollem Alarmring."""
    store = AlarmStore(clock_ms=lambda: 1798000000123)

    def cycle(seq):
        store.tick(failed=True, running=False)
        if not store.acknowledge(seq):
            raise AssertionError("Quittierung fehlt")
        store.tick(failed=False, running=True)

    for seq in range(1, 33):
        cycle(seq)
    times = []
    for _ in range(blocks):
        start = perf_counter_ns()
        for _ in range(repeats):
            seq += 1
            cycle(seq)
        times.append((perf_counter_ns() - start) / repeats / 1000)
    snapshot = store.snapshot()
    assert snapshot["revision"] == 3 * seq and snapshot["discarded"] == seq - 32
    return median(times)


if __name__ == "__main__":
    print(f"Alarmwechsel µs {mutations():.2f}")
    print("Vorkommnisse Pfad SHA256 Sperre_µs Gesamt_µs")
    for n in (0, 1, 32, 70):
        for label, checksum, held, total in measure(n):
            print(n, label, checksum, f"{held:.2f}", f"{total:.2f}")
