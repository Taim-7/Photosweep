"""Launcher for the GitHub source setup. The frozen app under source/ is unchanged."""
import ctypes
import importlib.util
import os
from pathlib import Path
import runpy
import sys
import traceback

HOME = Path(__file__).resolve().parent
APP = HOME / 'source' / 'app'
MODELS = APP / 'models'
ORIENTATION_FILES = ('photo_orientation.onnx', 'text_detector.onnx', 'text_english.onnx',
                     'text_arabic.onnx', 'text_characters.json')


def profile():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
    return base / 'PhotoSweep-GitHub'


def auto_orientation_available():
    if not all((MODELS / name).is_file() for name in ORIENTATION_FILES):
        return False
    if importlib.util.find_spec('onnxruntime') is None:
        return False
    try:
        import onnxruntime
        return 'CPUExecutionProvider' in onnxruntime.get_available_providers()
    except (ImportError, OSError, RuntimeError, AttributeError):
        return False


def register_window():
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    from photosweep import ui

    class SetupWindow(ui.MainWindow):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            sort_mode = self.mode.findData('organise')
            if sort_mode >= 0:
                self.mode.setItemText(sort_mode, 'Sort by photo type')
            self.mode_changed()
            self.orientation_button.setEnabled(auto_orientation_available())
            if not self.orientation_button.isEnabled():
                self.orientation_button.setToolTip(
                    'Automatic orientation requires optional models. You can still rotate and mirror manually.')
            self.setWindowTitle('PhotoSweep')

        def mode_changed(self):
            super().mode_changed()
            self.classify.setChecked(False)
            self.classify.setEnabled(False)
            self.classify.hide()
            self.basic_types.setEnabled(self.mode.currentData() != 'organise')
            self.basic_types.setVisible(self.mode.currentData() != 'organise')
            self.classify.setToolTip('This package does not include the AI photo-classification model.')

        def settings(self):
            settings = super().settings()
            if settings.mode == 'organise':
                settings.basic_types = True
            settings.classify = False
            settings.ai_device = 'cpu'
            return settings

    ui.MainWindow = SetupWindow
    return SetupWindow


def main():
    os.environ.setdefault('PHOTOSWEEP_DATA', str(profile()))
    try:
        register_window()
        runpy.run_path(str(APP / 'run.py'), run_name='__main__')
    except Exception:
        message = traceback.format_exc()
        try:
            directory = Path(os.environ['PHOTOSWEEP_DATA'])
            directory.mkdir(parents=True, exist_ok=True)
            (directory / 'startup-error.log').write_text(message, encoding='utf-8')
        except OSError:
            pass
        if os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None, 'PhotoSweep could not open. See startup-error.log in your PhotoSweep-GitHub profile.',
                                             'PhotoSweep', 0x10)
        if sys.stderr is not None:
            sys.stderr.write(message)
        sys.exit(1)


if __name__ == '__main__':
    if sys.argv[1:] == ['--smoke-test']:
        sys.path.insert(0, str(HOME))
        from smoke import main as smoke
        smoke()
    else:
        main()

