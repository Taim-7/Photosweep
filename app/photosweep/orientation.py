"""Local orientation suggestions and reviewed, lossless output copies."""
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
import os
import tempfile

import numpy as np
from PIL import Image, ImageOps

from .domain import Cancelled, has_link_component
from .processing import ModelSession
from .similarity import SIDE, transformed, unpack
from .text_reading import TextReader, rgb_preview, row_count

VERSION = 'text-confirmed-orientation-6'
PHOTO_CONFIDENCE = .91
TEXT_LINES = 8
PREVIEW_SIDE = 1600
TEXT_TYPES = {'Documents', 'Receipts', 'Screenshots', 'Chats', 'Memes & graphics'}
ROTATIONS = (0, 5, 2, 7)
NAMES = ('Original orientation', 'Mirror horizontally', 'Rotate 180°', 'Mirror vertically',
         'Mirror then turn left', 'Rotate right 90°', 'Mirror then turn right', 'Rotate left 90°')
_BASE = np.arange(6).reshape(2, 3)
_VIEWS = [transformed(_BASE, n) for n in range(8)]
_COMPOSE = tuple(tuple(next(n for n, view in enumerate(_VIEWS)
                            if np.array_equal(transformed(before, after), view))
                       for before in _VIEWS) for after in range(8))


def compose(after, before):
    return _COMPOSE[after][before]


def effective(record):
    return compose(ROTATIONS[record.view_rotation % 4], record.view_orientation % 8)


def transform_image(image, orientation):
    operations = (None, Image.Transpose.FLIP_LEFT_RIGHT, Image.Transpose.ROTATE_180,
                  Image.Transpose.FLIP_TOP_BOTTOM, Image.Transpose.TRANSPOSE,
                  Image.Transpose.ROTATE_270, Image.Transpose.TRANSVERSE, Image.Transpose.ROTATE_90)
    operation = operations[orientation % 8]
    return image.copy() if operation is None else image.transpose(operation)


def read_image(path, preserve_depth=False, preview_side=None):
    with Image.open(path) as source:
        if preview_side and not preserve_depth and source.format == 'JPEG':
            scale = preview_side / max(source.size)
            if scale < .5:
                # JPEG decoders can downsample at decode time. Keep extra
                # pixels for the later text preview and model crops.
                source.draft('RGB', tuple(max(1, round(n * scale)) for n in source.size))
        if preserve_depth and source.mode in {'I;16', 'I;16B', 'I;16L', 'I;16N'}:
            upright = ImageOps.exif_transpose(source)
            if upright.mode in {'I;16', 'I;16B'}:
                return upright
            # Pillow's PNG writer accepts native or big-endian 16-bit
            # greyscale. Convert the byte order without clipping the samples.
            greyscale = Image.fromarray(np.asarray(upright, dtype=np.uint16))
            greyscale.info.update(upright.info)
            return greyscale
        if source.mode not in {'I', 'I;16', 'I;16B', 'I;16L', 'F'}:
            ImageOps.exif_transpose(source, in_place=True)
            mode = 'RGBA' if source.mode in {'RGBA', 'LA'} or 'transparency' in source.info else 'RGB'
            return source if source.mode == mode else source.convert(mode)
    from .imaging import load_qimage
    from PySide6.QtGui import QImage
    image = load_qimage(str(path)).convertToFormat(QImage.Format.Format_RGB888)
    raw = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())[:, :image.width()*3]
    return Image.fromarray(raw.reshape(image.height(), image.width(), 3).copy())


@dataclass
class Proposal:
    record: object
    orientation: int
    confidence: float
    reason: str


@dataclass(frozen=True)
class ViewDecision:
    orientation: int
    confidence: float
    reason: str
    status: str


