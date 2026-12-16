from __future__ import annotations

import hashlib
from pathlib import Path
import warnings
import numpy as np
from PIL import Image, ImageOps
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QImage, QImageReader, QTransform

from .domain import Record, Control, Cancelled, image_version
from .metadata import EDIT_METADATA_VERSION, NO_EDIT_METADATA, camera_ifd, capture_time, editing_metadata
from .similarity import analyse_pixels, display_rgb, HEADER

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass


def grid(image: QImage, count: int = 15) -> np.ndarray:
    """Full-resolution colour averages used by the fast candidate search.

    Summation uses 64-bit integers so large panoramas cannot overflow a colour
    total. The separate structural check supplies the displayed similarity.
    """
    image = display_rgb(image).convertToFormat(QImage.Format.Format_RGB888)
    w, h = image.width(), image.height()
    if not w or not h:
        raise ValueError('Image decoder returned no pixels')
    pixels = np.frombuffer(image.constBits(), dtype=np.uint8, count=image.sizeInBytes()).reshape(h, image.bytesPerLine())[:, :w * 3].reshape(h, w, 3)
    bw, bh = max(w // count, 1), max(h // count, 1)
    out = np.empty((count, count, 3), dtype=np.uint8)
    if count == 15 and w >= 15 and h >= 15:
        # Reduce one colour channel at a time. This avoids hundreds of small
        # three-channel reductions and keeps NumPy's reduction loops efficient.
        # The last row/column still use dupeGuru's one-pixel offset when a
        # dimension divides exactly by 15. No resampling or proxy is involved.
        x, y = 14*bw, 14*bh
        left, top = min(x, w-bw-1), min(y, h-bh-1)
        area = bw*bh
        for channel in range(3):
            p = pixels[:, :, channel]
            out[:14, :14, channel] = p[:y, :x].reshape(14, bh, 14, bw).sum(axis=(1, 3), dtype=np.uint64)//area
            out[:14, 14, channel] = p[:y, left:left+bw].reshape(14, bh, bw).sum(axis=(1, 2), dtype=np.uint64)//area
            out[14, :14, channel] = p[top:top+bh, :x].reshape(bh, 14, bw).sum(axis=(0, 2), dtype=np.uint64)//area
            out[14, 14, channel] = p[top:top+bh, left:left+bw].sum(dtype=np.uint64)//area
        return out
    for y in range(count):
        top = min(y * bh, h - bh - 1)
        for x in range(count):
            left = min(x * bw, w - bw - 1)
            if top < 0 or left < 0:
                tile = image.copy(left, top, bw, bh)
                p = np.frombuffer(tile.constBits(), dtype=np.uint8, count=tile.sizeInBytes()).reshape(bh, tile.bytesPerLine())[:, :bw*3].reshape(bh, bw, 3)
            else:
                p = pixels[top:top + bh, left:left + bw]
            out[y, x] = p.sum(axis=(0, 1), dtype=np.uint64) // (bw * bh)
    return out


def _from_pillow(source) -> QImage:
    upright = ImageOps.exif_transpose(source)
    if upright.mode.startswith('I;16'):
        grey = np.ascontiguousarray(np.asarray(upright), dtype=np.uint16)
        return QImage(grey.tobytes(), upright.width, upright.height,
                      upright.width*2, QImage.Format.Format_Grayscale16).copy()
    alpha = upright.mode in {'RGBA', 'LA'} or 'transparency' in upright.info
    pixels = upright.convert('RGBA' if alpha else 'RGB')
    channels = 4 if alpha else 3
    format_ = QImage.Format.Format_RGBA8888 if alpha else QImage.Format.Format_RGB888
    return QImage(pixels.tobytes(), pixels.width, pixels.height,
                  pixels.width*channels, format_).copy()


def load_qimage(path: str) -> QImage:
    # These formats need Pillow's EXIF handling. Opening them in Qt first
    # would decode the pixels again just to recover an orientation tag.
    if Path(path).suffix.casefold() in {'.png','.apng','.webp','.tif','.tiff','.heic','.heif','.avif'}:
        with Image.open(path) as source:
            if source.mode not in {'I', 'I;16', 'I;16B', 'I;16L', 'F'}:
                return _from_pillow(source)
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    image = reader.read()
    if not image.isNull():
        return image
    with Image.open(path) as source:
        return _from_pillow(source)


def variations(image: QImage):
    # Identity, mirror, 180 degrees, vertical mirror, transpose, 90 degrees,
    # transverse and 270 degrees. These cover the eight EXIF transforms.
    yield image
    yield image.transformed(QTransform().scale(-1, 1))
    yield image.transformed(QTransform().rotate(180))
    yield image.transformed(QTransform().scale(1, -1))
    yield image.transformed(QTransform(0, 1, 1, 0, 0, 0))
    yield image.transformed(QTransform().rotate(90))
    yield image.transformed(QTransform(0, -1, -1, 0, 0, 0))
    yield image.transformed(QTransform().rotate(270))


def make_thumbnail(record: Record, thumbs: Path, full_analysis=False):
    image = None
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(record.path) as original:
            stored_dimensions = original.size
            if original.format == 'TIFF':
                # Pillow exposes the oriented TIFF size before pixel loading,
                # while retaining its original orientation tag until load().
                stored_dimensions = (int(original.tag_v2.get(256, original.width)),
                                     int(original.tag_v2.get(257, original.height)))
            exif = original.getexif()
            camera_tags = camera_ifd(exif)
            capture = camera_tags.get(36867, '')
            record.exif_time = capture_time(capture) or capture_time(exif.get(36867, ''))
            record.camera = str(exif.get(272, ''))
            record.software = str(exif.get(305, '') or original.info.get('Software', ''))
            record.editing_metadata = editing_metadata(original, exif, camera_tags)
            record.editing_metadata_version = EDIT_METADATA_VERSION
            record.animated = bool(getattr(original, 'is_animated', False))
            record.width, record.height = stored_dimensions
            if exif.get(274) in {5, 6, 7, 8}:
                record.width, record.height = record.height, record.width
            if not record.animated and (full_analysis or original.mode in {'I','I;16','I;16B','I;16L','F'}):
                native = (original.format == 'JPEG' or original.format == 'BMP' and original.mode == 'RGB'
                          or original.mode in {'I','I;16','I;16B','I;16L','F'})
                image = display_rgb(load_qimage(record.path) if native else _from_pillow(original))
                record.width, record.height = image.width(), image.height()
                thumb = image
                if image.width() > 512 or image.height() > 512:
                    thumb = image.scaled(QSize(512, 512), Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
            else:
                original.draft('RGB', (640, 640))
                thumb = ImageOps.exif_transpose(original)
                thumb.thumbnail((512, 512), Image.Resampling.LANCZOS)
                if thumb.mode in {'RGBA', 'LA'} or 'transparency' in thumb.info:
                    rgba = thumb.convert('RGBA')
                    bg = Image.new('RGB', rgba.size, '#eff2f7')
                    bg.paste(rgba, mask=rgba.getchannel('A'))
                    thumb = bg
                else:
                    thumb = thumb.convert('RGB')
            token = hashlib.blake2b((record.path + str(record.signature) + image_version(record.suffix)).encode('utf8'), digest_size=16).hexdigest()
            destination = thumbs / token[:2] / (token + '.jpg')
            destination.parent.mkdir(exist_ok=True)
            temporary = destination.with_suffix('.tmp')
            if isinstance(thumb, QImage):
                if not thumb.save(str(temporary), 'JPEG', 85):
                    raise OSError('The thumbnail could not be saved')
            else:
                thumb.save(temporary, format='JPEG', quality=85)
            temporary.replace(destination)
            record.thumb = str(destination)
    return image


def read_cached_editing_metadata(record: Record):
    """Fill the new metadata field for an older cached match."""
    if record.editing_metadata_version == EDIT_METADATA_VERSION or not record.current():
        return
    if record.editing_metadata and record.editing_metadata != NO_EDIT_METADATA:
        record.editing_metadata_version = EDIT_METADATA_VERSION
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(record.path) as original:
                # PNG can defer EXIF until the end of the image. The edit
                # check should use available headers during a cached scan.
                if original.format == 'PNG' and 'exif' not in original.info:
                    clue = editing_metadata(original, {}, {})
                else:
                    exif = original.getexif()
                    clue = editing_metadata(original, exif, camera_ifd(exif))
        if record.current():
            record.editing_metadata = clue
            record.editing_metadata_version = EDIT_METADATA_VERSION
    except (OSError, ValueError, TypeError, SyntaxError, OverflowError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        pass


def analyse(record: Record, thumbs: Path, need_blocks: bool, rotated: bool, control: Control | None = None) -> Record:
    try:
        if control:
            control.check()
        if record.error or record.category == 'Unreadable':
            record.class_version = ''
            record.scores.clear()
            record.visual_scores.clear()
            record.confidence = 0.0
        version = image_version(record.suffix)
        if record.image_version and record.image_version != version:
            record.blocks = record.rotations = record.detail = None
            record.class_version = ''
            record.orientation_prediction.clear()
        if not record.current():
            raise OSError('File changed since it was listed; rescan this folder')
        need_visual = need_blocks and (not record.blocks or not record.detail or not record.detail.startswith(HEADER))
        image = None
        if not (record.analysed and record.image_version == version and not record.error and record.thumb and Path(record.thumb).is_file()):
            image = make_thumbnail(record, thumbs, full_analysis=need_visual)
        if control:
            control.check()
        if need_visual and not record.animated:
            if image is None:
                image = display_rgb(load_qimage(record.path))
            record.blocks, record.detail = analyse_pixels(image)
            # Compare small array transforms later. Eight full-resolution grid
            # passes and eight stored grids per image are no longer needed.
            record.rotations = None
        if not record.current():
            raise OSError('File changed while it was being read; rescan this folder')
        record.error = ''
        if record.category == 'Unreadable' or record.reason.startswith('Image classification failed:'):
            record.category = 'Needs review'
            record.reason = 'Image readable again; not categorised'
        record.analysed = True
        record.image_version = version
    except Cancelled:
        raise
    except Exception as exc:
        record.error = f'{type(exc).__name__}: {exc}'
        record.category = 'Unreadable'
        record.reason = record.error
        record.blocks = record.rotations = record.detail = None
        record.analysed = False
        record.image_version = ''
        record.class_version = ''
        record.scores.clear()
        record.visual_scores.clear()
        record.confidence = 0.0
    return record
