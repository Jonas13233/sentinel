"""Vollständige lokale Konsolenausgabe prüfen. Keine Bestätigung durch den Empfänger."""

import io
import os


def check_output(stream):
    if stream is None or getattr(stream, "closed", False):
        raise OSError("Standardausgabe fehlt oder ist geschlossen.")
    if isinstance(stream, io.TextIOWrapper) and not isinstance(stream.buffer, io.BytesIO):
        try:
            ready = stream.writable() and os.get_blocking(stream.fileno())
        except (OSError, ValueError):
            ready = False
        if not ready:
            raise OSError("Beschreibbare, blockierende Standardausgabe erforderlich.")


def write_line(stream, text):
    check_output(stream)
    data = text + "\n"
    if isinstance(stream, io.TextIOWrapper) and isinstance(stream.buffer, io.RawIOBase):
        # Bei python -u kann TextIOWrapper trotz kurzer Rohschreiboperation
        # alle Zeichen bestätigen. Unter Linux direkt die Bytezahl prüfen.
        stream.flush()
        data = data.encode(stream.encoding)
        stream = stream.buffer
    count = stream.write(data)
    if type(count) is not int or count != len(data):
        raise OSError("Unvollständige Konsolenausgabe.")
    stream.flush()
