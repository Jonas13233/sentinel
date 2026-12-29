"""Gemeinsame V2-Übernahme nur in den RAM; Testdateien und Speicherterminal."""

from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_map
from sentinel.projects.profile_console import ProfileStation, _command, select_profile
from runner_service import canonical_json
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.projects.test_profile_map import PROJECT, CHANNELS


def export_words(folder):
    """Synthetische Zuordnung für den Speicherbus: S3.I0–31 auf zwei Wörter."""
    stations = [{"address": a, "ident": 21 if a == 3 else 23} for a in (1, 2, 3)]
    symbols, links = [], []
    for i in range(32):
        for port in ("I", "Q"):
            name = f"Signal{port}{i}"
            symbols.append(dict(name=name, address=5+i//16, port=port, bit=i%16))
            address, bit = (3, i) if port == "I" else (1+i//16, i%16)
            links.append(dict(symbol=name, address=address, port=port, bit=bit))
    st = "".join(f"SignalQ{i} := SignalI{i};\n" for i in range(32))
    project = canonical_json(dict(version=2, addresses=[5, 6], program=st, symbols=symbols))
    channels = canonical_json(dict(format="sentinel-profile-map", version=1, master=0, stations=stations,
                                   project_sha256=sha256(project).hexdigest(), links=links))
    (folder / "projekt.json").write_bytes(project)
    (folder / "mischprofil.kanaele.json").write_bytes(channels)
    path = folder / "mischprofil.shadow.json"
    path.write_bytes(profile_map.preview(project, channels)[0])
    return path


class PackageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "Paket mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.project = self.folder / "projekt.json"
        self.channels = self.folder / "mischprofil.kanaele.json"
        self.profile = self.folder / "mischprofil.shadow.json"
        self.source = PROJECT.read_bytes()
        self.mapping = CHANNELS.read_bytes()
        self.raw, self.report, self.review = profile_map.preview(self.source, self.mapping)
        self.write(self.source, self.mapping, self.raw)
        self.station = ProfileStation()

    def write(self, source, mapping, raw):
        for path, data in zip((self.project, self.channels, self.profile), (source, mapping, raw)):
            path.write_bytes(data)

    def install(self):
        return self.station.install(self.station.prepare_package(self.folder).confirmation)

    def test_only_stand_of_checked_package_emits_bound_copy_before_legacy_line(self):
        prefix = "SENTINEL-MISCHPAKET"
        self.assertNotIn(prefix, _command(self.station, "stand"))
        single = self.station.prepare(self.profile)
        self.station.install(single["confirmation"])
        self.assertNotIn(prefix, _command(self.station, "stand"))
        previous = None
        for mapping in (self.mapping, self.mapping + b" ", self.mapping):
            self.channels.write_bytes(mapping)
            proposal = _command(self.station, f"paket-pruefen {self.folder}")
            self.assertNotIn(prefix, proposal)
            self.assertNotIn(prefix, _command(self.station, proposal.split("Nach Abgleich: ")[1]))
            job = self.station.installed
            self.assertNotIn(prefix, _command(self.station, "stop"))
            self.assertNotIn(prefix, _command(self.station, f"probe {job.installation} S5:0000 S6:0000 S7:00000000"))
            body = f"{prefix} 1 {job.installation} " + " ".join(
                sha256(x).hexdigest() for x in (self.source, mapping, self.raw))
            line = body + " " + sha256(body.encode("ascii")).hexdigest()
            status = _command(self.station, "stand").splitlines()
            self.assertEqual([x for x in status if x.startswith(prefix)], [line])
            self.assertTrue(status[-1].startswith("SENTINEL-MISCHSTAND 1 " + job.installation))
            if previous:
                self.assertEqual(previous[3], line.split()[3])
                self.assertNotEqual(previous[4], line.split()[4])
                self.assertEqual(previous[5], line.split()[5])
            previous = line.split()
        self.station._installed = replace(job, package=replace(job.package, channels=self.mapping + b" "))
        with self.assertRaisesRegex(ValueError, "RAM-Paket"):
            _command(self.station, "stand")

    def compare(self):
        return _command(self.station, f"paket-vergleichen {self.folder}")

    def test_existing_export_exact_bytes_and_no_disk_access_after_install(self):
        self.profile.unlink()
        profile_map._export(self.folder, self.raw)
        proposal = _command(self.station, f"paket-pruefen {self.folder}")
        self.assertIsNone(self.station.installed)
        self.assertIn(self.report, proposal)
        self.assertIn(self.review, proposal)
        self.assertIn("Start: S5.I0 → S7.I31", proposal)
        result = _command(self.station, proposal.split("Nach Abgleich: ")[1])
        job = self.station.installed
        self.assertIn("STOP · RAM-Stand " + job.installation, result)
        self.assertIn(self.review, result)
        self.assertEqual((job.package.project, job.package.channels), (self.source, self.mapping))
        self.assertEqual((job.source, job.target), (self.raw, self.raw))
        with self.assertRaises(FrozenInstanceError):
            job.package.channels = b""
        self.assertEqual(self.compare().count(": gleich"), 4)
        self.folder.rename(self.folder.with_name("verschoben"))
        with patch("sentinel.projects.profile_console.read_regular_file", side_effect=AssertionError):
            stand = _command(self.station, "stand")
            self.assertIn("Kopierzeile nur für Zielprofil", stand)
            digest = sha256(self.raw).hexdigest()
            self.assertEqual(stand.splitlines()[-1], f"SENTINEL-MISCHSTAND 1 {job.installation} {digest} {digest}")
            for sample, value in (("00000000", 0), ("00000080", 32768), ("00000000", 0)):
                reply = _command(self.station, f"probe {job.installation} S5:0000 S6:0000 S7:{sample}")
                self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={value}", reply)
        self.assertIsNone(ProfileStation().installed)

    def test_three_files_reread_even_if_profile_is_unchanged(self):
        old = self.install()
        other = self.source + b" "
        tagged = canonical_json({**json.loads(self.mapping), "project_sha256": sha256(other).hexdigest()})
        self.assertEqual(profile_map.preview(other, tagged)[0], self.raw)
        changed = canonical_json({**json.loads(self.mapping), "master": 9})
        for files in ((other, self.mapping, self.raw), (other, tagged, self.raw),
                      (self.source, self.mapping + b" ", self.raw), (self.source, self.mapping, self.raw+b"\n"),
                      (self.source, changed, profile_map.preview(self.source, changed)[0])):
            code = self.station.prepare_package(self.folder).confirmation
            self.write(*files)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.write(self.source, self.mapping, self.raw)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.assertIs(self.station.select(old.installation), old)
        self.channels.write_bytes(self.mapping + b" ")
        result = self.compare()
        self.assertIn("Kanaldateibytes: abweichend", result)
        self.assertEqual(result.count(": gleich"), 3)
        new = self.install()
        self.assertNotEqual(old.installation, new.installation)
        self.assertNotEqual(old.package.review, new.package.review)
        self.assertEqual(old.source, new.source)
        with self.assertRaises(ValueError):
            self.station.select(old.installation)

    def test_invalid_export_never_reported_as_matching_package(self):
        old = self.install()
        for change, same in ((self.raw+b"\n", "gleich"),
                             (self.raw.replace(b"S7.I31", b"S7.I30"), "abweichend")):
            self.profile.write_bytes(change)
            with self.assertRaisesRegex(ValueError, "nicht übernehmbar.*Profilbytes: abweichend.*Plan und ST: "+same):
                self.compare()
            with self.assertRaisesRegex(ValueError, "bytegleiche"):
                self.station.prepare_package(self.folder)
            self.assertIs(self.station.installed, old)
        self.profile.write_bytes(self.raw)
        self.channels.write_bytes(self.mapping.replace(b'"bit": 31', b'"bit": 32'))
        with self.assertRaisesRegex(ValueError, "Bit"):
            self.station.prepare_package(self.folder)

    def test_source_controls_are_escaped_and_zero_warning_survives_install(self):
        program = "(* \x1b[2J \u202e\nende *)\nLampe := NOT Start;"
        project = canonical_json({**json.loads(self.source), "program": program})
        channels = canonical_json({**json.loads(self.mapping), "project_sha256": sha256(project).hexdigest()})
        self.write(project, channels, profile_map.preview(project, channels)[0])
        proposal = _command(self.station, f"paket-pruefen {self.folder}")
        _command(self.station, proposal.split("Nach Abgleich: ")[1])
        for text in (proposal, _command(self.station, "stand")):
            self.assertIn("V2-Quelltext (JSON): " + json.dumps(program), text)
            self.assertNotIn("\x1b", text)
            self.assertNotIn("\u202e", text)
            self.assertIn("WARNUNG", text)
            self.assertIn("berechnet=32768", text)

    def test_recheck_report_and_replaced_ram(self):
        old = self.install()
        for changed in ((self.raw, self.report+"!", self.review), (self.raw, self.report, "0"*64)):
            key = self.station.prepare_package(self.folder).confirmation
            with patch.object(profile_map, "preview", return_value=changed):
                with self.assertRaisesRegex(ValueError, "Prüfergebnis"):
                    self.station.install(key)
                with self.assertRaisesRegex(ValueError, "RAM-Paket"):
                    self.station.select(old.installation)
            self.assertIs(self.station.installed, old)
        self.station._installed = replace(old, package=replace(old.package, profile=self.raw+b" "))
        with self.assertRaisesRegex(ValueError, "bytegleiche"):
            self.station.select(old.installation)

    def test_single_offer_across_commands_and_legacy_installation(self):
        old = self.install()
        for command in ("stop", "stand", "uebernehmen falsch", "paket-vergleichen "+str(self.folder),
                        "pruefen "+str(self.profile), "paket-pruefen "+str(self.folder), "unbekannt"):
            code = self.station.prepare_package(self.folder).confirmation
            if command in ("uebernehmen falsch", "unbekannt"):
                with self.assertRaises(ValueError):
                    _command(self.station, command)
            else:
                _command(self.station, command)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.assertIs(self.station.installed, old)
        self.assertIn("kein Quellenvergleich", _command(self.station, "vergleichen "+str(self.profile)))
        offer = _command(self.station, "pruefen "+str(self.profile))
        self.assertIn("Einzelprofil ersetzt das Paket", offer)
        _command(self.station, offer.split("Nach Abgleich: ")[1])
        with self.assertRaisesRegex(ValueError, "Kein vollständiges Paket"):
            self.compare()
        self.assertIn("Bisher nur Einzelprofil", _command(self.station, "paket-pruefen "+str(self.folder)))

    def test_symlinks_fifo_and_invalid_size_do_not_replace_ram(self):
        old = self.install()
        link = self.folder.with_name("link")
        link.symlink_to(self.folder)
        with self.assertRaises(OSError):
            self.station.prepare_package(link)
        for file in (self.project, self.channels, self.profile):
            data = file.read_bytes()
            for kind in ("missing", "link", "fifo", "empty", "large"):
                code = self.station.prepare_package(self.folder).confirmation
                file.unlink()
                if kind == "link":
                    file.symlink_to(PROJECT)
                elif kind == "fifo":
                    os.mkfifo(file)
                elif kind in ("empty", "large"):
                    file.write_bytes(b"" if kind == "empty" else data.ljust(65537))
                with self.assertRaises((ValueError, OSError)):
                    self.station.install(code)
                file.unlink(missing_ok=True)
                file.write_bytes(data)
                self.assertIs(self.station.installed, old)
        project = self.source.ljust(65536)
        mapping = canonical_json({**json.loads(self.mapping), "project_sha256": sha256(project).hexdigest()})
        self.write(project, mapping.ljust(65536), self.raw)
        self.assertEqual(self.install().source, self.raw)

    def test_offline_terminal_and_open_proposal_never_select_a_job(self):
        code, identity = "ab"*8, "cd"*16
        start = f"paket-pruefen {self.folder}\nuebernehmen {code}\n"
        for enabled, extra in ((False, ""), (True, f"paket-pruefen {self.folder}\n")):
            output = StringIO()
            script = StringIO(start + extra + f"nulllauf {identity}\nende\n")
            with patch("runner_service.secrets.token_hex", side_effect=[code, identity, code]):
                self.assertIsNone(select_profile(script, output, allow_shadow=enabled))
            self.assertIn("Abgelehnt:", output.getvalue())

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_32_symbol_pairs_real_rust_probe_and_reference(self):
        export_words(self.folder)
        job = self.install()
        backend = RustScan()
        for word in (0, 1, 65535, 65536, 1 << 31, 0xFFFFFFFF, 0):
            line = f"probe {job.installation} S1:0000 S2:0000 S3:{word.to_bytes(4, 'little').hex()}"
            python = _command(self.station, line)
            native = _command(self.station, line, backend)
            self.assertIn("Eingangsdekodierung: Rust", native)
            self.assertEqual([x for x in native.splitlines() if not x.startswith(("Scankern:", "Eingangsdekodierung:"))],
                             python.splitlines())
            self.assertIn(f"S1 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={word & 65535}", native)
            self.assertIn(f"S2 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={word >> 16}", native)
