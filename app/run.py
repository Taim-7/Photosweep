from pathlib import Path
import faulthandler
import os
import sys
import traceback

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--scan-worker':
        from photosweep.scan_process import child_main
        sys.exit(child_main(sys.argv[2]))

    try:
        from photosweep.ui import main
        from photosweep.domain import data_dir
        with (data_dir()/'app-error.log').open('a', buffering=1, encoding='utf8', errors='backslashreplace') as log:
            previous_stderr = sys.stderr
            if sys.stderr is None:
                sys.stderr = log
            faulthandler.enable(file=log)
            try:
                sys.exit(main())
            finally:
                faulthandler.disable()
                sys.stderr = previous_stderr
    except Exception:
        message = traceback.format_exc()
        base = Path(os.environ.get('LOCALAPPDATA') or (Path.home()/'.local'/'share'))
        destination = Path(os.environ.get('PHOTOSWEEP_DATA', str(base/'PhotoSweep')))
        try:
            destination.mkdir(parents=True, exist_ok=True)
            (destination/'startup-error.log').write_text(message, encoding='utf8')
        except OSError:
            pass
        if os.name == 'nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message+'\n\nPhotoSweep data: '+str(destination), 'PhotoSweep stopped', 0x10)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        sys.exit(1)
