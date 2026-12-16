"""Build a tidy offline Windows x64 app from official wheels or an existing bundle.

With Python 3.12, download the pins from dependencies.json using pip download
--platform win_amd64 --python-version 3.12 --only-binary=:all:.
Supply the CPython 3.12 embeddable ZIP with --python, the wheel folder with
--wheels and the pinned CPython 3.15.1 x64 archive with --sqlite. Only the
SQLite DLL is used from the latter. Use --existing to repackage the included
runtime.
The destination is always a new folder. Source and destination cannot overlap.
"""
from pathlib import Path, PurePosixPath
import argparse
import base64
import csv
import hashlib
from html import escape
import io
import json
import os
import shutil
import tempfile
import zipfile


JUNK_DIRECTORIES = {'tests', 'test', 'test-examples', 'doc', 'docs', 'examples',
                    'benchmarks', 'include', '__pycache__', '.pytest_cache'}
TEXT_DOCUMENTS = {'.md', '.txt', '.rst'}
DEVELOPER_TOOLS = {'assistant.exe', 'designer.exe', 'linguist.exe', 'lrelease.exe',
                   'lupdate.exe', 'qmlcachegen.exe', 'qmlformat.exe',
                   'qmlimportscanner.exe', 'qmllint.exe', 'qmlls.exe',
                   'qmltyperegistrar.exe', 'rcc.exe', 'svgtoqml.exe', 'uic.exe'}
SQLITE_URL = 'https://www.python.org/ftp/python/3.15.1/python-3.15.1-embed-amd64.zip'
SQLITE_ARCHIVE_HASH = '352e232f25b5120508f11a6dfc1bd9076d3e70c30977d552a63338838c2ae8fb'


def is_notice(path):
    return (path.suffix.lower() in TEXT_DOCUMENTS | {'.notice', ''}
            and any(word in path.name.casefold() for word in
                    ('license', 'licence', 'copying', 'copyright', 'notice',
                     'acknowledgement', 'acknowledgment', 'privacy')))


def check_destination(source, destination):
    source, destination = source.resolve(), destination.resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError('Source and destination folders cannot overlap')
    if destination.exists():
        raise FileExistsError('Choose a new destination folder; existing folders are never removed')


def copy_clean(source, destination):
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.pytest_cache'))


