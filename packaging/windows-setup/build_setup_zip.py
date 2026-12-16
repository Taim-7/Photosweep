"""Build the deterministic source-only PhotoSweep Windows setup ZIP."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

VERSION = '1.18.13'
SOURCE_COMMIT = '85b311a2'
MANIFEST_SHA = '869ba2a61b000464850064d2d6ea8c0cb84a815b9f983fed74778e9643f51d22'
ARCHIVE = f'PhotoSweep_{VERSION}_Windows_Setup_x64.zip'
TOP = f'PhotoSweep-{VERSION}-Windows-Setup'
WRAPPER = Path(__file__).resolve().parent / 'files'
WRAPPERS = {
    'START.cmd', 'SETUP.cmd', 'Troubleshoot.cmd', 'START HERE.txt', 'Optional orientation.txt',
    'requirements-win64.txt', 'setup_environment.py', 'windows_entry.py', 'smoke.py',
}
BLOCKED_SUFFIXES = {'.exe', '.dll', '.pyd', '.pyc', '.whl', '.npz', '.onnx', '.zip', '.sqlite3', '.log'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def allowed(name):
    rel = PurePosixPath(name)
    return (not rel.is_absolute() and rel.suffix.casefold() not in BLOCKED_SUFFIXES
            and rel.parts[:2] not in {('app', 'runtime'), ('app', 'models')}
            and all(part not in {'', '.', '..', '.git'} and ':' not in part and '\\' not in part
                    for part in rel.parts))


def source_reader(directory, ref):
    if not ref:
        def read(name):
            p = (directory / name).resolve()
            if not p.is_relative_to(directory):
                raise ValueError(f'Source file is outside the snapshot: {name}')
            return p.read_bytes()
        return read
    if not re.fullmatch(r'[0-9a-f]{8,40}', ref):
        raise ValueError('Pass a verified hexadecimal commit, not a branch name')
    resolved = subprocess.check_output(['git', '-C', str(directory), 'rev-parse', '--verify',
                                        ref + '^{commit}'], text=True).strip()
    print(f'Frozen app source commit: {resolved}')
    return lambda name: subprocess.check_output(['git', '-C', str(directory), 'show', resolved + ':' + name])


def build(directory, ref, out):
    read = source_reader(directory.resolve(), ref)
    manifest = read('SOURCE_MANIFEST.sha256')
    assert digest(manifest) == MANIFEST_SHA, 'Unexpected frozen source manifest'
    entries = {'source/SOURCE_MANIFEST.sha256': manifest}
    for line in manifest.decode('ascii').splitlines():
        sha, name = line.split('  ', 1)
        assert allowed(name), name
        payload = read(name)
        assert digest(payload) == sha, name
        name = 'source/' + name
        assert name not in entries, name
        entries[name] = payload
    assert len(entries) == 79 and entries['source/app/photosweep/__init__.py'].strip() == b'__version__ = "1.18.13"'
    for name in WRAPPERS:
        payload = (WRAPPER / name).read_bytes().replace(b'\r\n', b'\n')
        if name.endswith('.cmd'):
            payload = payload.replace(b'\n', b'\r\n')
        entries[name] = payload
    out.mkdir(parents=True, exist_ok=True)
    file = out / ARCHIVE
    with zipfile.ZipFile(file, 'x', compression=zipfile.ZIP_STORED) as z:
        for name, payload in sorted(entries.items()):
            info = zipfile.ZipInfo(TOP + '/' + name, (2026, 12, 16, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, payload)
    with zipfile.ZipFile(file) as z:
        assert z.testzip() is None
        assert len(z.namelist()) == len(entries)
        for name, payload in entries.items():
            assert z.read(TOP + '/' + name) == payload
    sha = digest(file.read_bytes())
    (out / (ARCHIVE + '.sha256')).write_bytes(f'{sha}  {ARCHIVE}\n'.encode('ascii'))
    print(f'{file.name} - {file.stat().st_size:,} bytes - SHA256 {sha}')
    return file


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-root', type=Path, required=True)
    p.add_argument('--source-ref', default=None, help='Use Git object bytes instead of the worktree; repo commit 85b311a2')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    build(args.source_root, args.source_ref, args.output)

