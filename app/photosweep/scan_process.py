"""Run file decoders and photo models outside the desktop process."""
from contextlib import closing, ExitStack
from dataclasses import asdict, replace
import faulthandler
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
import traceback

from . import __version__
from .domain import Cancelled, Control, ScanResult, Settings, Source


LOG_NAME = 'scan-worker.log'
PREVIOUS_LOG = 'scan-worker.previous.log'
STOP_GRACE = 8
HEARTBEAT = 2
HEARTBEAT_NOTICE = 14
STAGE_NOTICE = 30


class ScanProcessError(RuntimeError):
    pass


def child_main(request_path):
    faulthandler.enable(file=sys.stderr)
    from PySide6.QtCore import QLockFile
    from PySide6.QtGui import QGuiApplication, QImageReader, QImageWriter
    from .scanner import Scanner

    send_lock = Lock()
    heartbeat_done = Event()

    def send(**message):
        with send_lock:
            sys.stdout.buffer.write(json.dumps(message).encode('ascii') + b'\n')
            sys.stdout.buffer.flush()

    def pulse():
        while not heartbeat_done.wait(HEARTBEAT):
            try:
                send(heartbeat=True)
            except OSError:
                return

    def write_log(message):
        print(time.strftime('%Y-%m-%d %H:%M:%S'), message, file=sys.stderr, flush=True)

    def progress(phase, current, total, detail):
        nonlocal last_phase, last_log
        now = time.monotonic()
        if phase != last_phase or now-last_log >= 5 or total and current == total:
            write_log(f'{phase} ({current:,}/{total:,}) {detail}')
            last_phase, last_log = phase, now
        send(progress=[phase, current, total, detail])

    def listen():
        # Unbuffered reads leave no Python buffer lock held at process exit.
        while command := commands.read(1):
            if command == b'S':
                break
            if command == b'P':
                control.running.clear()
            elif command == b'R':
                control.running.set()
        control.cancel()

    control = Control()
    last_phase, last_log = '', 0
    commands = open(sys.stdin.fileno(), 'rb', buffering=0, closefd=False)
    try:
        request = json.loads(Path(request_path).read_text(encoding='utf8'))
        settings = Settings.from_saved(request['settings'])
        sources = [Source(**source) for source in request['sources']]
        write_log(f'PhotoSweep {__version__} · {sys.platform} · Python {sys.version.split()[0]} · '
                  f'mode={settings.mode}, models={settings.ai_device}, readers={settings.workers}')
        Thread(target=listen, daemon=True).start()
        heartbeat = Thread(target=pulse, daemon=True)
        heartbeat.start()
        app = QGuiApplication(['PhotoSweep scan', '-platform', 'offscreen'])
        QImageReader.supportedImageFormats()
        QImageWriter.supportedImageFormats()
        directory = Path(request['directory'])
        lock = QLockFile(str(directory/'scan.lock'))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise RuntimeError('A PhotoSweep scan is already using this catalogue')
        try:
            result = Scanner(directory, Path(request['models']), control, progress).run(sources, settings)
        finally:
            lock.unlock()
        send(result={'saved': bool(result.records) or not result.cancelled,
                     'cancelled': result.cancelled})
        return 0
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        send(error=f'{type(exc).__name__}: {exc}')
        return 1
    finally:
        heartbeat_done.set()
        if 'heartbeat' in locals():
            heartbeat.join(.5)


def worker_command():
    interpreter = Path(sys.executable)
    if interpreter.name.casefold() == 'pythonw.exe':
        interpreter = interpreter.with_name('python.exe')
    return [str(interpreter), '-B', '-u', '-X', 'utf8',
            str(Path(__file__).resolve().parents[1]/'run.py'), '--scan-worker']


