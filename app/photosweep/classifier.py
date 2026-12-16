from __future__ import annotations

import json
import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
import re
import numpy as np
from PIL import Image, ImageOps

from .domain import Record
from .processing import ModelSession
from .sorting_evidence import categorise, image_layout
from .text_reading import TextReader, rgb_preview

VISION_VERSION = 'mobileclip-s0-prompt-ensemble-v5'
VERSION = 'mobileclip-s0-text-layout-v13'
FAST_VERSION = VISION_VERSION+'-fast-5'
REUSABLE_FAST = {VISION_VERSION+'-fast-4'}
REUSABLE_VISION = {VISION_VERSION, 'mobileclip-s0-text-evidence-v6', 'mobileclip-s0-text-layout-v7',
                   'mobileclip-s0-text-layout-v8', 'mobileclip-s0-text-layout-v9',
                   'mobileclip-s0-text-layout-v10', 'mobileclip-s0-text-layout-v11', 'mobileclip-s0-text-layout-v12'}
IMAGE_READ_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning)


def version_for(careful=True):
    return VERSION if careful else FAST_VERSION

PROMPTS = {
    'Photos': [
        'a photograph',
        'a portrait photograph of a person',
        'a photograph of a man',
        'a photograph of a woman',
        'a photograph of children',
        'a family photograph',
        'a selfie',
        'a photograph of a building',
        'a photograph of a street',
        'a photograph of a room',
        'a photograph of food',
        'a photograph of a cat',
        'a photograph of a dog',
        'a photograph of flowers',
        'a photograph of an object',
        'a photograph of mountains',
        'a photograph of the sea',
        'a photograph of a garden',
        'a photograph of a car',
    ],
    'Screenshots': [
        'a screenshot',
        'a screenshot of a phone app with buttons and a status bar',
        'a computer screenshot of a website or a desktop window',
        'a screenshot of a video game',
        'a screenshot of a social media app or a video player',
        'a screenshot of computer code or an error message',
    ],
    'Documents': [
        'a scanned document',
        'a page of printed text',
        'a handwritten document',
        'a photograph of a printed document with paragraphs of text on paper',
        'a scanned document page or a letter',
        'a photograph of handwritten notes or a notebook page',
        'a photograph of a certificate, form or identification card',
        'a photograph of a book page with Arabic writing',
        'a scanned page of a book in English',
        'a photograph of an exam paper, a worksheet or a timetable',
    ],
    'Receipts': [
        'a receipt',
        'a photograph of a shopping receipt with prices',
        'a photograph of a bill or an invoice',
        'a photograph of a train ticket, a boarding pass or a parking ticket',
    ],
    'Chats': [
        'a screenshot of a WhatsApp conversation with message bubbles',
        'a screenshot of a text message conversation',
        'a screenshot of a chat app with messages',
    ],
    'Memes & graphics': [
        'an internet meme with text on an image',
        'a digital illustration, cartoon or drawing',
        'a graphic poster, logo or advertisement',
        'a motivational quote or religious quote on a coloured background',
        'an infographic with text and diagrams',
    ],
}


@dataclass
class PreparedPhoto:
    views: np.ndarray | None
    preview: Image.Image | None = None
    scores: dict | None = None
    from_thumbnail: bool = False


