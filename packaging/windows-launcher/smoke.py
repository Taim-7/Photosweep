"""Exercise the real setup GUI and scan worker with disposable pictures."""
import os
from pathlib import Path
import shutil
import tempfile
import time

from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication

from windows_entry import register_window


def main():
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    with tempfile.TemporaryDirectory(prefix='PhotoSweep test ') as directory:
        room = Path(directory)
        photos = room / 'test images'
        photos.mkdir()
        profile = room / 'separate test catalogue'
        profile.mkdir()
        os.environ['PHOTOSWEEP_DATA'] = str(profile)
        models = room / 'models intentionally absent'

        im = Image.new('RGB', (420, 306), '#8d9fb0')
        draw = ImageDraw.Draw(im)
        draw.rectangle((27, 14, 323, 115), fill='#4d718b')
        draw.ellipse((60, 143, 190, 264), fill='#b45822')
        draw.polygon(((228, 96), (392, 211), (325, 259)), fill='#e6d180')
        im.save(photos / 'reference.png')
        shutil.copyfile(photos / 'reference.png', photos / 'reference copy.png')
        im.transpose(Image.Transpose.ROTATE_90).save(photos / 'sideways.png')

        application = QApplication(['PhotoSweep setup check', '-platform', 'offscreen'])
        ScanWindow = register_window()
        from photosweep import operations
        from photosweep.domain import Control

        window = ScanWindow(directory=profile, models=models, restore_async=False)
        assert window.mode.findData('organise') >= 0
        window.mode.setCurrentIndex(window.mode.findData('organise'))
        assert window.settings().basic_types and not window.settings().classify
        window.mode.setCurrentIndex(window.mode.findData('picture'))
        assert not window.classify.isEnabled() and not window.settings().classify
        assert not window.orientation_button.isEnabled()
        window.add_folder(path=str(photos))
        window.show()
        application.processEvents()
        window.start_button.click()
        deadline = time.monotonic() + 40
        while window.busy() and time.monotonic() < deadline:
            application.processEvents()
            time.sleep(.015)
        window.hide()
        assert not window.busy(), window.progress_title.text()
        result = window.result
        assert result is not None and not result.cancelled and not result.warnings, result
        assert len(result.records) == 3 and len(result.groups) == 1, len(result.groups)
        group = result.groups[0]
        assert len(group.members) == 3 and group.scores.get(next(
            r.id for r in result.records if r.name == 'sideways.png'), 0) >= 95
        copy = next(r for r in group.members if r.name == 'reference copy.png')
        if copy is group.keeper:
            copy = next(r for r in group.members if r.name == 'reference.png')
        q = room / 'quarantine'
        q.mkdir()
        contents = Path(copy.path).read_bytes()
        moved = operations.apply([copy], result.sources, profile, 'quarantine', q, result.groups, Control(), exact_only=True)
        assert moved['successes'] == [copy.path] and not Path(copy.path).exists(), moved
        restored = operations.restore_last(profile, Control())
        assert restored['successes'] == [copy.path] and Path(copy.path).read_bytes() == contents, restored
        window.close()
        application.processEvents()
    print('PhotoSweep setup smoke passed: real Qt startup, pinned CPU matcher, exact copy and rotated match, quarantine round trip.')


if __name__ == '__main__':
    main()

