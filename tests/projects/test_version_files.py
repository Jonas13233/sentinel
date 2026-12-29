"""Offline-Dateisicherheit der öffentlichen Projektversions-CLI."""

import builtins
import errno
import io
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import project_versions


SOURCE = b'{"version":1,"addresses":[5],"program":"S5.Q0 := S5.I0;"}\r\n'
ALTERNATE = b'{"addresses":[9], "program":"S9.Q0 := S9.I0;", "version":1}\r\n'
FOREIGN = b'Fremddaten: unveraendert lassen\n'


def _basename(path):
    return os.path.basename(os.fsdecode(path)) if not isinstance(path, int) else None


@contextmanager
def _guard_opens(*, forbidden=(), fifo=None):
    """Nebenpfade nie öffnen; eine fehlerhafte FIFO-Öffnung darf nicht hängen."""
    def guard(opener, *, low_level=False):
        def checked(path, *args, **kwargs):
            name = _basename(path)
            if name in forbidden:
                raise AssertionError(f'Fremdpfad geöffnet: {name}')
            if name == fifo and fifo is not None:
                flags = args[0] if low_level and args else kwargs.get('flags', 0)
                if not low_level or not flags & (os.O_NONBLOCK | getattr(os, 'O_PATH', 0)):
                    raise AssertionError('Blockierende FIFO-Öffnung')
            return opener(path, *args, **kwargs)
        return checked

    with (patch.object(os, 'open', guard(os.open, low_level=True)),
          patch.object(io, 'open', guard(io.open)),
          patch.object(builtins, 'open', guard(builtins.open))):
        yield


class VersionFileSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / 'archiv'
        self.first = self.archive / '0001.sentinel-rev'
        self.source = self.root / 'aktiv.json'
        self.source.write_bytes(SOURCE)
        self.alternate = self.root / 'alternativ.json'
        self.alternate.write_bytes(ALTERNATE)
        self.foreign = self.root / 'fremd.txt'
        self.foreign.write_bytes(FOREIGN)

    @staticmethod
    def _invoke(*args, stdout=None):
        with redirect_stdout(io.StringIO() if stdout is None else stdout) as out, redirect_stderr(io.StringIO()) as err:
            status = project_versions.main([str(arg) for arg in args])
        return status, out.getvalue() + err.getvalue()

    def _ok(self, *args):
        status, message = self._invoke(*args)
        self.assertEqual(status, 0, message)
        return message

    def _rejected(self, *args):
        status, message = self._invoke(*args)
        self.assertEqual(status, 1, (args, message))
        self.assertTrue(message.strip(), args)
        return message

    def _seed(self):
        self._ok('save', self.archive, self.source, '--label', 'Basis')
        self.assertEqual(set(self.archive.iterdir()), {self.first})
        return self.first.read_bytes()

    def _assert_neighbors_unchanged(self):
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertEqual(self.alternate.read_bytes(), ALTERNATE)
        self.assertEqual(self.foreign.read_bytes(), FOREIGN)

    def _assert_only_seed(self, seed):
        self.assertEqual(set(self.archive.iterdir()), {self.first})
        self.assertEqual(self.first.read_bytes(), seed)

    def _assert_private(self, path):
        self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path)

    def test_overlapping_saves_keep_exactly_one_owner_of_the_next_number(self):
        seed = self._seed()
        next_revision = self.archive / '0002.sentinel-rev'
        ready, resume = threading.Event(), threading.Event()
        open_file = os.open
        foreground = threading.current_thread()

        def delayed_open(path, flags, *args, **kwargs):
            if flags & os.O_CREAT and threading.current_thread() is not foreground:
                ready.set()
                if not resume.wait(10):
                    raise AssertionError('Erster Save blieb vor der Dateierstellung stehen')
            return open_file(path, flags, *args, **kwargs)

        # A hat die nächste Nummer bestimmt, aber noch keinen temporären
        # Eintrag erzeugt. B kann dieselbe Nummer ungehindert veröffentlichen.
        with (redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err,
              patch.object(os, 'open', delayed_open), ThreadPoolExecutor(max_workers=1) as pool):
            first = pool.submit(project_versions.main, ['save', str(self.archive), str(self.source),
                                                       '--label', 'Erster'])
            try:
                self.assertTrue(ready.wait(10), 'Erster Save erreichte die Dateierstellung nicht')
                self.assertEqual(set(self.archive.iterdir()), {self.first})
                second_status = project_versions.main(['save', str(self.archive), str(self.alternate),
                                                       '--label', 'Zweiter'])
                winner = next_revision.read_bytes()
            finally:
                resume.set()
            first_status = first.result(timeout=10)
        self.assertEqual((first_status, second_status), (1, 0), out.getvalue() + err.getvalue())
        self.assertEqual(set(self.archive.iterdir()), {self.first, next_revision})
        self.assertEqual(self.first.read_bytes(), seed)
        self.assertEqual(next_revision.read_bytes(), winner)
        restored = self.root / 'gewinner'
        self._ok('restore', self.archive, 2, restored)
        self.assertEqual((restored / 'projekt.json').read_bytes(), ALTERNATE)
        self._assert_neighbors_unchanged()

    def test_link_collision_preserves_file_or_symlink_created_at_publication(self):
        seed = self._seed()
        link = os.link
        for command in ('save', 'restore'):
            for kind in ('Datei', 'Symlink'):
                with self.subTest(command=command, kind=kind):
                    out = self.root / f'ziel-{kind}'
                    target = self.archive / '0002.sentinel-rev' if command == 'save' else out / 'projekt.json'
                    args = ('save', self.archive, self.alternate, '--label', 'Kollision') if command == 'save' else (
                        'restore', self.archive, 1, out)
                    injected = False

                    def insert_competing_entry(src, dst, *args, **kwargs):
                        nonlocal injected
                        if _basename(dst) == target.name and not injected:
                            injected = True
                            if kind == 'Symlink':
                                target.symlink_to(self.foreign)
                            else:
                                with target.open('xb') as f:
                                    f.write(FOREIGN)
                        return link(src, dst, *args, **kwargs)

                    with patch.object(os, 'link', insert_competing_entry):
                        self._rejected(*args)
                    self.assertTrue(injected)
                    self.assertEqual(target.is_symlink(), kind == 'Symlink')
                    if target.is_symlink():
                        self.assertEqual(target.readlink(), self.foreign)
                    self.assertEqual(target.read_bytes(), FOREIGN)
                    expected = {self.first, target} if command == 'save' else {target}
                    self.assertEqual(set(target.parent.iterdir()), expected)
                    self.assertEqual(self.first.read_bytes(), seed)
                    self._assert_neighbors_unchanged()
                    # Die eigene Kollisions-Fixture für den nächsten Durchlauf entfernen.
                    target.unlink()

    def test_no_replace_of_existing_restore_directories_files_or_links(self):
        seed = self._seed()
        empty = self.root / 'leer'
        empty.mkdir()
        occupied = self.root / 'belegt'
        occupied.mkdir()
        active_file = occupied / 'projekt.json'
        active_file.write_bytes(ALTERNATE)
        alias = self.root / 'alias'
        alias.symlink_to(occupied, target_is_directory=True)
        dangling = self.root / 'haengend'
        missing = self.root / 'nicht-da'
        dangling.symlink_to(missing, target_is_directory=True)

        for out in (empty, occupied, self.foreign, alias, dangling):
            with self.subTest(out=out.name):
                self._rejected('restore', self.archive, 1, out)
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(set(occupied.iterdir()), {active_file})
        self.assertEqual(active_file.read_bytes(), ALTERNATE)
        self.assertEqual(alias.readlink(), occupied)
        self.assertEqual(dangling.readlink(), missing)
        self.assertFalse(missing.exists())
        self._assert_only_seed(seed)
        self._assert_neighbors_unchanged()

    def test_no_restore_in_archive_even_through_parent_alias(self):
        seed = self._seed()
        alias = self.root / 'archiv-alias'
        alias.symlink_to(self.archive, target_is_directory=True)
        subdir = self.archive / 'unterordner'
        subdir.mkdir()
        for out in (self.archive, self.archive / 'neues', subdir / 'neues', alias / 'neues'):
            with self.subTest(out=out):
                self._rejected('restore', self.archive, 1, out)
        self.assertEqual(set(self.archive.iterdir()), {self.first, subdir})
        self.assertEqual(list(subdir.iterdir()), [])
        self.assertEqual(alias.readlink(), self.archive)
        self.assertEqual(self.first.read_bytes(), seed)

    def test_restore_rejects_directory_identity_of_parent_and_ancestor(self):
        seed = self._seed()
        alias = self.root / 'mount-alias'
        alias.mkdir()
        (alias / 'unterordner').mkdir()
        subdir = self.archive / 'unterordner'
        subdir.mkdir()
        open_file = os.open
        mapping = {alias: self.archive, alias / subdir.name: subdir}

        for apparent, actual in mapping.items():
            with self.subTest(parent=apparent):
                opened = []

                def open_alias(path, flags, *args, **kwargs):
                    if Path(os.fsdecode(path)) == apparent and flags & os.O_DIRECTORY:
                        opened.append(actual)
                        path = actual
                    return open_file(path, flags, *args, **kwargs)

                # Der Pfad sieht extern aus; open liefert einen FD auf dasselbe
                # Verzeichnis bzw. dessen Kind. Kein Mount wird angelegt.
                with patch.object(os, 'open', open_alias):
                    message = self._rejected('restore', self.archive, 1, apparent / 'neu')
                self.assertIn(actual, opened)
                self.assertIn('außerhalb', message.lower())
                self.assertFalse((apparent / 'neu').exists())
                self.assertFalse((actual / 'neu').exists())
        self.assertEqual(set(self.archive.iterdir()), {self.first, subdir})
        self.assertEqual(self.first.read_bytes(), seed)

    def test_save_and_restore_accept_dotdot_leaving_the_archive(self):
        self._seed()
        outside = self.archive / '..'
        self._ok('save', self.archive, outside / self.alternate.name, '--label', 'Extern')
        self._ok('restore', self.archive, 2, outside / 'neu')
        self.assertEqual((self.root / 'neu' / 'projekt.json').read_bytes(), ALTERNATE)
        self.assertEqual(set(self.archive.iterdir()), {self.first, self.archive / '0002.sentinel-rev'})

    def test_save_and_restore_keep_symlink_semantics_before_dotdot(self):
        parent = self.root / 'tatsaechlich'
        nested = parent / 'unterordner'
        nested.mkdir(parents=True)
        (parent / self.source.name).write_bytes(ALTERNATE)
        alias = self.root / 'link'
        alias.symlink_to(nested, target_is_directory=True)
        self._ok('save', self.archive, alias / '..' / self.source.name, '--label', 'Physischer Pfad')
        self._ok('restore', self.archive, 1, alias / '..' / 'neu')
        self.assertEqual((parent / 'neu' / 'projekt.json').read_bytes(), ALTERNATE)
        self.assertFalse((self.root / 'neu').exists())
        self._assert_neighbors_unchanged()

    def test_archive_endpoint_must_be_directory_without_symlink(self):
        seed = self._seed()
        alias = self.root / 'archiv-alias'
        alias.symlink_to(self.archive, target_is_directory=True)
        dangling = self.root / 'archiv-haengend'
        missing = self.root / 'nicht-da'
        dangling.symlink_to(missing, target_is_directory=True)
        out = self.root / 'rettung'
        for archive in (self.foreign, alias, dangling):
            with self.subTest(archive=archive.name):
                self._rejected('save', archive, self.alternate, '--label', 'Kein Ersatz')
                self._rejected('list', archive)
                self._rejected('check', archive, 1)
                self._rejected('restore', archive, 1, out)
        self.assertFalse(out.exists())
        self.assertFalse(missing.exists())
        self.assertEqual(alias.readlink(), self.archive)
        self.assertEqual(dangling.readlink(), missing)
        self._assert_only_seed(seed)
        self._assert_neighbors_unchanged()

    def test_archive_creation_does_not_create_missing_parent_tree(self):
        missing = self.root / 'fehlend'
        self._rejected('save', missing / 'eltern' / 'archiv', self.source, '--label', 'Kein Baum')
        self.assertFalse(missing.exists())
        self._assert_neighbors_unchanged()

    def test_revision_symlink_is_rejected_even_with_valid_container_at_destination(self):
        seed = self._seed()
        detached = self.root / 'gueltiger-container'
        self.first.rename(detached)
        self.first.symlink_to(detached)
        out = self.root / 'rettung'
        with _guard_opens(forbidden=(detached.name,)):
            self._rejected('check', self.archive, 1)
            self._rejected('restore', self.archive, 1, out)
            for args in (('list', self.archive), ('save', self.archive, self.source, '--label', 'Kein Ersatz')):
                self.assertRegex(self._rejected(*args), r'(?<!\d)0*1(?!\d)')
        self.assertFalse(out.exists())
        self.assertEqual(set(self.archive.iterdir()), {self.first})
        self.assertEqual(self.first.readlink(), detached)
        self.assertEqual(detached.read_bytes(), seed)
        self._assert_neighbors_unchanged()

    def test_save_rejects_missing_directory_fifo_and_symlink_sources(self):
        seed = self._seed()
        missing = self.root / 'nicht-da.json'
        directory = self.root / 'quelle-ordner'
        directory.mkdir()
        alias = self.root / 'quelle-link.json'
        alias.symlink_to(self.source)
        dangling = self.root / 'quelle-haengend.json'
        dangling.symlink_to(missing)
        fifo = self.root / 'quelle.fifo'
        os.mkfifo(fifo, 0o600)
        with _guard_opens(fifo=fifo.name):
            for source in (missing, directory, alias, dangling, fifo):
                with self.subTest(source=source.name):
                    self._rejected('save', self.archive, source, '--label', 'Keine Revision')
                    self._assert_only_seed(seed)
        self.assertFalse(missing.exists())
        self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual(alias.readlink(), self.source)
        self.assertEqual(dangling.readlink(), missing)
        self.assertTrue(stat.S_ISFIFO(fifo.lstat().st_mode))
        self._assert_neighbors_unchanged()

    def test_source_swapped_to_symlink_before_open_is_not_followed(self):
        seed = self._seed()
        original = self.root / 'urspruengliche-quelle.json'
        open_file = os.open
        injected = False

        def swap_source(path, flags, *args, **kwargs):
            nonlocal injected
            if _basename(path) == self.source.name and not injected:
                injected = True
                self.source.rename(original)
                # Der Link zeigt auf denselben Inode wie vor dem Austausch:
                # Ein bloßer Inode-Vergleich nach open würde ihn akzeptieren.
                self.source.symlink_to(original)
            return open_file(path, flags, *args, **kwargs)

        with patch.object(os, 'open', swap_source):
            self._rejected('save', self.archive, self.source, '--label', 'Ausgetauschte Quelle')
        self.assertTrue(injected)
        self.assertEqual(self.source.readlink(), original)
        self.assertEqual(original.read_bytes(), SOURCE)
        self._assert_only_seed(seed)
        self._assert_neighbors_unchanged()

    @unittest.skipUnless(hasattr(os, 'O_PATH') and hasattr(os, 'O_NOFOLLOW'),
                         'Der Test modelliert Linux-Pfadhandles und deren procfs-Wiederöffnung')
    def test_read_requires_a_pinned_regular_inode_and_rechecks_it(self):
        seed = self._seed()
        open_file, fstat, fdopen, close = os.open, os.fstat, os.fdopen, os.close
        pin_fd, read_fd = 90_000_001, 90_000_002  # Nur im Double vorhandene Handles.
        for path, args in ((self.source, ('save', self.archive, self.source, '--label', 'Kein Ersatz')),
                           (self.first, ('check', self.archive, 1))):
            regular = path.stat()
            special = os.stat_result((stat.S_IFCHR | 0o600, *regular[1:]))
            mismatches = {
                'anderer-Inode': os.stat_result((regular.st_mode, regular.st_ino + 1, *regular[2:])),
                'anderes-Gerät': os.stat_result((*regular[:2], regular.st_dev + 1, *regular[3:])),
                'anderer-Typ': special,
            }
            for fault in ('Typwechsel', 'procfs-fehlt', *mismatches, 'fstat-fehlt', 'fdopen-fehlt'):
                with self.subTest(command=args[0], fault=fault):
                    events, closed = [], []

                    def checked_open(name, flags, *args, **kwargs):
                        if _basename(name) == path.name:
                            # Der vorher reguläre Pfad liefert beim Festhalten ggf. das
                            # virtuelle Zeichengerät. Eine Leseöffnung wäre bereits zu spät.
                            required = os.O_PATH | os.O_NOFOLLOW
                            self.assertEqual(flags & required, required, 'Leseöffnung am Quellpfad')
                            events.append('festgehalten')
                            return pin_fd
                        if _basename(name) == str(pin_fd):
                            events.append('Leseöffnung versucht')
                            self.assertIn('Typ geprüft', events)
                            self.assertNotEqual(fault, 'Typwechsel', 'Leseöffnung eines Spezialobjekts')
                            self.assertEqual(flags & (os.O_ACCMODE | os.O_PATH), os.O_RDONLY)
                            if fault == 'procfs-fehlt':
                                raise FileNotFoundError(errno.ENOENT, 'procfs-Wiederöffnung (Test)')
                            return read_fd
                        return open_file(name, flags, *args, **kwargs)

                    def checked_fstat(fd):
                        if fd == pin_fd:
                            events.append('Typ geprüft')
                            return special if fault == 'Typwechsel' else regular
                        if fd == read_fd:
                            events.append('Erneutes fstat')
                            if fault == 'fstat-fehlt':
                                raise OSError(errno.EIO, 'fstat nach Wiederöffnung (Test)')
                            return mismatches.get(fault, regular)
                        return fstat(fd)

                    def checked_fdopen(fd, *args, **kwargs):
                        if fd in (pin_fd, read_fd):
                            events.append('fdopen')
                            self.assertEqual(fd, read_fd)
                            self.assertIn('Erneutes fstat', events, 'fdopen vor fstat')
                            self.assertEqual(fault, 'fdopen-fehlt', 'fdopen trotz ungeprüftem FD')
                            raise OSError(errno.EIO, 'fdopen nach erfolgreicher Prüfung (Test)')
                        return fdopen(fd, *args, **kwargs)

                    def checked_close(fd):
                        if fd in (pin_fd, read_fd):
                            closed.append(fd)
                        else:
                            return close(fd)

                    def deny_read(opener):
                        def checked(name, *args, **kwargs):
                            if name in (pin_fd, read_fd) or _basename(name) in (path.name, str(pin_fd)):
                                events.append('Lesezugriff versucht')
                                raise AssertionError('Lesezugriff ohne verifizierten regulären Inode')
                            return opener(name, *args, **kwargs)
                        return checked

                    with (patch.object(os, 'open', checked_open), patch.object(os, 'fstat', checked_fstat),
                          patch.object(os, 'fdopen', checked_fdopen), patch.object(os, 'close', checked_close),
                          patch.object(os, 'read', deny_read(os.read)), patch.object(io, 'open', deny_read(io.open)),
                          patch.object(builtins, 'open', deny_read(builtins.open))):
                        self._rejected(*args)
                    reopened = fault not in ('Typwechsel', 'procfs-fehlt')
                    expected = ['festgehalten', 'Typ geprüft']
                    if fault != 'Typwechsel':
                        expected.append('Leseöffnung versucht')
                    if reopened:
                        expected.append('Erneutes fstat')
                    if fault == 'fdopen-fehlt':
                        expected.append('fdopen')
                    self.assertEqual(events, expected)
                    self.assertCountEqual(closed, [pin_fd, read_fd] if reopened else [pin_fd])
                    self._assert_only_seed(seed)
                    self._assert_neighbors_unchanged()

    def test_save_rejects_source_inside_archive_without_opening_foreign_entries(self):
        seed = self._seed()
        archived_source = self.archive / 'fremd.json'
        archived_source.write_bytes(ALTERNATE)  # Gültige Projektdaten, trotzdem keine zulässige Quelle.
        sidecar = self.archive / 'projekt.json.retain.json'
        sidecar.write_bytes(FOREIGN)
        with _guard_opens(forbidden=(archived_source.name, sidecar.name)):
            self._rejected('save', self.archive, archived_source, '--label', 'Nicht aus dem Archiv')
        self.assertEqual(set(self.archive.iterdir()), {self.first, archived_source, sidecar})
        self.assertEqual(self.first.read_bytes(), seed)
        self.assertEqual(archived_source.read_bytes(), ALTERNATE)
        self.assertEqual(sidecar.read_bytes(), FOREIGN)
        self._assert_neighbors_unchanged()

    def test_retain_and_other_neighbor_files_are_not_opened_scanned_or_copied(self):
        self.archive.mkdir()
        archive_info = self.archive.stat()
        sidecar = self.source.with_name(self.source.name + '.retain.json')
        lock = self.source.with_name(self.source.name + '.retain.lock')
        hmi = self.root / 'hmi.json'
        lock.mkdir()
        marker = lock / 'marker'
        for artifact in (sidecar, marker, hmi):
            artifact.write_bytes(FOREIGN)
        out = self.root / 'rettung'

        def only_archive(scan):
            def checked(path='.'):
                location = os.fstat(path) if isinstance(path, int) else os.stat(path)
                self.assertTrue(os.path.samestat(location, archive_info), 'Scan außerhalb des Archivs')
                return scan(path)
            return checked

        with (_guard_opens(forbidden=(sidecar.name, lock.name, marker.name, hmi.name)),
              patch.object(os, 'scandir', only_archive(os.scandir)),
              patch.object(os, 'listdir', only_archive(os.listdir))):
            self._ok('save', self.archive, self.source, '--label', 'Ohne Nebendaten')
            self._ok('list', self.archive)
            self._ok('check', self.archive, 1)
            self._ok('restore', self.archive, 1, out)
        self.assertEqual(set(out.iterdir()), {out / 'projekt.json'})
        self.assertEqual((out / 'projekt.json').read_bytes(), SOURCE)
        self.assertEqual(set(self.archive.iterdir()), {self.first})
        self.assertEqual(set(lock.iterdir()), {marker})
        for artifact in (sidecar, marker, hmi):
            self.assertEqual(artifact.read_bytes(), FOREIGN)
        self._assert_neighbors_unchanged()

    def test_foreign_archive_entries_block_list_and_save_but_not_targeted_rescue(self):
        seed = self._seed()
        sidecar = self.archive / 'projekt.json.retain.json'
        sidecar.write_bytes(FOREIGN)
        directory = self.archive / 'anderes'
        directory.mkdir()
        marker = directory / 'marker'
        marker.write_bytes(FOREIGN)
        out = self.root / 'rettung'
        # Selbst die gültige externe Quelle darf vor der Archivprüfung nicht geöffnet werden.
        with _guard_opens(forbidden=(sidecar.name, directory.name, marker.name, self.alternate.name)):
            self._rejected('list', self.archive)
            self._rejected('save', self.archive, self.alternate, '--label', 'Keine Revision')
            self._ok('check', self.archive, 1)
            self._ok('restore', self.archive, 1, out)
        self.assertEqual(set(self.archive.iterdir()), {self.first, sidecar, directory})
        self.assertEqual(self.first.read_bytes(), seed)
        self.assertEqual(sidecar.read_bytes(), FOREIGN)
        self.assertEqual(set(directory.iterdir()), {marker})
        self.assertEqual(marker.read_bytes(), FOREIGN)
        self.assertEqual(set(out.iterdir()), {out / 'projekt.json'})
        self.assertEqual((out / 'projekt.json').read_bytes(), SOURCE)

    def _publication_case(self, command, suffix):
        if command == 'save':
            return ('save', self.archive, self.alternate, '--label', 'Neue Version'), self.archive / '0002.sentinel-rev'
        out = self.root / f'rettung-{suffix}'
        return ('restore', self.archive, 1, out), out / 'projekt.json'

    def test_interrupt_at_publish_return_and_broken_stdout_report_kept_result(self):
        seed = self._seed()
        publish = project_versions._publish
        for command in ('save', 'restore'):
            for fault in ('Interrupt', 'Ausgabe'):
                with self.subTest(command=command, fault=fault):
                    args, target = self._publication_case(command, fault)
                    injected = []

                    def interrupt_after_publish(*args, **kwargs):
                        publish(*args, **kwargs)
                        self.assertTrue(target.is_file())
                        injected.append('Interrupt')
                        raise KeyboardInterrupt('Rückkehr aus _publish (Test)')

                    class BrokenOutput(io.StringIO):
                        def write(self, text):
                            if target.is_file():
                                injected.append('Ausgabe')
                                raise BrokenPipeError(errno.EPIPE, 'stdout (Test)')
                            return super().write(text)

                    if fault == 'Interrupt':
                        with patch.object(project_versions, '_publish', interrupt_after_publish):
                            status, message = self._invoke(*args)
                    else:
                        status, message = self._invoke(*args, stdout=BrokenOutput())
                    self.assertIn(status, (1, 130) if fault == 'Interrupt' else (1,), message)
                    self.assertIn(fault, injected)
                    self.assertRegex(message.lower(),
                                     r'erzeugt|angelegt|veröffentlicht|geschrieben|erstellt|gespeichert|wiederhergestellt')
                    self.assertIn('0002' if command == 'save' else target.name, message)
                    expected = {self.first, target} if command == 'save' else {target}
                    self.assertEqual(set(target.parent.iterdir()), expected)
                    if command == 'save':
                        out = self.root / f'gerettet-nach-{fault}'
                        self._ok('restore', self.archive, 2, out)
                        self.assertEqual((out / 'projekt.json').read_bytes(), ALTERNATE)
                        target.unlink()  # Nächster Fehlerfall verwendet dieselbe Revisionsnummer.
                    else:
                        self.assertEqual(target.read_bytes(), SOURCE)
                    self.assertEqual(self.first.read_bytes(), seed)
                    self._assert_neighbors_unchanged()

    def test_file_fsync_and_link_failures_before_publication_leave_no_target_or_temp(self):
        seed = self._seed()
        fsync, link = os.fsync, os.link
        for command in ('save', 'restore'):
            for operation in ('fsync', 'link'):
                with self.subTest(command=command, operation=operation):
                    args, target = self._publication_case(command, operation)
                    events = []

                    def inject_sync(fd):
                        if stat.S_ISREG(os.fstat(fd).st_mode):
                            events.append('fsync')
                            self.assertFalse(target.exists())
                            if operation == 'fsync':
                                raise OSError(errno.EIO, 'Datei-fsync (Test)')
                        return fsync(fd)

                    def inject_link(src, dst, *args, **kwargs):
                        if _basename(dst) == target.name:
                            events.append('link')
                            self.assertFalse(target.exists())
                            if operation == 'link':
                                raise OSError(errno.EIO, 'Hardlink (Test)')
                        return link(src, dst, *args, **kwargs)

                    with patch.object(os, 'fsync', inject_sync), patch.object(os, 'link', inject_link):
                        self._rejected(*args)
                    self.assertEqual(events, ['fsync'] if operation == 'fsync' else ['fsync', 'link'])
                    self.assertFalse(target.exists())
                    self._assert_only_seed(seed)
                    if command == 'restore' and target.parent.exists():
                        self.assertEqual(list(target.parent.iterdir()), [])
                    self._assert_neighbors_unchanged()

    def test_directory_fsync_failure_after_publication_keeps_result_and_reports_uncertainty(self):
        seed = self._seed()
        fsync = os.fsync
        for command in ('save', 'restore'):
            with self.subTest(command=command):
                args, target = self._publication_case(command, 'nach-link')
                injected = False

                def inject_sync(fd):
                    nonlocal injected
                    if target.is_file() and os.path.samestat(os.fstat(fd), target.parent.stat()):
                        injected = True
                        raise OSError(errno.EIO, 'Verzeichnis-fsync (Test)')
                    return fsync(fd)

                with patch.object(os, 'fsync', inject_sync):
                    message = self._rejected(*args).lower()
                self.assertTrue(injected)
                self.assertRegex(message, r'angelegt|veröffentlicht|geschrieben|vorhanden|erstellt')
                self.assertRegex(message, r'dauerhaft|synchronis|fsync')
                self.assertTrue(target.is_file())
                if command == 'save':
                    self.assertEqual(set(self.archive.iterdir()), {self.first, target})
                    self._ok('check', self.archive, 2)
                    out = self.root / 'rettung-nach-save-fehler'
                    self._ok('restore', self.archive, 2, out)
                    self.assertEqual((out / 'projekt.json').read_bytes(), ALTERNATE)
                else:
                    self.assertEqual(set(target.parent.iterdir()), {target})
                    self.assertEqual(target.read_bytes(), SOURCE)
                self.assertEqual(self.first.read_bytes(), seed)
                self._assert_neighbors_unchanged()

    def test_exception_at_hardlink_distinguishes_own_publication_from_foreign_target(self):
        seed = self._seed()
        link = os.link
        for command in ('save', 'restore'):
            for fault in ('OSError', 'KeyboardInterrupt', 'Fremder-Inode'):
                with self.subTest(command=command, fault=fault):
                    args, target = self._publication_case(command, f'link-rueckkehr-{fault}')
                    own = fault != 'Fremder-Inode'
                    injected = []

                    def fail_at_link(src, dst, *args, **kwargs):
                        if _basename(dst) != target.name:
                            return link(src, dst, *args, **kwargs)
                        temp_info = os.stat(src, dir_fd=kwargs.get('src_dir_fd'), follow_symlinks=False)
                        if own:
                            link(src, dst, *args, **kwargs)
                        else:
                            with target.open('xb') as other:
                                other.write(FOREIGN)
                        target_info = target.lstat()
                        self.assertEqual(os.path.samestat(temp_info, target_info), own)
                        injected.append(target_info)
                        if fault == 'KeyboardInterrupt':
                            raise KeyboardInterrupt('Link-Rückkehr (Test)')
                        raise OSError(errno.EIO, 'Link-Rückkehr (Test)')

                    with patch.object(os, 'link', fail_at_link):
                        status, message = self._invoke(*args)
                    self.assertIn(status, (1, 130) if fault == 'KeyboardInterrupt' else (1,), message)
                    self.assertEqual(len(injected), 1)
                    self.assertTrue(os.path.samestat(injected[0], target.lstat()))
                    expected = {self.first, target} if command == 'save' else {target}
                    self.assertEqual(set(target.parent.iterdir()), expected)
                    if own:
                        self.assertRegex(message.lower(), r'erzeugt|angelegt|veröffentlicht|geschrieben|erstellt')
                        self.assertRegex(message.lower(), r'dauerhaft|synchronis|fsync')
                        self.assertRegex(message.lower(), r'ungewiss|unbestätigt|unsicher|unklar|fehlgeschlagen|'
                                         r'nicht (?:gesichert|sicher|bestätigt|garantiert|gewährleistet|nachgewiesen|'
                                         r'synchronisiert)')
                        if command == 'save':
                            restored = self.root / f'gerettet-nach-link-rueckkehr-{fault}'
                            self._ok('restore', self.archive, 2, restored)
                            self.assertEqual((restored / 'projekt.json').read_bytes(), ALTERNATE)
                        else:
                            self.assertEqual(target.read_bytes(), SOURCE)
                    else:
                        self.assertNotRegex(message.lower(), r'dauerhaft|synchronis|fsync')
                        self.assertEqual(target.read_bytes(), FOREIGN)
                    self.assertEqual(self.first.read_bytes(), seed)
                    self._assert_neighbors_unchanged()
                    # Nur die im Test injizierte Ausgabe für den nächsten Durchlauf entfernen.
                    target.unlink()

    def test_cleanup_failure_after_link_never_rolls_back_published_restore(self):
        seed = self._seed()
        args, target = self._publication_case('restore', 'bereinigung')
        link, unlink = os.link, os.unlink
        temp = None
        injected = False

        def record_link(src, dst, *args, **kwargs):
            nonlocal temp
            result = link(src, dst, *args, **kwargs)
            if _basename(dst) == target.name:
                temp = _basename(src)
            return result

        def deny_unlink(path, *args, **kwargs):
            nonlocal injected
            if temp is not None and _basename(path) == temp:
                injected = True
                raise OSError(errno.EACCES, 'Unlink (Test)')
            return unlink(path, *args, **kwargs)

        with (patch.object(os, 'link', record_link), patch.object(os, 'unlink', deny_unlink),
              patch.object(os, 'remove', deny_unlink)):
            message = self._rejected(*args).lower()
        self.assertTrue(injected)
        self.assertRegex(message, r'\bbereinigung\b')
        self.assertEqual(target.read_bytes(), SOURCE)
        self.assertEqual(set(target.parent.iterdir()), {target, target.parent / temp})
        self._assert_only_seed(seed)
        self._assert_neighbors_unchanged()

    def test_extreme_umask_in_real_cli_keeps_files_and_new_directories_accessible(self):
        self._seed()
        self.archive.chmod(0o750)  # Bereits vorhandenen Modus nicht überschreiben.
        cli = [sys.executable, '-B', str(Path(project_versions.__file__).resolve())]

        def invoke(*args):
            return subprocess.run(cli + [str(arg) for arg in args], cwd=self.root, umask=0o777,
                                  capture_output=True, text=True, timeout=15)

        result = invoke('save', self.archive, self.alternate, '--label', 'Bestehendes Archiv')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((self.archive / '0002.sentinel-rev').stat().st_mode), 0o600)
        self._ok('check', self.archive, 2)

        fresh = self.root / 'frisches-archiv'
        out = self.root / 'rettung'
        for args, target in ((('save', fresh, self.source, '--label', 'Neues Archiv'), fresh / self.first.name),
                             (('restore', self.archive, 1, out), out / 'projekt.json')):
            with self.subTest(command=args[0]):
                result = invoke(*args)
                if result.returncode == 0:
                    self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                    self.assertEqual(set(target.parent.iterdir()), {target})
                    if args[0] == 'save':
                        self._ok('check', fresh, 1)
                    else:
                        self.assertEqual(target.read_bytes(), SOURCE)
                else:
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.strip())
                    self.assertFalse(target.parent.exists(), 'Fehlschlag hinterließ das neu angelegte Verzeichnis')
        self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode), 0o750)
        self._assert_neighbors_unchanged()

    def test_fresh_output_directory_and_its_parent_are_synced(self):
        fchmod, fsync, link = os.fchmod, os.fsync, os.link
        out = self.root / 'rettung'
        for args, target in ((('save', self.archive, self.source, '--label', 'Basis'), self.first),
                             (('restore', self.archive, 1, out), out / 'projekt.json')):
            with self.subTest(command=args[0]):
                events = []

                def record_chmod(fd, mode):
                    if stat.S_ISREG(os.fstat(fd).st_mode):
                        self.assertEqual(mode, 0o600)
                        events.append(('chmod', target.exists()))
                    return fchmod(fd, mode)

                def record_sync(fd):
                    info = os.fstat(fd)
                    if stat.S_ISREG(info.st_mode):
                        events.append(('datei', target.exists()))
                    elif target.parent.is_dir():
                        for directory, name in ((target.parent, 'ziel'), (self.root, 'eltern')):
                            if os.path.samestat(info, directory.stat()):
                                events.append((name, target.exists()))
                    return fsync(fd)

                def record_link(src, dst, *args, **kwargs):
                    result = link(src, dst, *args, **kwargs)
                    if _basename(dst) == target.name:
                        events.append(('link', target.exists()))
                    return result

                with (patch.object(os, 'fchmod', record_chmod), patch.object(os, 'fsync', record_sync),
                      patch.object(os, 'link', record_link),
                      patch.object(os, 'umask', side_effect=AssertionError('Globale umask geändert'))):
                    self._ok(*args)
                self.assertIn(('chmod', False), events)
                self.assertIn(('datei', False), events)
                self.assertIn(('link', True), events)
                self.assertIn(('ziel', True), events)
                self.assertTrue(any(name == 'eltern' for name, _ in events), events)
                self.assertLess(events.index(('datei', False)), events.index(('link', True)))
                self.assertLess(events.index(('link', True)), events.index(('ziel', True)))
                self.assertEqual(set(target.parent.iterdir()), {target})
                self._assert_private(target.parent)
                self._assert_private(target)


if __name__ == '__main__':
    unittest.main()
