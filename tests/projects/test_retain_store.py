"""Offline-Tests der Simulator-Checkpoints (nur temporäre Verzeichnisse)."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from sentinel.projects.project_store import build_runtime
from sentinel.projects.retain_store import MAX_FILE_BYTES, RetainError, restore_checkpoint, save_checkpoint
from runtime import Runtime


SOURCE = """VAR RETAIN
    Latched : BOOL;
    Data : STRUCT Alarm : BOOL := TRUE; Ready : BOOL; END_STRUCT;
END_VAR
VAR
    Work : BOOL;
    Delay : TON;
END_VAR
Latched := S5.I0;
Data.Alarm := NOT Latched;
Data.Ready := Latched;
Work := TRUE;
Delay(IN := TRUE, PT := T#1ms);
S5.Q0 := Work;
"""
SYMBOL = {"name": "Sensor", "address": 5, "port": "I", "bit": 0}
INITIAL = {"LATCHED": False, "DATA.ALARM": True, "DATA.READY": False}
SAVED = {"LATCHED": True, "DATA.ALARM": False, "DATA.READY": True}


def _runtime(source=SOURCE, addresses=(5, 6), symbols=(SYMBOL,)):
    return build_runtime({"program": source, "addresses": list(addresses), "symbols": list(symbols)})


def _digest(data):
    body = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


class RetainStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "test.project.json"
        self.checkpoint = self.project.with_name(self.project.name + ".retain.json")

    def _save(self):
        runtime = _runtime()
        runtime.restore_retained(SAVED)
        save_checkpoint(self.project, runtime)
        return self.checkpoint.read_bytes()

    def _fail_consume_fsync(self, *, fail_again=False):
        fsync = os.fsync
        failed = False

        def sync(fd):
            nonlocal failed
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                if not failed and not self.checkpoint.exists():
                    failed = True
                    raise OSError("consume sync failure")
                if failed and fail_again:
                    raise OSError("recovery sync failure")
            return fsync(fd)

        return patch("sentinel.projects.retain_store.os.fsync", side_effect=sync)

    def _assert_recovery_copy(self, data, error):
        copies = list(self.project.parent.glob(".*.retain.json.recovery"))
        self.assertEqual(len(copies), 1)
        self.assertIn(copies[0].name, str(error))
        self.assertEqual(copies[0].read_bytes(), data)

    def _assert_restore_fails(self, data, text, runtime=None):
        self.checkpoint.write_bytes(data)
        runtime = _runtime() if runtime is None else runtime
        previous = runtime.retained_values()
        with self.assertRaisesRegex(RetainError, text):
            restore_checkpoint(self.project, runtime)
        self.assertEqual(self.checkpoint.read_bytes(), data)
        self.assertEqual(runtime.retained_values(), previous)

    def test_round_trip_only_marked_values_and_consumption(self):
        runtime = _runtime()
        runtime.set_mode("RUN")
        self.assertEqual(runtime.scan({5: 1, 6: 0}, now_ns=0), {5: 1, 6: 0})
        runtime.scan({5: 1, 6: 0}, now_ns=1_000_000)
        self.assertTrue(runtime.state()["locals"]["DELAY.Q"])
        save_checkpoint(self.project, runtime)
        data = json.loads(self.checkpoint.read_bytes())
        self.assertEqual(data.pop("checksum"), _digest(data))
        self.assertEqual(data, {"version": 1, "values": SAVED, "project_sha256": _digest(
            {"program": SOURCE, "addresses": [5, 6], "symbols": [SYMBOL]})})
        self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

        restored = _runtime()
        # set_program erhält die rohen Zeilenenden, anders als build_runtime.
        restored.set_program(SOURCE.replace("\n", "\r\n"))
        restore_checkpoint(self.project, restored)
        state = restored.state()
        self.assertEqual(state["locals"], {**SAVED, "WORK": False, "DELAY.Q": False, "DELAY.ET": 0})
        self.assertEqual(state["mode"], "STOP")
        self.assertTrue(all(not s["inputs"] and not s["outputs"] for s in state["stations"]))
        self.assertFalse(self.checkpoint.exists())
        self.assertFalse(self.project.exists())

        # A startet, wird verbraucht; B endet ohne Retains; A startet wieder kalt.
        other_project = _runtime(source="S5.Q0 := S5.I0;")
        save_checkpoint(self.project, other_project)
        cold = _runtime()
        restore_checkpoint(self.project, cold)
        self.assertEqual(cold.retained_values(), INITIAL)
        self.assertFalse(self.checkpoint.exists())

    def test_missing_path_file_directory_and_empty_values(self):
        runtime = _runtime()
        restore_checkpoint(None, runtime)
        save_checkpoint(None, runtime)
        restore_checkpoint(self.project, runtime)
        absent = self.project.parent / "absent" / self.project.name
        restore_checkpoint(absent, runtime)
        save_checkpoint(absent, Runtime())
        save_checkpoint(self.project, Runtime())
        self.assertEqual(runtime.retained_values(), INITIAL)
        self.assertEqual(list(self.project.parent.iterdir()), [])

    def test_missing_checkpoint_probes_file_sync_link_and_directory_sync(self):
        order = []
        fsync, link = os.fsync, os.link

        def checked_fsync(fd):
            order.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return fsync(fd)

        def checked_link(*args, **kwargs):
            order.append("link")
            return link(*args, **kwargs)

        runtime = _runtime()
        with (patch("sentinel.projects.retain_store.os.fsync", side_effect=checked_fsync),
              patch("sentinel.projects.retain_store.os.link", side_effect=checked_link)):
            restore_checkpoint(self.project, Runtime())
            self.assertEqual(order, [])
            restore_checkpoint(self.project, runtime)
        self.assertEqual(order, ["file", "link", "directory"])
        self.assertEqual(runtime.retained_values(), INITIAL)
        self.assertEqual(list(self.project.parent.iterdir()), [])

    def test_missing_checkpoint_rejects_denied_probe_even_with_existing_lock_directory(self):
        lockdir = self.project.with_name(self.project.name + ".retain.lock")
        lockdir.mkdir()
        open_file = os.open
        for error in (errno.EROFS, errno.EACCES):
            def denied(path, flags, *args, **kwargs):
                if flags & os.O_CREAT:
                    self.assertTrue(flags & os.O_EXCL)
                    raise OSError(error, "Testdatei nicht anlegbar")
                return open_file(path, flags, *args, **kwargs)

            runtime = _runtime()
            with self.subTest(errno=error), patch("sentinel.projects.retain_store.os.open", side_effect=denied):
                with self.assertRaisesRegex(RetainError, "Speicherprobe fehlgeschlagen") as caught:
                    restore_checkpoint(self.project, runtime)
                self.assertEqual(caught.exception.__cause__.errno, error)
                self.assertEqual(runtime.retained_values(), INITIAL)
                self.assertEqual(list(self.project.parent.iterdir()), [lockdir])

    def test_missing_checkpoint_failed_link_or_sync_cleans_probe_files(self):
        fsync = os.fsync

        def fail_directory_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EACCES, "directory fsync")
            return fsync(fd)

        for operation, failure in (("link", OSError(errno.EACCES, "link")),
                                   ("fsync", OSError(errno.EACCES, "file fsync")),
                                   ("fsync", fail_directory_sync)):
            with (self.subTest(failure=failure),
                  patch(f"sentinel.projects.retain_store.os.{operation}", side_effect=failure)):
                with self.assertRaisesRegex(RetainError, rf"Speicherprobe fehlgeschlagen.*{operation}"):
                    restore_checkpoint(self.project, _runtime())
            self.assertEqual(list(self.project.parent.iterdir()), [])

    def test_missing_checkpoint_probe_preserves_foreign_link_destination(self):
        token = UUID(int=1)
        target = self.project.parent / f".{token.hex}.retain.json.probe.link"
        target.write_bytes(b"foreign")
        with patch("sentinel.projects.retain_store.uuid4", return_value=token):
            with self.assertRaisesRegex(RetainError, "Speicherprobe fehlgeschlagen"):
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(list(self.project.parent.iterdir()), [target])
        self.assertEqual(target.read_bytes(), b"foreign")

    def test_changes_to_program_symbols_station_order_and_empty_schema(self):
        raw = self._save()
        for runtime in (_runtime(source=SOURCE + "(* Änderung *)"),
                        _runtime(symbols=({**SYMBOL, "bit": 2},)),
                        _runtime(symbols=()), _runtime(addresses=(6, 5)), Runtime()):
            with self.subTest(runtime=runtime):
                self._assert_restore_fails(raw, "aktuellen Projektstand", runtime)

    def test_bad_checkpoint_is_preserved_and_can_be_renamed_for_cold_start(self):
        raw = self._save()
        bogus = (
            (b"\xff", "UTF-8"), (raw[:20], "JSON"), (b"[]", "Schema"),
            (b" " * (MAX_FILE_BYTES + 1), "64 KiB"),
            (raw.replace(b'"version":1', b'"version":1,"version":1'), "Doppelter"),
            (raw.replace(b'"LATCHED":true', b'"LATCHED":true,"LATCHED":true'), "Doppelter"),
            (raw.replace(b'"LATCHED":true', b'"LATCHED":false'), "Prüfsumme"),
        )
        for index, (data, error) in enumerate(bogus):
            with self.subTest(case=index):
                self.assertNotEqual(data, raw)
                self._assert_restore_fails(data, error)
        old = self.checkpoint.with_suffix(".old")
        self.checkpoint.rename(old)
        runtime = _runtime()
        restore_checkpoint(self.project, runtime)
        self.assertEqual(runtime.retained_values(), INITIAL)
        self.assertEqual(old.read_bytes(), bogus[-1][0])

    def test_exact_schema_version_and_bool_values_even_with_matching_checksum(self):
        data = json.loads(self._save())
        data.pop("checksum")
        malformed = (
            ({"version": True}, "Version"), ({"version": 1.0}, "Version"), ({"version": 2}, "Version"),
            ({"mode": "RUN"}, "Schema"), ({"values": []}, "Namen oder BOOL"),
            ({"values": {}}, "Namen oder BOOL"), ({"values": {**SAVED, "WORK": False}}, "Namen oder BOOL"),
            ({"values": {**SAVED, "LATCHED": 1}}, "Namen oder BOOL"),
            ({"values": {**SAVED, "LATCHED": "true"}}, "Namen oder BOOL"),
            ({"values": {name.lower(): value for name, value in SAVED.items()}}, "Namen oder BOOL"),
        )
        for change, error in malformed:
            with self.subTest(change=change):
                body = {**data, **change}
                self._assert_restore_fails(json.dumps({**body, "checksum": _digest(body)}).encode(), error)
        self._assert_restore_fails(json.dumps(data).encode(), "Schema")

    def test_runtime_refusal_does_not_consume_checkpoint(self):
        data = self._save()
        runtime = _runtime()
        runtime.set_mode("RUN")
        self._assert_restore_fails(data, "Retain-Checkpoint", runtime)
        runtime.set_mode("STOP")
        restore_checkpoint(self.project, runtime)
        self.assertEqual(runtime.retained_values(), SAVED)

    def test_rejects_nonregular_entries_and_never_touches_symlink_target(self):
        data = self._save()
        target = self.project.parent / "other.json"
        self.checkpoint.rename(target)
        self.checkpoint.symlink_to(target)
        for exists in (True, False):
            if not exists:
                target.unlink()
            with self.subTest(target_exists=exists):
                with self.assertRaisesRegex(RetainError, "Symlink"):
                    restore_checkpoint(self.project, _runtime())
                with self.assertRaisesRegex(RetainError, "nicht überschrieben"):
                    save_checkpoint(self.project, _runtime())
                self.assertTrue(self.checkpoint.is_symlink())
                if exists:
                    self.assertEqual(target.read_bytes(), data)
        self.checkpoint.unlink()
        self.checkpoint.mkdir()
        with self.assertRaisesRegex(RetainError, "reguläre Dateien"):
            restore_checkpoint(self.project, _runtime())
        self.assertTrue(self.checkpoint.is_dir())

    def test_save_collision_preserves_already_present_checkpoint_with_or_without_retains(self):
        data = self._save()
        for runtime in (_runtime(), Runtime()):
            with self.subTest(runtime=runtime), self.assertRaisesRegex(RetainError, "nicht überschrieben"):
                save_checkpoint(self.project, runtime)
            self.assertEqual(self.checkpoint.read_bytes(), data)
            self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

    def test_destination_created_during_publish_is_not_overwritten(self):
        link = os.link

        def collision(*args, **kwargs):
            self.checkpoint.write_bytes(b"foreign")
            return link(*args, **kwargs)

        with patch("sentinel.projects.retain_store.os.link", side_effect=collision):
            with self.assertRaisesRegex(RetainError, "nicht überschrieben"):
                save_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), b"foreign")
        self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

    def test_replaced_checkpoint_during_restore_is_not_deleted(self):
        data = self._save()
        initial = self.checkpoint.with_suffix(".old")
        runtime = _runtime()

        def replace_entry(_values):
            self.checkpoint.rename(initial)
            self.checkpoint.write_bytes(b"foreign")

        with patch.object(runtime, "restore_retained", side_effect=replace_entry):
            with self.assertRaisesRegex(RetainError, "ausgetauscht"):
                restore_checkpoint(self.project, runtime)
        self.assertEqual(self.checkpoint.read_bytes(), b"foreign")
        self.assertEqual(initial.read_bytes(), data)
        self.assertEqual(set(self.project.parent.iterdir()), {self.checkpoint, initial})

    def test_consumed_checkpoint_survives_recovery_cleanup_failure(self):
        raw = self._save()
        unlink = os.unlink

        def deny_cleanup(path, **kwargs):
            if str(path).endswith(".recovery"):
                raise PermissionError(errno.EACCES, "Recoverydatei nicht löschbar")
            return unlink(path, **kwargs)

        runtime = _runtime()
        with (patch("sentinel.projects.retain_store.os.unlink", side_effect=deny_cleanup),
              self.assertLogs("retain_store", level="WARNING") as logs):
            restore_checkpoint(self.project, runtime)
        self.assertEqual(runtime.retained_values(), SAVED)
        self.assertFalse(self.checkpoint.exists())
        self.assertEqual(len(logs.output), 1)
        warning = logs.output[0]
        self.assertIn("RETAIN-Werte übernommen", warning)
        self.assertNotIn("Kaltstart", warning)
        self.assertNotIn("LATCHED", warning)
        self._assert_recovery_copy(raw, warning)
        self.assertIn(str(next(self.project.parent.iterdir())), warning)

    def test_restore_consume_fsync_failure_republishes_exact_bytes_and_can_retry(self):
        raw = b" \t" + self._save() + b"\n\t"
        self.checkpoint.write_bytes(raw)
        with self._fail_consume_fsync():
            with self.assertRaisesRegex(RetainError, r"consume sync failure.*Checkpoint wiederhergestellt"):
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), raw)
        self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

        runtime = _runtime()
        restore_checkpoint(self.project, runtime)
        self.assertEqual(runtime.retained_values(), SAVED)
        self.assertEqual(list(self.project.parent.iterdir()), [])

    def test_restore_staging_directory_fsync_failure_does_not_remove_checkpoint(self):
        raw = self._save()
        fsync = os.fsync

        def sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("staging directory sync failure")
            return fsync(fd)

        with patch("sentinel.projects.retain_store.os.fsync", side_effect=sync):
            with self.assertRaisesRegex(RetainError, "staging directory sync failure"):
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), raw)
        self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

    def test_restore_republish_link_failure_leaves_recovery_copy(self):
        raw = self._save()
        with (self._fail_consume_fsync(),
              patch("sentinel.projects.retain_store.os.link", side_effect=OSError("recovery link failure"))):
            with self.assertRaisesRegex(RetainError, r"consume sync failure.*recovery link failure") as error:
                restore_checkpoint(self.project, _runtime())
        self.assertFalse(self.checkpoint.exists())
        self._assert_recovery_copy(raw, error.exception)

    def test_restore_republish_collision_preserves_foreign_file_and_recovery_copy(self):
        raw = self._save()
        link = os.link

        def collision(*args, **kwargs):
            self.checkpoint.write_bytes(b"foreign")
            return link(*args, **kwargs)

        with self._fail_consume_fsync(), patch("sentinel.projects.retain_store.os.link", side_effect=collision):
            with self.assertRaisesRegex(RetainError, r"consume sync failure.*nicht bestätigt") as error:
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), b"foreign")
        self._assert_recovery_copy(raw, error.exception)

    def test_restore_republished_checkpoint_replaced_before_verification_leaves_recovery_copy(self):
        raw = self._save()
        link = os.link
        foreign = self.project.parent / "foreign"
        foreign.write_bytes(b"foreign")

        def replace_entry(*args, **kwargs):
            link(*args, **kwargs)
            foreign.replace(self.checkpoint)

        with self._fail_consume_fsync(), patch("sentinel.projects.retain_store.os.link", side_effect=replace_entry):
            with self.assertRaisesRegex(RetainError, r"consume sync failure.*ausgetauscht") as error:
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), b"foreign")
        self._assert_recovery_copy(raw, error.exception)

    def test_restore_republish_fsync_failure_leaves_recovery_copy(self):
        raw = self._save()
        with self._fail_consume_fsync(fail_again=True):
            with self.assertRaisesRegex(RetainError, r"consume sync failure.*recovery sync failure") as error:
                restore_checkpoint(self.project, _runtime())
        self.assertEqual(self.checkpoint.read_bytes(), raw)
        self._assert_recovery_copy(raw, error.exception)

    def test_restore_invalid_checkpoint_never_restores_or_creates_recovery_copy(self):
        raw = self._save().replace(b'"LATCHED":true', b'"LATCHED":false')
        runtime = _runtime()
        with (patch.object(runtime, "restore_retained") as restore,
              patch("sentinel.projects.retain_store.os.fsync", side_effect=OSError("unexpected sync")) as sync):
            self._assert_restore_fails(raw, "Prüfsumme", runtime)
        restore.assert_not_called()
        sync.assert_not_called()
        self.assertEqual(list(self.project.parent.iterdir()), [self.checkpoint])

    def test_locked_checkpoint_is_not_consumed_by_second_start(self):
        data = self._save()
        runtime = _runtime()
        with self.checkpoint.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(RetainError):
                restore_checkpoint(self.project, runtime)
            self.assertEqual(self.checkpoint.read_bytes(), data)
            self.assertEqual(runtime.retained_values(), INITIAL)
        restore_checkpoint(self.project, runtime)
        self.assertEqual(runtime.retained_values(), SAVED)

    def test_temporary_name_collision_is_not_overwritten_or_removed(self):
        token = UUID(int=1)
        path = self.project.parent / f".{token.hex}.retain.json.tmp"
        path.write_bytes(b"foreign")
        with patch("sentinel.projects.retain_store.uuid4", return_value=token):
            with self.assertRaisesRegex(RetainError, "Temporäre Datei existiert bereits"):
                save_checkpoint(self.project, _runtime())
        self.assertEqual(path.read_bytes(), b"foreign")
        self.assertEqual(list(self.project.parent.iterdir()), [path])

    def test_file_fsync_precedes_publish_and_directory_fsync_follows(self):
        order = []
        fsync, link = os.fsync, os.link

        def checked_fsync(fd):
            order.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return fsync(fd)

        def checked_link(*args, **kwargs):
            order.append("link")
            return link(*args, **kwargs)

        with (patch("sentinel.projects.retain_store.os.fsync", side_effect=checked_fsync),
              patch("sentinel.projects.retain_store.os.link", side_effect=checked_link)):
            save_checkpoint(self.project, _runtime())
        self.assertEqual(order, ["file", "link", "directory"])

    def test_failure_syncing_temporary_file_does_not_publish_or_leave_it(self):
        with patch("sentinel.projects.retain_store.os.fsync", side_effect=OSError("sync failure")):
            with self.assertRaisesRegex(RetainError, "sync failure"):
                save_checkpoint(self.project, _runtime())
        self.assertEqual(list(self.project.parent.iterdir()), [])