def run_worker(request, control, report, log):
    messages = Queue()
    command = worker_command()
    creation_flags = 0
    if os.name == 'nt':
        creation_flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS

    def read_messages():
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    message = None
                if isinstance(message, dict):
                    messages.put(message)
                else:
                    log.write(b'Worker output: ' + line)
        except OSError as exc:
            messages.put({'error': f'Scan progress could not be read: {exc}'})
        finally:
            messages.put(None)

    with ExitStack() as resources:
        folder = resources.enter_context(TemporaryDirectory(prefix='scan-request-', dir=request['directory']))
        request_path = Path(folder)/'input.json'
        request_path.write_text(json.dumps(request), encoding='utf8')
        process = resources.enter_context(subprocess.Popen([*command, str(request_path)], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=log, bufsize=0, creationflags=creation_flags))
        log.write(f'Started scan process {process.pid}.\n'.encode('ascii'))
        previous_command = b'R'
        stop_at = None
        ended = False
        result, error = None, ''
        phase, current, total = 'Starting scan process', 0, 0
        last_signal = last_progress = phase_started = time.monotonic()
        costs = {}
        next_notice = last_signal + HEARTBEAT_NOTICE
        try:
            Thread(target=read_messages, daemon=True).start()
            while not ended or process.poll() is None:
                now = time.monotonic()
                if stop_at is not None and now >= stop_at and process.poll() is None:
                    log.write(b'Scan stopped after the current operation did not finish.\n')
                    process.kill()
                    return None
                wanted = b'S' if control.cancelled.is_set() else b'R' if control.running.is_set() else b'P'
                if wanted != previous_command and process.poll() is None:
                    try:
                        process.stdin.write(wanted)
                        process.stdin.flush()
                    except OSError:
                        pass
                    if wanted == b'S':
                        stop_at = now + STOP_GRACE
                    previous_command = wanted
                    if wanted == b'R':
                        last_signal = last_progress = now
                        next_notice = now + HEARTBEAT_NOTICE
                if wanted == b'R' and now >= next_notice:
                    no_heartbeat = now-last_signal >= HEARTBEAT_NOTICE
                    no_progress = now-last_progress >= STAGE_NOTICE
                    if no_heartbeat or no_progress:
                        detail = ('No response from the scan worker. Use Stop if it does not recover.' if no_heartbeat
                                  else 'The worker is responding, but this step is taking longer. You can wait or stop.')
                        report(phase, current, total, detail)
                        log.write(f'{phase}: {detail}\n'.encode('utf8', errors='replace'))
                        next_notice = now + STAGE_NOTICE
                try:
                    message = messages.get(timeout=.1)
                except Empty:
                    continue
                last_signal = time.monotonic()
                if message is None:
                    ended = True
                elif 'progress' in message:
                    next_phase, current, total, detail = message['progress']
                    if next_phase != phase:
                        costs[phase] = costs.get(phase, 0) + last_signal-phase_started
                        phase_started, phase = last_signal, next_phase
                    last_progress = last_signal
                    report(phase, current, total, detail)
                elif 'result' in message:
                    result = message['result']
                elif 'error' in message:
                    error = message['error']
        finally:
            if process.poll() is None:
                process.kill()
            costs[phase] = costs.get(phase, 0) + time.monotonic()-phase_started
            summary = '; '.join(f'{stage}: {elapsed:.3f}s' for stage, elapsed in costs.items())
            log.write(f'Time by scan stage: {summary}\n'.encode('utf8', errors='replace'))
        if control.cancelled.is_set() and result is None:
            return None
        if error:
            raise RuntimeError(error)
        if process.returncode or result is None:
            code = process.returncode
            status = f'0x{code & 0xffffffff:08X}' if os.name == 'nt' else str(code)
            raise ScanProcessError(f'The scan process stopped during “{phase}” (exit {status}).')
        return result


def run_scan(directory, models, sources, settings, control, report):
    from .cache import Cache

    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory/LOG_NAME
    started = time.monotonic()
    request = {'directory': str(directory), 'models': str(models), 'sources': [asdict(s) for s in sources]}
    mode = 'wb'
    if log_path.exists():
        try:
            log_path.replace(directory/PREVIOUS_LOG)
        except OSError:
            mode = 'ab'  # Preserve diagnostics if the old log is open.
    with log_path.open(mode, buffering=0) as log:
        report('Starting scan process', 0, 0, '')
        try:
            try:
                outcome = run_worker({**request, 'settings': asdict(settings)}, control, report, log)
            except ScanProcessError as exc:
                log.write((str(exc)+'\n').encode('utf8'))
                if control.cancelled.is_set() or settings.ai_device == 'cpu' and settings.workers == 1:
                    raise
                settings = replace(settings, ai_device='cpu', workers=1)
                report('Retrying scan on CPU', 0, 0, 'Using saved work and one image reader')
                outcome = run_worker({**request, 'settings': asdict(settings)}, control, report, log)
        except (RuntimeError, OSError) as exc:
            log.write((str(exc)+'\n').encode('utf8'))
            raise RuntimeError(f'{exc} Open {LOG_NAME} from the Activity page’s app data folder.') from exc
    if not outcome or not outcome['saved']:
        return ScanResult([], [], [], time.monotonic()-started, cancelled=True, settings=settings, sources=sources)
    report('Opening scan results', 0, 0, '')
    try:
        with closing(Cache(directory)) as cache:
            # A completed scan can still be stopped while loading its view.
            # A scan that cooperatively stopped already saved partial results.
            result = cache.load_result(None if outcome['cancelled'] else control, report)
    except Cancelled:
        return ScanResult([], [], [], time.monotonic()-started, cancelled=True, settings=settings, sources=sources)
    if result is None:
        raise RuntimeError(f'The saved scan could not be opened. See {LOG_NAME} in the app data folder.')
    result.cancelled = outcome['cancelled'] or control.cancelled.is_set()
    result.elapsed = time.monotonic()-started
    return result
