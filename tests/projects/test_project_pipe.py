"""Vertrag der lokalen Projekt-Pipe ohne CLI oder Änderung der Standardkanäle."""

from array import array
from contextlib import contextmanager, nullcontext
import fcntl
import os
from pathlib import Path
import tempfile
from termios import FIONREAD
from threading import Thread
import unittest
from unittest.mock import patch

from sentinel.projects import project_pipe


_END = b"\0OK\n"
_LIMIT = 65536
_ERROR = (ValueError, OSError)


@contextmanager
def _small_pipe(frame, *, eof=True, flags=0):
    reader, writer = os.pipe2(flags)
    try:
        if frame and os.write(writer, frame) != len(frame):
            raise AssertionError("Testframe wurde nicht vollständig geschrieben")
        if eof:
            os.close(writer)
            writer = None
        yield reader
    finally:
        os.close(reader)
        if writer is not None:
            os.close(writer)


class ProjectPipeTests(unittest.TestCase):
    def test_receive_exact_binary_data_and_preserve_descriptor(self):
        for data in (b"x", b"\xff\0OK\n\x00\r\n"):
            for flags in (0, os.O_NONBLOCK):
                with self.subTest(data=data, flags=flags), _small_pipe(
                    data + _END, flags=flags
                ) as reader:
                    before = fcntl.fcntl(reader, fcntl.F_GETFL)
                    result = project_pipe.receive(reader, len(data))
                    self.assertIsInstance(result, bytes)
                    self.assertEqual(result, data)
                    self.assertEqual(fcntl.fcntl(reader, fcntl.F_GETFL), before)
                    self.assertEqual(os.read(reader, 1), b"")

    def test_size_boundary_with_complete_frames(self):
        for size in (_LIMIT, _LIMIT + 1):
            with self.subTest(size=size):
                data = (bytes(range(256)) * 257)[:size]
                reader, writer = os.pipe()
                errors = []

                def write_frame():
                    try:
                        with os.fdopen(writer, "wb") as stream:
                            stream.write(data + _END)
                    except OSError as error:
                        errors.append(error)

                # Der Frame darf größer als der Pipe-Puffer sein.
                producer = Thread(target=write_frame, daemon=True)
                try:
                    producer.start()
                except BaseException:
                    os.close(reader)
                    os.close(writer)
                    raise
                try:
                    if size == _LIMIT:
                        self.assertEqual(project_pipe.receive(reader, size), data)
                    else:
                        with self.assertRaises(_ERROR):
                            project_pipe.receive(reader, size)
                finally:
                    os.close(reader)
                    producer.join(timeout=1)
                    self.assertFalse(producer.is_alive())
                if size == _LIMIT:
                    self.assertEqual(errors, [])
                elif errors:
                    self.assertIsInstance(errors[0], BrokenPipeError)

    def test_rejects_bad_size_and_non_exact_frames(self):
        for size, frame in (
            (-1, _END),
            (0, _END),
            (2, b"x" + _END),
            (1, b"x"),
            (1, b"x\0OK"),
            (1, b"x\0NO\n"),
            (1, b"x" + _END + b"y" + _END),
        ):
            with self.subTest(size=size, frame=frame), _small_pipe(frame) as reader:
                before = fcntl.fcntl(reader, fcntl.F_GETFL)
                with self.assertRaises(_ERROR):
                    project_pipe.receive(reader, size)
                self.assertEqual(fcntl.fcntl(reader, fcntl.F_GETFL), before)

    def test_rejects_bad_descriptor_or_pipe_direction(self):
        reader, writer = os.pipe()
        try:
            for fd in (-1, 0, 1, 2, "3", writer):
                with self.subTest(fd=fd), self.assertRaises(_ERROR):
                    project_pipe.receive(fd, 1)
            self.assertEqual(fcntl.fcntl(writer, fcntl.F_GETFL) & os.O_ACCMODE, os.O_WRONLY)
        finally:
            os.close(writer)
            os.close(reader)

    def test_rejects_regular_file_and_named_fifo(self):
        with tempfile.TemporaryDirectory() as directory:
            regular = Path(directory) / "regular"
            regular.write_bytes(b"x" + _END)
            fifo = Path(directory) / "fifo"
            os.mkfifo(fifo)
            for path in (regular, fifo):
                with self.subTest(path=path.name):
                    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                    try:
                        if path == fifo:
                            with os.fdopen(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK), "wb") as stream:
                                stream.write(b"x" + _END)
                        with self.assertRaises(_ERROR):
                            project_pipe.receive(fd, 1)
                        self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE,
                                         os.O_RDONLY)
                    finally:
                        os.close(fd)

    def test_deadline_is_exclusive_and_clock_must_not_regress(self):
        start = 10
        deadline = start + 5_000_000_000
        for now in (deadline - 1, deadline, start - 1, True, 12.5):
            with self.subTest(now=now), _small_pipe(b"x" + _END) as reader:
                with patch.object(project_pipe, "monotonic_ns", side_effect=_clock(start, now)):
                    if now == deadline - 1:
                        self.assertEqual(project_pipe.receive(reader, 1), b"x")
                    else:
                        with self.assertRaises(_ERROR):
                            project_pipe.receive(reader, 1)

    def test_no_trailer_after_late_payload(self):
        stamp = 0
        write = os.write

        def late(fd, data):
            nonlocal stamp
            count = write(fd, data)
            stamp = 5_000_000_000
            return count

        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as result:
            with (os.fdopen(writer, "wb"),
                  patch.object(project_pipe, "_private_pipe", return_value=nullcontext(writer)),
                  patch.object(project_pipe, "monotonic_ns", lambda: stamp),
                  patch.object(os, "write", late), self.assertRaises(TimeoutError)):
                project_pipe.send(b"x")
            self.assertEqual(result.read(), b"x")

    def test_complete_frame_without_eof_times_out(self):
        start = 10
        deadline = start + 5_000_000_000
        with _small_pipe(b"x" + _END, eof=False) as reader:
            before = fcntl.fcntl(reader, fcntl.F_GETFL)

            def after_start():
                yield start
                while True:
                    # Bytes sofort lesen lassen; erst das ausstehende EOF ist zu spät.
                    pending = array("i", [0])
                    fcntl.ioctl(reader, FIONREAD, pending)
                    yield deadline - 1 if pending[0] else deadline

            with patch.object(project_pipe, "monotonic_ns",
                              side_effect=after_start()):
                with self.assertRaises(_ERROR):
                    project_pipe.receive(reader, 1)
            self.assertEqual(fcntl.fcntl(reader, fcntl.F_GETFL), before)


def _clock(start, now):
    yield start
    while True:
        yield now