class OrientationModels:
    def __init__(self, models, threads=2, device='auto'):
        self.models = Path(models)
        self.threads = min(4, max(1, threads))
        self.device = device
        self.session = None
        self.reader = TextReader(models, threads, device)

    def predict(self, image):
        if self.session is None:
            self.session = ModelSession(self.models/'photo_orientation.onnx', self.threads, self.device)
        rgb = image.resize((416, 416), Image.Resampling.BILINEAR).crop((16, 16, 400, 400))
        pixels = np.asarray(rgb, dtype=np.float32) / 255
        mean = np.asarray([.485, .456, .406], dtype=np.float32)
        std = np.asarray([.229, .224, .225], dtype=np.float32)
        array = np.ascontiguousarray(((pixels-mean)/std).transpose(2, 0, 1)[None])
        scores = np.asarray(self.session.run(array)[0]).reshape(-1)
        if scores.size != 4 or not np.isfinite(scores).all():
            raise ValueError('Invalid photo orientation model result')
        if np.min(scores) < 0 or abs(float(scores.sum())-1) > .01:
            exp = np.exp(scores-scores.max())
            scores = exp/exp.sum()
        index = int(scores.argmax())
        return ROTATIONS[index], float(scores[index])

    def mirrored_text(self, views, reading_quality, control):
        candidates = []
        for turn, view, boxes in views:
            if row_count(self.reader.horizontal(boxes)) < 2:
                continue
            control.check()
            flipped = transform_image(view, 1)
            width = flipped.width
            flipped_boxes = tuple(sorted(((width-x1, y0, width-x0, y1) for x0, y0, x1, y1 in boxes),
                                         key=lambda box: (box[1], box[0])))
            orientation = compose(1, turn)
            for reverse in (False, True):
                control.check()
                reading = self.reader.read(flipped, flipped_boxes, limit=TEXT_LINES, reverse=reverse)
                result = compose(2, orientation) if reverse else orientation
                candidates.append((reading.quality, result, reading))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        quality, orientation, reading = candidates[0]
        next_quality = candidates[1][0] if len(candidates) > 1 else 0
        lines = reading.credible_lines
        if (reading.proof and reading.letters >= 28 and quality >= 1.45*max(next_quality, reading_quality)+8):
            confidence = float(np.mean([line.confidence for line in lines]))
            if confidence >= .90:
                return ViewDecision(orientation, confidence, 'Multiple lines read clearly only after mirroring', 'proposed')
        return None

    def correction(self, image, record, control):
        image = rgb_preview(image)
        boxes = self.reader.detect(image)
        current = self.reader.read(image, boxes, limit=TEXT_LINES)
        if current.proof:
            return ViewDecision(0, 1.0, 'Text already reads in this view', 'upright')
        control.check()
        photo_vote = None
        if record.kind == 'Photos' and len(boxes) < 2:
            photo_vote = self.predict(image)
            if photo_vote[0] == 0 and photo_vote[1] >= PHOTO_CONFIDENCE:
                return ViewDecision(0, photo_vote[1], 'Photo already appears upright', 'upright')

        horizontal = self.reader.horizontal(boxes)
        reverse = None
        if row_count(horizontal) >= 3 and len(horizontal) >= .8*len(boxes):
            reverse = self.reader.read(image, boxes, limit=TEXT_LINES, reverse=True)
            if reverse.proof and reverse.quality >= 1.5*current.quality + 8:
                confidence = float(np.mean([line.confidence for line in reverse.credible_lines]))
                return ViewDecision(2, confidence, 'Multiple lines read more clearly after this rotation', 'proposed')

        sideways = transform_image(image, 5)
        side_boxes = self.reader.detect(sideways)
        if record.kind in TEXT_TYPES or len(boxes) >= 2 or len(side_boxes) >= 2:
            readings = {0: current, 5: self.reader.read(sideways, side_boxes, limit=TEXT_LINES)}
            control.check()
            readings[2] = reverse or self.reader.read(image, boxes, limit=TEXT_LINES, reverse=True)
            readings[7] = self.reader.read(sideways, side_boxes, limit=TEXT_LINES, reverse=True)
            ordered = sorted(readings, key=lambda turn: readings[turn].quality, reverse=True)
            winner, other = ordered[:2]
            best = readings[winner]
            if winner and best.proof and best.quality >= 1.5*readings[other].quality + 8:
                confidence = float(np.mean([line.confidence for line in best.credible_lines]))
                return ViewDecision(winner, confidence, 'Multiple lines read more clearly after this rotation', 'proposed')
            dense_rows = max(row_count(horizontal), row_count(self.reader.horizontal(side_boxes)))
            if record.kind in TEXT_TYPES or dense_rows >= 3:
                mirror = self.mirrored_text(((0, image, boxes), (5, sideways, side_boxes)), best.quality, control)
                if mirror:
                    return mirror
            if record.kind in TEXT_TYPES or dense_rows >= 4 or any(r.credible_lines for r in readings.values()):
                return ViewDecision(0, 0.0, 'Text did not confirm an orientation change', 'unclear')

        if record.kind != 'Photos' or current.credible_lines:
            return ViewDecision(0, 0.0, 'Orientation unclear', 'unclear')
        first = photo_vote or self.predict(image)
        if first[1] < PHOTO_CONFIDENCE:
            return ViewDecision(0, first[1], 'Photo model was not confident', 'unclear')
        if not first[0]:
            return ViewDecision(0, first[1], 'Photo already appears upright', 'upright')
        votes = [first]
        for turn, view in [(5, sideways), (2, transform_image(image, 2))]:
            control.check()
            rotation, confidence = self.predict(view)
            votes.append((compose(rotation, turn), confidence))
        if all(turn == first[0] and confidence >= PHOTO_CONFIDENCE for turn, confidence in votes):
            return ViewDecision(first[0], min(confidence for _, confidence in votes),
                                'Photo model agreed across three views', 'proposed')
        return ViewDecision(0, 0.0, 'Photo orientation checks disagree', 'unclear')


