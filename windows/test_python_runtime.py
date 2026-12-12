import io
import ntpath
import os
import shutil
import sysconfig
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from textwrap import dedent
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from python_runtime import (
    ARCHIVE_CLI_SAFE_PATH,
    PATCHED_STDLIB_FILES,
    POP_COMMAND,
    TAR_DATA_DESTINATION,
    TAR_DESTINATION,
    TAR_DESTINATION_FIXED,
    TEMP_CLEANUP,
    TEMP_CLEANUP_SIGNATURES,
    UPSTREAM_STDLIB_FILES,
    checked_tarfile,
    harden_python,
    patched_sources,
    verify_archive,
    verify_python,
)


class PythonRuntimePatchTest(unittest.TestCase):
    def setUp(self) -> None:
        # Native extension integrity has its own tests; these cover stdlib patches.
        verifier = patch('windows.python_ssl.verify')
        verifier.start()
        self.addCleanup(verifier.stop)
        native_verifier = patch('windows.python_security.verify')
        native_verifier.start()
        self.addCleanup(native_verifier.stop)

    def copy_runtime_sources(self, directory: Path) -> None:
        original = Path(sysconfig.get_path('stdlib'))
        for name in (*PATCHED_STDLIB_FILES, *UPSTREAM_STDLIB_FILES):
            destination = directory / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original / name, destination)

    def test_supported_cleanup_signatures(self) -> None:
        for signature in TEMP_CLEANUP_SIGNATURES:
            with self.subTest(signature=signature), tempfile.TemporaryDirectory() as tmp:
                package = Path(tmp) / 'kitty'
                original = Path(tmp) / 'python3.14'
                original.mkdir()
                self.copy_runtime_sources(original)
                (original / 'poplib.py').write_text(POP_COMMAND, encoding='utf-8')
                cleanup = '    @classmethod\n    def _cleanup(cls, name):\n        cls._rmtree(name)\n'
                source = 'import shutil as _shutil\n\nclass TemporaryDirectory:\n' + signature + '        pass\n\n' + cleanup
                (original / 'tempfile.py').write_text(source, encoding='utf-8')
                stdlib = package / 'lib' / original.name
                shutil.copytree(original, stdlib)
                (package / 'bin').mkdir()
                (package / 'bin/kitten.exe').write_bytes(b'helper')
                with self.assertRaisesRegex(ValueError, 'backport was not verified'):
                    verify_python(package, original)
                harden_python(stdlib)
                verify_python(package, original)
                patched = (stdlib / 'tempfile.py').read_text(encoding='utf-8')
                self.assertIn(TEMP_CLEANUP, patched)
                self.assertIn(cleanup, patched)
                self.assertEqual(patched.count('import subprocess as _subprocess\n'), 1)
                compile(patched, str(stdlib / 'tempfile.py'), 'exec')

    def test_changed_cleanup_source_fails_closed(self) -> None:
        signature = TEMP_CLEANUP_SIGNATURES[0]
        cleanup = '    @classmethod\n    def _cleanup(cls, name):\n        pass\n'
        source = 'import shutil as _shutil\n\nclass TemporaryDirectory:\n' + signature + '        pass\n\n' + cleanup
        for changed in (
            source.replace('repeated=False', 'changed=False'),
            source.replace(cleanup, ''),
            source.replace('import shutil as _shutil\n', ''),
            source + signature,
            source + cleanup,
            cleanup + source.replace(cleanup, ''),
        ):
            with self.subTest(source=changed), tempfile.TemporaryDirectory() as tmp:
                stdlib = Path(tmp)
                (stdlib / 'poplib.py').write_text(POP_COMMAND, encoding='utf-8')
                (stdlib / 'tempfile.py').write_text(changed, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'tempfile source changed'):
                    harden_python(stdlib)
                self.assertEqual((stdlib / 'poplib.py').read_text(encoding='utf-8'), POP_COMMAND)

    def test_patches_and_rejects_unpatched_or_modified_sources(self) -> None:
        original = Path(sysconfig.get_path('stdlib'))
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / 'kitty'
            stdlib = package / 'lib' / original.name
            stdlib.mkdir(parents=True)
            (package / 'bin').mkdir()
            (package / 'bin/kitten.exe').write_bytes(b'helper')
            self.copy_runtime_sources(stdlib)
            with self.assertRaisesRegex(ValueError, 'backport was not verified'):
                verify_python(package, original)
            harden_python(stdlib)
            verify_python(package, original)
            for name in PATCHED_STDLIB_FILES:
                with self.subTest(name=name):
                    patched = (stdlib / name).read_bytes()
                    (stdlib / name).write_bytes(patched + b'\n')
                    with self.assertRaisesRegex(ValueError, 'backport was not verified'):
                        verify_python(package, original)
                    (stdlib / name).write_bytes(patched)
            (package / 'bin/kitten.exe').unlink()
            with self.assertRaisesRegex(ValueError, 'helper is missing'):
                verify_python(package, original)

    def test_changed_upstream_source_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdlib = Path(tmp)
            (stdlib / 'poplib.py').write_text('changed upstream source', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'source changed'):
                harden_python(stdlib)

    def test_archive_cli_safe_path(self) -> None:
        cwd, stdlib = 'C:/work', 'C:/kitsu/lib/python3.14'
        initial_path = [cwd, '', stdlib, cwd]
        for safe_path in (False, True):
            with self.subTest(safe_path=safe_path):
                # MSYS2 Python omits sys._path0 even when -m adds the cwd.
                sys = SimpleNamespace(
                    flags=SimpleNamespace(safe_path=safe_path),
                    _stdlib_dir=stdlib,
                    path=initial_path.copy(),
                )
                os = SimpleNamespace(getcwd=lambda: cwd)
                exec(dedent(ARCHIVE_CLI_SAFE_PATH), {'sys': sys, 'os': os})
                self.assertEqual(sys.path, initial_path if safe_path else [stdlib])

    def test_zip_must_match_the_tested_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / 'kitty'
            (package / 'bin').mkdir(parents=True)
            stdlib = package / 'lib/python3.14'
            stdlib.mkdir(parents=True)
            extensions = stdlib / 'lib-dynload'
            extensions.mkdir()
            for path in (
                package / 'bin/kitten.exe',
                *(stdlib / name for name in (*PATCHED_STDLIB_FILES, *UPSTREAM_STDLIB_FILES)),
                package / 'bin/libpython3.14.dll',
                extensions / '_ssl.test.pyd',
                extensions / '_socket.test.pyd',
                extensions / '_hashlib.test.pyd',
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'tested')
            archive = Path(tmp) / 'kitty.zip'
            with ZipFile(archive, 'w') as z:
                for path in package.rglob('*'):
                    if path.is_file():
                        z.write(path, path.relative_to(package.parent))
            verify_archive(package, archive)
            (stdlib / 'tempfile.py').write_bytes(b'not the tested runtime')
            with self.assertRaisesRegex(ValueError, 'differs from the ZIP'):
                verify_archive(package, archive)

    def test_tar_drive_relative_paths(self) -> None:
        source = patched_sources(Path(sysconfig.get_path('stdlib')))['tarfile.py']
        tarfile = ModuleType('hardened_tarfile')
        exec(compile(source, 'hardened_tarfile.py', 'exec'), tarfile.__dict__)
        destination = r'C:\outerdir\dest'
        with patch.object(os, 'path', ntpath):
            for name in ('C:escaped.txt', 'x/../C:escaped.txt'):
                for extraction_filter in (tarfile.tar_filter, tarfile.data_filter):
                    with self.subTest(name=name, filter=extraction_filter.__name__):
                        with self.assertRaises(tarfile.AbsolutePathError):
                            extraction_filter(tarfile.TarInfo(name), destination)
            for target in ('C:escaped.txt', 'x/../C:escaped.txt', './C:escaped.txt'):
                for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    member = tarfile.TarInfo('link')
                    member.type, member.linkname = kind, target
                    with self.subTest(target=target, kind=kind), self.assertRaises(tarfile.AbsoluteLinkError):
                        tarfile.data_filter(member, destination)
            member = tarfile.data_filter(tarfile.TarInfo('x/../C/benign.txt'), destination)
            self.assertEqual(member.name.replace('\\', '/'), 'C/benign.txt')

        if os.name == 'nt':
            with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                drive = os.path.splitdrive(os.getcwd())[0]
                contents = io.BytesIO()
                with tarfile.open(fileobj=contents, mode='w') as archive:
                    archive.addfile(tarfile.TarInfo(f'{drive}escaped.txt'))
                for extraction_filter in ('tar', 'data'):
                    contents.seek(0)
                    with self.subTest(filter=extraction_filter), tarfile.open(fileobj=contents) as archive:
                        with self.assertRaises(tarfile.AbsolutePathError):
                            archive.extractall('dest', filter=extraction_filter)
                        self.assertFalse(os.path.lexists('escaped.txt'))

    def test_changed_tar_source_fails_before_writing_patches(self) -> None:
        original = Path(sysconfig.get_path('stdlib'))
        with tempfile.TemporaryDirectory() as tmp:
            stdlib = Path(tmp)
            for name in ('poplib.py', 'tempfile.py'):
                shutil.copy2(original / name, stdlib / name)
            (stdlib / 'tarfile.py').write_text('changed upstream source', encoding='utf-8')
            before = (stdlib / 'poplib.py').read_bytes()
            with self.assertRaisesRegex(ValueError, 'tarfile source changed'):
                harden_python(stdlib)
            self.assertEqual((stdlib / 'poplib.py').read_bytes(), before)

    def test_reviewed_tar_sources_and_unknown_changes(self) -> None:
        source = (Path(sysconfig.get_path('stdlib')) / 'tarfile.py').read_text(encoding='utf-8')
        # The upstream-fixed source is already correct and must stay unchanged.
        self.assertEqual(source.count(TAR_DESTINATION_FIXED), 1)
        self.assertEqual(checked_tarfile(source), source)
        anchor = '            normalized = os.path.normpath(member.linkname)\n'
        self.assertEqual(source.count(anchor), 1)
        legacy = source.replace(TAR_DESTINATION_FIXED, TAR_DESTINATION).replace(anchor, TAR_DATA_DESTINATION + anchor)
        self.assertEqual(checked_tarfile(legacy), source)
        for changed in (
            source.replace('os.path.normpath(name) == os.curdir', 'False'),
            source.replace('os.path.splitdrive(name)[0]', 'False'),
            source.replace('os.path.splitdrive(normalized)[0]', 'False'),
            source + TAR_DESTINATION_FIXED,
            source + TAR_DATA_DESTINATION,
            legacy + TAR_DESTINATION_FIXED,
        ):
            with self.subTest(source=changed), self.assertRaisesRegex(ValueError, 'tarfile source changed'):
                checked_tarfile(changed)


if __name__ == '__main__':
    unittest.main()
