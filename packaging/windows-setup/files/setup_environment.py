"""Install locked Windows dependencies into this package's own environment."""
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import sysconfig
import venv

HERE = Path(__file__).resolve().parent
RUNTIME = HERE / '.photosweep-venv'
PYTHON = RUNTIME / 'Scripts' / 'python.exe'
OWNER = RUNTIME / '.photosweep-owned'
READY = RUNTIME / '.photosweep-ready'
LOCK = HERE / 'requirements-win64.txt'
LOCK_SHA = hashlib.sha256(LOCK.read_bytes()).hexdigest()
OWNED = b'PhotoSweep Windows Setup 1\n'


def check_python():
    return (sys.platform == 'win32' and sys.version_info[:2] == (3, 12)
            and struct.calcsize('P') == 8
            and sysconfig.get_platform().casefold() == 'win-amd64')


def is_link(path):
    return path.is_symlink() or path.is_junction()


def setup():
    if not check_python():
        print('PhotoSweep needs Python 3.12 for Windows x64.', file=sys.stderr)
        return 2
    try:
        RUNTIME.mkdir(exist_ok=False)
    except FileExistsError:
        if is_link(RUNTIME) or is_link(OWNER) or not OWNER.is_file() or OWNER.read_bytes() != OWNED:
            raise RuntimeError('This folder contains an unrelated .photosweep-venv. Extract into a new folder.')
    else:
        OWNER.write_bytes(OWNED)
    # The folder is local to one extracted copy. A second installer does not
    # touch a working environment while it is being prepared.
    guard = RUNTIME / '.setup-running'
    try:
        guard.mkdir()
    except FileExistsError as exc:
        raise RuntimeError('Setup is already running, or was interrupted. Extract into a new folder and try there.') from exc
    try:
        if (PYTHON.is_file() and (RUNTIME / 'Scripts' / 'pythonw.exe').is_file()
                and READY.is_file() and not is_link(READY) and READY.read_text('ascii').strip() == LOCK_SHA):
            print('PhotoSweep is already set up. Open START.cmd.')
            return 0
        if READY.exists() or READY.is_symlink():
            READY.unlink()
        print('Setting up PhotoSweep. Windows dependencies will come from PyPI.', flush=True)
        venv.EnvBuilder(with_pip=True).create(RUNTIME)
        subprocess.run(
            [str(PYTHON), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check',
             '--no-input', 'install', '--index-url', 'https://pypi.org/simple',
             '--require-hashes', '--only-binary=:all:', '--no-deps', '-r', str(LOCK)],
            check=True, cwd=HERE,
        )
        subprocess.run([str(PYTHON), '-I', '-m', 'pip', '--isolated', 'check'], check=True, cwd=HERE)
        subprocess.run([str(PYTHON), '-I', '-c',
            'from PySide6.QtWidgets import QApplication; import numpy, scipy, PIL, pillow_heif, send2trash, mutagen'],
            check=True, cwd=HERE)
        if not (RUNTIME / 'Scripts' / 'pythonw.exe').is_file():
            raise RuntimeError('The selected Python install did not provide pythonw.exe.')
        with READY.open('x', encoding='ascii') as out:
            out.write(LOCK_SHA + '\n')
        print('PhotoSweep is ready. Open START.cmd.')
        return 0
    finally:
        guard.rmdir()


if __name__ == '__main__':
    if sys.argv[1:] == ['--check-python']:
        example = f'{sys.executable} | Python {sys.version.split()[0]} | {sysconfig.get_platform()}'
        ok = check_python()
        print(f'Python check: {example}' if ok else f'Unsupported Python: {example}', flush=True)
        sys.exit(0 if ok else 2)
    try:
        sys.exit(setup())
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f'PhotoSweep setup did not finish: {exc}', file=sys.stderr)
        sys.exit(1)

