"""Eine kurze, vorläufige Stationsmeldung im laufenden Speichertakt."""

from contextlib import contextmanager
import io
import os
import re
import stat

from sentinel.services.console_output import check_output


@contextmanager
def bind(writer, station, addresses):
    """Nur die vor RUN gewählte Terminal- oder Pipe-Ausgabe, niemals eine Datei."""
    stations = {f"S{a}": a for a in addresses}
    if type(station) is not str or station not in stations:
        raise ValueError("Für --taktbild eine Projektstation wie S5 wählen.")
    address = stations[station]
    check_output(writer)
    if type(writer) is not io.TextIOWrapper or writer.encoding.lower() not in ("utf-8", "utf8"):
        raise ValueError("Taktbild erfordert eine UTF-8-Standardausgabe.")
    # dup allein würde O_NONBLOCK mit der normalen Ausgabe und ggf.
    # anderen Prozessen teilen. Nur einen geprüften, fixierten Endpunkt
    # über procfs als eigene offene Dateibeschreibung erneut öffnen.
    pinned = os.dup(writer.fileno())
    try:
        info = os.fstat(pinned)
        if not (stat.S_ISFIFO(info.st_mode) or
                (os.isatty(pinned) and re.fullmatch(r"/dev/pts/[0-9]+", os.ttyname(pinned)))):
            raise ValueError("Taktbild benötigt ein Linux-Pseudoterminal oder eine Pipe.")
        fd = os.open(f"/proc/self/fd/{pinned}", os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
    finally:
        os.close(pinned)
    try:
        if not os.path.samestat(info, os.fstat(fd)) or os.get_blocking(fd):
            raise OSError("Unabhängige Taktbild-Ausgabe nicht bestätigt.")

        def send(number, elapsed, inputs, outputs, step, verify):
            text = (f"Taktbild vorläufig · Bild {number} · +{elapsed} ns · {station} "
                    f"IW={inputs[address]} Soll-QW={outputs[address]}")
            if step is not None:
                text += f" · SFC {step[0]} → {step[1]}"
            data = (text + " · nur Speicher\n").encode("utf-8")
            check_output(writer)
            if (not os.path.samestat(info, os.fstat(writer.fileno())) or os.get_blocking(fd)
                    or len(data) > 512):
                raise OSError("Taktbild-Ausgabe nicht mehr bestätigt.")
            # Die STOP- und Bereitschaftszeilen sind bereits geleert. Ein
            # Schreibversuch, kein Warten oder Nachsenden eines alten Bilds.
            verify()
            written = os.write(fd, data)
            if type(written) is not int or written != len(data):
                raise OSError("Taktbild unvollständig ausgegeben.")

        yield send
    finally:
        os.close(fd)
