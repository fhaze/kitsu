"""Verify the upstream-fixed MSYS2 Python socket and hashlib extensions."""

import hashlib
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('_socket', '_hashlib')
UPSTREAM_FIXES = {
    'CVE-2026-116566': 'Verified upstream CPython 3.14.11 _socket getaddrinfo null-byte rejection in MSYS2 Python >= 3.14.11: https://github.com/python/cpython/commit/71a0b044789efe2583ff9b9e3d28528e9dd20f7f',
}


def require_vendor_runtime() -> None:
    if sys.platform != 'win32' or sysconfig.get_config_var('SOABI') != 'cp314-mingw_x86_64_ucrt_gnu':
        raise ValueError('The Windows runtime requires MSYS2 UCRT64 Python 3.14')
    if sys.version_info[:2] != (3, 14) or sys.version_info[:3] < (3, 14, 11):
        raise ValueError('Upgrade MSYS2 to Python >= 3.14.11 with the upstream socket, hashlib, and stdlib security fixes')


def sha256(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def prepare(stdlib: Path) -> None:
    require_vendor_runtime()
    env = dict(os.environ, KITSU_SECURITY_TEST_MODULE=str(stdlib / 'lib-dynload'))
    subprocess.run([sys.executable, str(ROOT / 'windows/test_python_security.py')], check=True, env=env, timeout=60)


def verify(stdlib: Path, original: Path) -> None:
    require_vendor_runtime()
    ext_suffix = sysconfig.get_config_var('EXT_SUFFIX')
    for module in MODULES:
        extension = module + ext_suffix
        for directory in (stdlib / 'lib-dynload', original / 'lib-dynload'):
            if {p.name for p in directory.glob(module + '*.pyd')} != {extension}:
                raise ValueError(f'Unexpected vendor {module} extension layout')
        if sha256(stdlib / 'lib-dynload' / extension) != sha256(original / 'lib-dynload' / extension):
            raise ValueError(f'The packaged Python runtime differs from the fixed MSYS2 vendor binary: {extension}')