class Classifier:
    def __init__(self, models: Path, threads: int = 2, careful=True, device='auto'):
        self.models = models
        model_path = models / 'vision_model.onnx'
        embeddings = models / 'categories.npz'
        if not model_path.is_file() or not embeddings.is_file():
            raise RuntimeError('The image model is missing. Extract the complete ZIP, including the models folder.')
        self.model = ModelSession(model_path, threads, device)
        with np.load(embeddings, allow_pickle=False) as data:
            self.embeddings = data['embeddings']
            self.labels = data['labels'].tolist()
        self.last_error = ''
        self._visual_cache = OrderedDict()
        self._text_cache = OrderedDict()
        self.careful = careful
        self.stamp = version_for(careful)
        self.reader = TextReader(models, threads, device) if careful else None
        self.used_vision = False

    @staticmethod
    def prepare(path: str) -> np.ndarray:
        with Image.open(path) as source:
            # Preserve the entire image. A centre crop can discard most of a
            # long receipt or a phone screenshot.
            image = ImageOps.pad(source.convert('RGB'), (256, 256), method=Image.Resampling.BILINEAR, color='white')
            return np.asarray(image, dtype=np.float32).transpose(2, 0, 1) / 255.0

    def prepare_views(self, record):
        return self.prepare_photo(record, reuse=False).views

    def prepare_photo(self, record, reuse=True):
        from .orientation import PREVIEW_SIDE, read_image, transform_image, effective
        if not record.current():
            raise OSError('File changed; rescan before categorising')
        orientation = effective(record)
        if not self.careful:
            if reuse and record.class_version in REUSABLE_FAST and self.valid_scores(record.visual_scores):
                return PreparedPhoto(None, scores=record.visual_scores)
            if not orientation:
                return PreparedPhoto(np.stack([self.prepare(record.thumb)]))
            image = transform_image(read_image(record.thumb), orientation)
            image = ImageOps.pad(image, (256, 256), method=Image.Resampling.BILINEAR, color='white')
            return PreparedPhoto(np.asarray(image, dtype=np.float32).transpose(2, 0, 1)[None] / 255)
        if reuse and record.class_version in REUSABLE_VISION and self.valid_scores(record.visual_scores):
            if record.thumb and Path(record.thumb).is_file():
                preview = read_image(record.thumb)
                if orientation:
                    preview = transform_image(preview, orientation)
                return PreparedPhoto(None, rgb_preview(preview), dict(record.visual_scores), True)
        source = read_image(record.path, preview_side=PREVIEW_SIDE)
        if orientation:
            source = transform_image(source, orientation)
        if source.mode == 'RGBA':
            background = Image.new('RGB', source.size, 'white')
            background.paste(source, mask=source.getchannel('A'))
            source = background
        w, h = source.size
        short = min(w, h)
        if h > 1.5*w:
            crops = [(0, 0, w, w), (0, h-w, w, h)]
        elif w > 1.5*h:
            crops = [(0, 0, h, h), (w-h, 0, w, h)]
        else:
            x, y = (w-short)//2, (h-short)//2
            crops = [(x, y, x+short, y+short), (w//8, h//8, w-w//8, h-h//8)]
        arrays = []
        for box in [None, *crops]:
            view = source.crop(box) if box else source
            view = ImageOps.pad(view, (256, 256), method=Image.Resampling.BILINEAR, color='white')
            arrays.append(np.asarray(view, dtype=np.float32).transpose(2, 0, 1) / 255)
        if not record.current():
            raise OSError('File changed during categorisation')
        return PreparedPhoto(np.stack(arrays), rgb_preview(source))

    @property
    def backend(self):
        devices = {self.model.backend} if self.used_vision else set()
        if self.reader:
            devices.update(session.backend for session in self.reader.sessions.values())
        return ' + '.join(sorted(devices, reverse=True)) or 'cache'

    def finish(self, record, scores, photo, control):
        info = {}
        text_category = max(scores, key=scores.get) in {'Documents', 'Receipts', 'Chats'}
        if self.careful or text_category:
            if control:
                control.check()
            try:
                if self.reader is None:
                    self.reader = TextReader(self.models, self.model.threads, self.model.device)
                if photo.preview is None:
                    from .orientation import PREVIEW_SIDE, read_image, transform_image, effective
                    source = read_image(record.path, preview_side=PREVIEW_SIDE)
                    photo.preview = rgb_preview(transform_image(source, effective(record)))
                info = self.text_evidence(record, scores, photo)
            except (OSError, ValueError, RuntimeError) as exc:
                self.assign(record, scores, self.stamp)
                record.reason = f'Image classification failed: text check unavailable ({exc})'
                record.class_version = ''
                return
        self.assign(record, scores, self.stamp, info)

    def text_evidence(self, record, scores, photo):
        from .orientation import PREVIEW_SIDE, read_image, transform_image, effective
        preview = photo.preview
        flat, saturated = image_layout(preview)
        other = max(value for kind, value in scores.items() if kind != 'Photos')
        if scores['Photos'] >= .16 and scores['Photos'] - other >= .05 and flat < .47:
            return {}
        key = None
        if not photo.from_thumbnail:
            # Matching model inputs alone can hide differences in small text.
            # Reuse the reading only when the actual OCR input also matches.
            key = (preview.size, hashlib.sha256(preview.tobytes()).digest(),
                   tuple(scores[name] for name in PROMPTS))
            if key in self._text_cache:
                if not record.current():
                    raise OSError('File changed during the text check')
                self._text_cache.move_to_end(key)
                return self._text_cache[key]
        boxes = self.reader.detect(preview)
        body = max(scores[name] for name in ('Documents', 'Receipts', 'Chats', 'Screenshots'))
        text_likely = body >= .135 and body >= max(scores.values())-.028
        if photo.from_thumbnail and (len(boxes) >= 2 or text_likely):
            if not record.current():
                raise OSError('File changed; rescan before categorising')
            source = read_image(record.path, preview_side=PREVIEW_SIDE)
            rotation = effective(record)
            if rotation:
                source = transform_image(source, rotation)
            preview = rgb_preview(source)
            flat, saturated = image_layout(preview)
            boxes = self.reader.detect(preview)
        reading_limit = 12 if text_likely else 8
        reading = self.reader.read(preview, boxes, limit=reading_limit)
        if not reading.proof:
            horizontal = len(self.reader.horizontal(boxes))
            if horizontal >= 2:
                reverse = self.reader.read(preview, boxes, limit=reading_limit, reverse=True)
                if reverse.proof and reverse.quality > reading.quality:
                    reading = reverse
            if not reading.proof and (text_likely or len(boxes)-horizontal >= 2):
                turned = transform_image(preview, 5)
                side_boxes = self.reader.detect(turned)
                sideways = self.reader.read(turned, side_boxes, limit=reading_limit)
                if not sideways.proof:
                    reverse = self.reader.read(turned, side_boxes, limit=reading_limit, reverse=True)
                    sideways = max((sideways, reverse), key=lambda item: item.quality)
                if sideways.proof and sideways.quality > reading.quality:
                    reading = sideways
        if not record.current():
            raise OSError('File changed during the text check')
        result = categorise(scores, reading, flat, saturated)
        if key is not None:
            self._text_cache[key] = result
            if len(self._text_cache) > 1024:
                self._text_cache.popitem(last=False)
        return result

    def predict(self, records: list[Record], prepared=None, control=None):
        pending = {}
        for record in records:
            try:
                photo = self.prepare_photo(record) if prepared is None else prepared[record]
                if isinstance(photo, Exception):
                    raise photo
                if photo.scores is not None:
                    self.finish(record, photo.scores, photo, control)
                    continue
                fingerprint = hashlib.sha256(np.ascontiguousarray(photo.views)).digest()
                if fingerprint in self._visual_cache:
                    self.finish(record, self._visual_cache[fingerprint], photo, control)
                    self._visual_cache.move_to_end(fingerprint)
                elif fingerprint in pending:
                    pending[fingerprint][1].append((record, photo))
                else:
                    pending[fingerprint] = (photo.views, [(record, photo)])
            except IMAGE_READ_ERRORS as exc:
                record.reason = f'Image classification failed: {exc}'
                record.category = 'Needs review'
                record.class_version = ''
                record.visual_scores.clear()
                record.category_evidence.clear()
                record.scores.clear()
                record.confidence = 0.0
        if not pending:
            return
        self.used_vision = True
        output = self.model.run(np.concatenate([array for array, _ in pending.values()]))
        features = next(x for x in output if x.ndim == 2 and x.shape[-1] == self.embeddings.shape[-1])
        if not np.all(np.isfinite(features)):
            raise ValueError('The image model returned invalid features')
        features = features / np.maximum(np.linalg.norm(features, axis=1, keepdims=True), 1e-12)
        all_scores = features @ self.embeddings.T
        if self.careful:
            all_scores = (all_scores.reshape(len(pending),3,-1)*np.asarray([.6,.2,.2])[None,:,None]).sum(axis=1)
        categories = list(PROMPTS)
        for fingerprint, row in zip(pending, all_scores):
            # Prompt counts differ by category, so take the best two prompt
            # similarities, rather than a softmax over every prompt.
            scores = {}
            for category in categories:
                values = sorted((float(v) for v, label in zip(row, self.labels) if label == category), reverse=True)
                scores[category] = .7 * values[0] + .3 * values[1]
            self._visual_cache[fingerprint] = scores
            if len(self._visual_cache) > 4096:
                self._visual_cache.popitem(last=False)
            for record, photo in pending[fingerprint][1]:
                self.finish(record, scores, photo, control)

    @staticmethod
    def valid_scores(visual_scores):
        try:
            values = np.asarray(list(visual_scores.values()), dtype=float)
            return (values.ndim == 1 and values.size == len(PROMPTS) and set(visual_scores) == set(PROMPTS)
                    and np.all(np.isfinite(values)) and np.all(np.abs(values) <= 1.001))
        except (TypeError, ValueError, AttributeError):
            return False

    @staticmethod
    def assign(record: Record, visual_scores: dict, stamp=VERSION, evidence=None):
        # Pixel evidence can be shared by verified copies. Each path keeps its
        # own filename hints and manual category correction.
        record.category_evidence = {}
        if not Classifier.valid_scores(visual_scores):
            record.visual_scores.clear()
            record.scores.clear()
            record.confidence = 0.0
            record.category = 'Needs review'
            record.reason = 'Image classification failed: invalid model scores'
            record.class_version = ''
            return
        visual_scores = {name: float(value) for name, value in visual_scores.items()}
        record.visual_scores = dict(visual_scores)
        scores = dict(visual_scores)
        name_hint = bool(re.search(r'(^|[ _-])(screenshots?|screen shots?|screen_capture|screen-capture|screencap)([ _\d.-]|$)', Path(record.path).stem, re.I))
        software_hint = 'screenshot' in record.software.casefold()
        hint_supported = (name_hint or software_hint) and max(scores.values())-scores['Screenshots'] <= .035
        if hint_supported:
            if max(scores, key=scores.get) != 'Chats':
                scores['Screenshots'] += .04 if software_hint else .025
        elif record.camera:
            scores['Photos'] += .015
        ranked = sorted(scores, key=scores.get, reverse=True)
        best, second = ranked[:2]
        margin = scores[best] - scores[second]
        record.confidence = margin
        record.scores = {k: round(v, 4) for k, v in scores.items()}
        if scores[best] < .14 or margin < .018:
            record.category = 'Needs review'
            record.reason = f'Close match: {best} / {second}'
        else:
            record.category = best
            record.reason = 'Screenshot filename or metadata + image model' if hint_supported else 'Local image model · multiple views' if stamp == VERSION else 'Local image model'
        kind = evidence.get('category') if isinstance(evidence, dict) else None
        if isinstance(kind, str) and kind in PROMPTS and isinstance(evidence.get('reason'), str):
            record.category_evidence = dict(evidence)
            if kind != 'Photos' or not hint_supported:
                record.category = kind
                record.reason = evidence['reason']
        unconfirmed = evidence.get('unconfirmed_text') if isinstance(evidence, dict) else None
        text_types = {'Documents', 'Receipts', 'Chats'}
        candidate = (record.category if record.category in text_types else best if best in text_types
                     else unconfirmed if isinstance(unconfirmed, str) and unconfirmed in text_types else None)
        if stamp in {VERSION, FAST_VERSION} and not kind and candidate and (not hint_supported or best in text_types):
            record.category_evidence = {'unconfirmed_text': candidate}
            record.reason = f'Possible {candidate.lower()}; confirm the text and layout'
            record.category = 'Needs review'
        record.class_version = stamp


def build_embeddings(models: Path):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(str(models / 'tokenizer.json'))
    tokenizer.enable_padding(length=77, pad_id=0, pad_token='!')
    tokenizer.enable_truncation(max_length=77)
    texts = [text for examples in PROMPTS.values() for text in examples]
    labels = [label for label, examples in PROMPTS.items() for _ in examples]
    tokens = tokenizer.encode_batch(texts)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(models / 'text_model.onnx'), options, providers=['CPUExecutionProvider'])
    inputs = {}
    for input_ in session.get_inputs():
        values = [t.attention_mask if input_.name == 'attention_mask' else t.ids for t in tokens]
        inputs[input_.name] = np.asarray(values, dtype=np.int64)
    outputs = session.run(None, inputs)
    embeddings = next(x for x in outputs if x.ndim == 2)
    embeddings /= np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)
    np.savez_compressed(models / 'categories.npz', embeddings=embeddings, labels=np.asarray(labels))
    (models / 'prompts.json').write_text(json.dumps(PROMPTS, ensure_ascii=False, indent=2), encoding='utf8')