def prune_runtime(runtime, licences):
    """Drop optional material; retain every legal notice with its original bytes."""
    moves = {}
    for path in sorted(runtime.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(runtime)
        discarded = any(part.casefold() in JUNK_DIRECTORIES for part in relative.parts[:-1]) or relative.parts[0] == 'Scripts'
        if is_notice(path):
            if discarded:
                target = licences/'notices'/relative
                if target.suffix.lower() in TEXT_DOCUMENTS:
                    target = target.with_suffix('.notice')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            elif path.suffix.lower() in TEXT_DOCUMENTS:
                target = path.with_suffix('.notice')
                if target.exists():
                    raise FileExistsError(target)
                path.rename(target)
                moves[relative.as_posix()] = target.relative_to(runtime).as_posix()
    for path in sorted(runtime.rglob('*'), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and (path.name.casefold() in JUNK_DIRECTORIES or path == runtime/'Scripts'):
            shutil.rmtree(path)
        elif path.is_file() and (path.suffix.lower() in TEXT_DOCUMENTS | {'.pyi', '.pyc', '.whl'}
                                 or path.name == 'py.typed'
                                 or path.name.startswith('.') and any(marker in path.name.lower() for marker in ('.dll.', '.pyd.', '.exe.'))
                                 or path.parent.name == 'PySide6' and path.name in DEVELOPER_TOOLS):
            path.unlink()
    packages = runtime/'Lib'/'site-packages'
    for metadata in packages.glob('*.dist-info/METADATA'):
        data = metadata.read_bytes()
        for old, new in moves.items():
            prefix = metadata.parent.relative_to(runtime).as_posix()+'/'
            if old.startswith(prefix):
                old_name, new_name = old[len(prefix):], new[len(prefix):]
                for first, second in [(old_name, new_name), (Path(old_name).name, Path(new_name).name)]:
                    data = data.replace(b'License-File: '+first.encode(), b'License-File: '+second.encode())
        metadata.write_bytes(data)
    for record in packages.glob('*.dist-info/RECORD'):
        rows = list(csv.reader(io.StringIO(record.read_text(encoding='utf8'))))
        kept = []
        for row in rows:
            if not row:
                continue
            original = row[0]
            path = packages/original
            parts = PurePosixPath(original).parts
            if len(parts) > 2 and parts[0].endswith('.data'):
                base = {'purelib': packages, 'platlib': packages, 'data': runtime,
                        'scripts': runtime/'Scripts', 'headers': runtime/'Include'}.get(parts[1])
                if base is not None:
                    path = base.joinpath(*parts[2:])
            path = path.resolve()
            if not path.is_relative_to(runtime.resolve()):
                continue
            row[0] = os.path.relpath(path, packages).replace('\\', '/')
            relative = path.relative_to(runtime.resolve()).as_posix()
            if relative in moves:
                path = runtime/moves[relative]
                row[0] = path.relative_to(packages).as_posix()
            if not path.is_file():
                continue
            if original != row[0] or path.name == 'METADATA':
                content = path.read_bytes()
                row[1] = 'sha256='+base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b'=').decode()
                row[2] = str(len(content))
            kept.append(row)
        with record.open('w', newline='', encoding='utf8') as stream:
            csv.writer(stream, lineterminator='\n').writerows(kept)


def write_licence_index(destination):
    files = [p for p in destination.rglob('*') if p.is_file() and is_notice(p)]
    links = '\n'.join('<li><a href="../'+escape(p.relative_to(destination).as_posix(), quote=True)+'">'
                      +escape(p.relative_to(destination).as_posix())+'</a></li>' for p in sorted(files))
    page = '''<!doctype html><html lang="en"><meta charset="utf-8"><title>PhotoSweep licences</title>
<style>body{font:16px/1.7 "Segoe UI",sans-serif;max-width:1000px;margin:45px auto;padding:0 24px;color:#213149}a{color:#147d70}code{background:#eef3f5;padding:2px 5px}li{overflow-wrap:anywhere;margin:6px 0}</style>
<h1>PhotoSweep licences and source</h1>
<p>PhotoSweep's application source uses GNU GPL version 3, reproduced below. The Python source is in <code>app/photosweep</code> and <code>app/vendor</code>. The portable build script and pinned dependency details are in <code>app/source</code>.</p>
<p>The filename comparisons, grouping and copy-name tie breaker come from <a href="https://github.com/arsenetar/dupeguru">dupeGuru 4.3.1</a>, copyright Hardcoded Software and contributors, commit <code>db097a030150b3d4ea9f492b85e7e4e4bcb3f789</code>. PhotoSweep's colour-grid and early-exit score implementations were checked against its unmodified C modules. The redesigned app is not an official dupeGuru release.</p>
<p>PhotoSweep supplies its own interface, cache, SHA-256 verification and file actions. It does not import dupeGuru's old results XML, replace files with links, invoke custom shell commands or reproduce every old menu action. Picture decoding can differ between Qt versions and optional codecs.</p>
<p>The offline classifier uses Apple's <a href="https://github.com/apple-aiml-research/ml-mobileclip">MobileCLIP-S0</a> with the <a href="https://huggingface.co/Xenova/mobileclip_s0">Xenova ONNX conversion</a>. The vision model and category embeddings are included, with provenance in <code>app/models/provenance.json</code>. The text encoder is only used to rebuild embeddings. Apple, Xenova and dupeGuru do not endorse PhotoSweep.</p>
<p>Photo orientation uses the MIT-licensed <a href="https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection">DuarteBarbosa photo orientation model</a>. Local text detection and Arabic and English recognition use Apache-2.0-licensed <a href="https://github.com/PaddlePaddle/PaddleOCR">PaddleOCR v5</a> models. Pinned model revisions, download sources and hashes are in <code>app/models/orientation-provenance.json</code> and <code>app/models/text-provenance.json</code>. The licence texts are included below.</p>
<p>The bundled Windows runtime contains official CPython, PySide6 Essentials and Shiboken6, NumPy, SciPy, Pillow, pillow-heif, ONNX Runtime with DirectML, Send2Trash, Mutagen and their dependencies. The SQLite 3.53.4 DLL comes from the <a href="https://www.python.org/downloads/release/python-3151/">CPython 3.15.1 x64 archive</a> and uses SQLite’s public-domain terms. Archive names and checksums are in <code>app/source/dependency-lock.json</code>. The optional tests, documentation, type stubs and Qt developer executables were removed. Package metadata records the upstream project URLs. Licence texts retain their original bytes.</p>
<p>The bundled DirectML 1.15.4 redistributable comes from the ONNX Runtime Windows wheel. Its licence and third-party notices are included below. See <a href="https://www.nuget.org/packages/Microsoft.AI.DirectML/1.15.4">Microsoft DirectML 1.15.4</a>.</p>
<p>Qt and PySide use dynamic shared libraries, with the GNU LGPL texts included below. Compatible libraries in <code>app/runtime/Lib/site-packages/PySide6</code> and <code>shiboken6</code> can be replaced. Corresponding source is available from the <a href="https://code.qt.io/cgit/qt/qtbase.git/?h=v6.10.0">Qt 6.10.0</a> and <a href="https://code.qt.io/cgit/pyside/pyside-setup.git/?h=6.10.0">PySide 6.10.0</a> repositories. CPython source is available from <a href="https://www.python.org/downloads/release/python-31210/">Python 3.12.10</a>.</p>
<h2>Included notices</h2><ul>'''+links+'</ul><p><a href="../Help.html">PhotoSweep help</a></p></html>'
    (destination/'Licences'/'index.html').write_text(page, encoding='utf8')


def stage_existing(source: Path, destination: Path):
    source, destination = Path(source), Path(destination)
    check_destination(source, destination)
    code = source/'app' if (source/'app'/'photosweep').is_dir() else source
    presentation = source if code != source or (source/'Read_me.html').is_file() else source.parent
    for name in ['photosweep', 'vendor', 'models', 'runtime']:
        if not (code/name).is_dir():
            raise FileNotFoundError(code/name)
    if not (code/'run.py').is_file():
        raise FileNotFoundError(code/'run.py')
    app = destination/'app'
    app.mkdir(parents=True)
    for name in ['photosweep', 'vendor', 'models', 'runtime']:
        copy_clean(code/name, app/name)
    for name in ['run.py', 'app.ico']:
        if (code/name).is_file():
            shutil.copy2(code/name, app/name)
    licences = destination/'Licences'
    if (presentation/'Licences').is_dir():
        copy_clean(presentation/'Licences', licences)
    else:
        licences.mkdir()
        shutil.copy2(code/'LICENSE', licences/'PhotoSweep-LICENCE')
    if (code/'notices').is_dir():
        copy_clean(code/'notices', licences/'GNU')
    for name in ['START.cmd', 'Troubleshoot.cmd']:
        shutil.copy2(presentation/name, destination/name)
    help_file = presentation/'Help.html' if (presentation/'Help.html').is_file() else presentation/'Read_me.html'
    shutil.copy2(help_file, destination/'Help.html')
    build_source = app/'source'
    build_source.mkdir()
    shutil.copy2(Path(__file__), build_source/'build_portable.py')
    dependency_file = code/'dependency-lock.json' if (code/'dependency-lock.json').exists() else code/'source'/'dependency-lock.json'
    shutil.copy2(dependency_file, build_source/'dependency-lock.json')
    pins = code/'source'/'dependencies.json'
    if pins.exists():
        shutil.copy2(pins, build_source/'dependencies.json')
    elif (code/'requirements.txt').exists():
        values = [line.strip() for line in (code/'requirements.txt').read_text().splitlines() if line.strip() and not line.startswith('#')]
        (build_source/'dependencies.json').write_text(json.dumps(values, indent=2)+'\n', encoding='utf8')
    prune_runtime(app/'runtime', licences)
    for path in app.rglob('*'):
        if path.is_file() and path.suffix.lower() in TEXT_DOCUMENTS:
            if is_notice(path):
                path.rename(path.with_suffix('.notice'))
            else:
                path.unlink()
    (app/'vendor'/'dupeguru'/'hscommon'/'README').unlink(missing_ok=True)
    write_licence_index(destination)
    return destination


def archive_target(name, base):
    path = PurePosixPath(name.replace('\\', '/'))
    if path.is_absolute() or any(part in {'..', ''} or ':' in part for part in path.parts):
        raise ValueError('Unexpected path in archive: '+name)
    return base.joinpath(*path.parts)


def install_sqlite(runtime: Path, archive_path: Path):
    with archive_path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != SQLITE_ARCHIVE_HASH:
            raise ValueError('The archive with the SQLite x64 DLL does not match the published SHA-256')
    with zipfile.ZipFile(archive_path) as archive:
        dll = archive.read('sqlite3.dll')
    (runtime/'sqlite3.dll').write_bytes(dll)
    return {'archive': SQLITE_URL.rsplit('/', 1)[-1], 'url': SQLITE_URL,
            'sha256': SQLITE_ARCHIVE_HASH, 'dll_sha256': hashlib.sha256(dll).hexdigest(),
            'installed_path': 'app/runtime/sqlite3.dll'}


def build(source: Path, embedded: Path, wheels: Path, sqlite: Path, destination: Path):
    check_destination(source, destination)
    code = source/'app' if (source/'app'/'photosweep').is_dir() else source
    presentation = source if code != source or (source/'Read_me.html').is_file() else source.parent
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='photosweep-build-', dir=destination.parent) as temporary:
        staging = Path(temporary)/'source'
        staging.mkdir()
        for name in ['photosweep', 'vendor', 'models']:
            copy_clean(code/name, staging/name)
        for name in ['run.py', 'app.ico', 'requirements.txt']:
            if (code/name).is_file():
                shutil.copy2(code/name, staging/name)
        for old, new in [('START.cmd', 'START.cmd'), ('Troubleshoot.cmd', 'Troubleshoot.cmd'),
                         ('Help.html' if (presentation/'Help.html').is_file() else 'Read_me.html', 'Read_me.html')]:
            shutil.copy2(presentation/old, staging/new)
        if (presentation/'Licences').is_dir():
            copy_clean(presentation/'Licences', staging/'Licences')
        else:
            shutil.copy2(code/'LICENSE', staging/'LICENSE')
        if (code/'notices').is_dir():
            copy_clean(code/'notices', staging/'notices')
        if (code/'source'/'dependencies.json').is_file():
            (staging/'source').mkdir()
            shutil.copy2(code/'source'/'dependencies.json', staging/'source'/'dependencies.json')
        runtime = staging/'runtime'
        runtime.mkdir()
        with zipfile.ZipFile(embedded) as archive:
            for info in archive.infolist():
                target = archive_target(info.filename, runtime)
                if not info.is_dir():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(info))
        packages = runtime/'Lib'/'site-packages'
        packages.mkdir(parents=True, exist_ok=True)
        dependencies = [install_sqlite(runtime, sqlite)]
        wheel_files = sorted(wheels.glob('*.whl'))
        if not wheel_files:
            raise ValueError('No binary wheels found')
        for wheel in wheel_files:
            with zipfile.ZipFile(wheel) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    parts = PurePosixPath(info.filename.replace('\\', '/')).parts
                    target = archive_target(info.filename, packages)
                    if len(parts) > 2 and parts[0].endswith('.data'):
                        base = {'purelib': packages, 'platlib': packages, 'scripts': runtime/'Scripts',
                                'data': runtime, 'headers': runtime/'Include'}[parts[1]]
                        target = archive_target('/'.join(parts[2:]), base)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(info))
            dependencies.append({'wheel': wheel.name, 'sha256': hashlib.sha256(wheel.read_bytes()).hexdigest()})
        (runtime/'python312._pth').write_text('python312.zip\n.\nLib\nLib/site-packages\n..\nimport site\n', encoding='ascii')
        for dll in (packages/'PySide6').glob('*.dll'):
            if dll.name.lower().startswith(('msvcp', 'concrt')):
                shutil.copy2(dll, runtime/dll.name)
        (staging/'dependency-lock.json').write_text(json.dumps(dependencies, indent=2)+'\n', encoding='utf8')
        return stage_existing(staging, destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--existing', action='store_true')
    parser.add_argument('--python', type=Path)
    parser.add_argument('--wheels', type=Path)
    parser.add_argument('--sqlite', type=Path)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    if args.existing:
        result = stage_existing(args.source, args.destination)
    elif args.python and args.wheels and args.sqlite:
        result = build(args.source, args.python, args.wheels, args.sqlite, args.destination)
    else:
        parser.error('Supply --existing or provide --python, --wheels and --sqlite')
    print(result)