def reference_view(record, keeper, model, verified):
    """Match the view of a verified original when the orientation is unique."""
    if keeper is None or record.kind != 'Photos' or not record.detail:
        return None

    def layout(data):
        grey = np.frombuffer(unpack(data), dtype=np.uint8, count=SIDE*SIDE)
        return grey.reshape(48, SIDE//48, 48, SIDE//48).mean(axis=(1, 3))

    copy, original = layout(record.detail), layout(keeper.detail)
    distances = sorted((float(np.mean(np.abs(transformed(copy, turn)-original))), turn)
                       for turn in range(8))
    (best, turn), (other, _) = distances[:2]
    w, h = record.dimensions[::-1] if turn >= 4 else record.dimensions
    aspect_a, aspect_b = w*keeper.height, h*keeper.width
    if (best > 4 or other-best < 6 or min(aspect_a, aspect_b) <= 0
            or abs(aspect_a-aspect_b) > .02*max(aspect_a, aspect_b)):
        return None
    if keeper not in verified:
        upright = effective(keeper)
        if not upright and keeper.current():
            source = read_image(keeper.path, preview_side=PREVIEW_SIDE)
            rotation, confidence = model.predict(rgb_preview(source))
            upright = 0 if not rotation and confidence >= PHOTO_CONFIDENCE else None
        verified[keeper] = upright if keeper.current() else None
    orientation = verified[keeper]
    if orientation is None:
        return None
    if effective(keeper):
        reason = 'Matches the view you saved for the main photo'
    else:
        reason = 'Matches the protected main photo'
    return compose(orientation, turn), 1.0, reason


def suggest(records, groups, models, directory, control, report, device='auto', threads=2):
    from .cache import Cache
    model = OrientationModels(models, threads, device)
    proposals, warnings = [], []
    shared = OrderedDict()
    references, verified = {}, {}
    checked = uncertain = upright = skipped = failed = 0
    cache = Cache(directory)
    cancelled = False
    try:
        for group in groups:
            control.check()
            keeper = group.keeper
            if (group.method == 'Similar photos' and keeper.kind == 'Photos' and keeper.detail
                    and not keeper.error and not keeper.animated and (keeper.is_ref or effective(keeper))):
                references.update((record, keeper) for record in group.members[1:]
                                  if group.scores.get(record.id, 0) >= 98)
        for index, record in enumerate(records):
            control.check()
            report('Checking image orientation', index, len(records), record.name)
            if record.error or record.animated or not record.thumb or effective(record):
                skipped += 1
                continue
            try:
                if not record.current():
                    raise OSError('File changed; rescan before checking orientation')
                aligned = reference_view(record, references.get(record), model, verified)
                if aligned is not None:
                    checked += 1
                    if aligned[0]:
                        proposals.append(Proposal(record, *aligned))
                    else:
                        upright += 1
                    continue
                saved = record.orientation_prediction
                identity = (record.size, record.digest, record.kind) if record.digest else None
                reused = shared.get(identity)
                if (saved.get('version') == VERSION and saved.get('kind') == record.kind
                        and type(saved.get('correction')) is int and 0 <= saved['correction'] < len(NAMES)
                        and isinstance(saved.get('confidence'), (int, float))
                        and 0 <= saved['confidence'] <= 1 and isinstance(saved.get('reason'), str)
                        and saved.get('status') in ('proposed', 'upright', 'unclear')
                        and bool(saved['correction']) == (saved['status'] == 'proposed')):
                    decision = ViewDecision(saved['correction'], saved['confidence'], saved['reason'], saved['status'])
                else:
                    decision = reused or model.correction(read_image(record.path, preview_side=PREVIEW_SIDE), record, control)
                    if not record.current():
                        raise OSError('File changed during orientation analysis')
                    record.orientation_prediction = {'version': VERSION, 'kind': record.kind, 'correction': decision.orientation,
                                                     'confidence': decision.confidence, 'reason': decision.reason, 'status': decision.status}
                    cache.update_view(record)
                if identity is not None:
                    shared[identity] = decision
                    shared.move_to_end(identity)
                    if len(shared) > 1024:
                        shared.popitem(last=False)
                checked += 1
                if decision.status == 'proposed':
                    proposals.append(Proposal(record, decision.orientation, decision.confidence, decision.reason))
                elif decision.status == 'upright':
                    upright += 1
                else:
                    uncertain += 1
                if checked % 64 == 0:
                    cache.commit()
            except (OSError, ValueError, RuntimeError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
                failed += 1
                warnings.append(f'{record.path}: {exc}')
    except Cancelled:
        cancelled = True
    finally:
        cache.close()
    return {'proposals': proposals, 'warnings': warnings, 'cancelled': cancelled,
            'checked': checked, 'uncertain': uncertain, 'upright': upright, 'skipped': skipped, 'failed': failed}


def export_copies(proposals, destination, control, report):
    destination = Path(destination)
    if not destination.is_dir() or has_link_component(destination):
        raise ValueError('Choose a normal destination folder without symbolic links')
    folder = Path(tempfile.mkdtemp(prefix='PhotoSweep_Corrected_', dir=destination))
    outcome = {'folder': str(folder), 'successes': [], 'failures': [], 'cancelled': False}
    try:
        for index, proposal in enumerate(proposals):
            control.check()
            record = proposal.record
            report('Saving corrected PNG copies', index, len(proposals), record.name)
            try:
                if not record.current():
                    raise OSError('File changed since scanning; the copy was skipped')
                image = transform_image(read_image(record.path, preserve_depth=True), proposal.orientation)
                if not record.current():
                    raise OSError('File changed while reading; the copy was skipped')
                slot = folder/f'{index+1:05d}'
                slot.mkdir()
                target = slot/(Path(record.path).stem+'.png')
                exif = image.getexif()
                exif[274] = 1
                exif[256], exif[257] = image.size
                options = {'exif': exif.tobytes()}
                if image.info.get('icc_profile'):
                    options['icc_profile'] = image.info['icc_profile']
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=slot, suffix='.part', delete=False) as stream:
                        temporary = Path(stream.name)
                        image.save(stream, format='PNG', **options)
                        stream.flush()
                        os.fsync(stream.fileno())
                    control.check()
                    if os.path.lexists(target):
                        raise FileExistsError('The destination is occupied')
                    temporary.rename(target)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
                outcome['successes'].append(str(target))
            except (OSError, ValueError) as exc:
                outcome['failures'].append(f'{record.path}: {exc}')
    except Cancelled:
        outcome['cancelled'] = True
    return outcome
