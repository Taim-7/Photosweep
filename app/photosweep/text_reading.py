"""Local text evidence for sorting and conservative orientation review."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import unicodedata

import numpy as np
from PIL import Image
from scipy import ndimage

from .processing import ModelSession

MEAN = np.asarray([.485, .456, .406], dtype=np.float32)
STD = np.asarray([.229, .224, .225], dtype=np.float32)
ARABIC = re.compile(r'[\u0621-\u064a]')
ARABIC_WORDS = re.compile(r'[\u0621-\u064a]{2,}')
LATIN_WORDS = re.compile(r"[a-zA-Z]{2,}")
COMMON = set('the this that with from and are for your you was will have not one when here to in is it of on by at من في على إلى هذا هذه الذي التي قبل بعد مع إلى حتى هنا النص عن كل كان تكون يوم تم ذلك نحن عند بين خلال'.split())


def normal_text(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    return ''.join(c for c in text if not unicodedata.combining(c)).replace('ـ', '')


def rgb_preview(image, limit=1200):
    scale = min(1, limit/max(image.size))
    if scale < 1:
        image = image.resize(tuple(max(1, round(size*scale)) for size in image.size), Image.Resampling.LANCZOS)
    if image.mode == 'RGBA':
        rgb = Image.new('RGB', image.size, 'white')
        rgb.paste(image, mask=image.getchannel('A'))
    elif image.mode == 'RGB':
        rgb = image
    else:
        rgb = image.convert('RGB')
    return rgb


def row_count(boxes):
    rows = []
    for _, top, _, bottom in sorted(boxes, key=lambda box: box[1]):
        for index, (start, end) in enumerate(rows):
            overlap = min(end, bottom) - max(start, top)
            if overlap >= .55 * min(end-start, bottom-top):
                rows[index] = min(start, top), max(end, bottom)
                break
        else:
            rows.append((top, bottom))
    return len(rows)


def join_words(boxes):
    lines = []
    for left, top, right, bottom in sorted(boxes):
        for index, (x0, y0, x1, y1) in enumerate(lines):
            height = min(bottom-top, y1-y0)
            overlap = min(bottom, y1) - max(top, y0)
            if overlap >= .60 * height and left-x1 <= 1.2*height:
                if max(right, x1)-x0 >= 1.4 * (max(bottom, y1)-min(top, y0)):
                    lines[index] = (x0, min(y0, top), max(x1, right), max(y1, bottom))
                    break
        else:
            lines.append((left, top, right, bottom))
    return tuple(sorted(lines, key=lambda box: (box[1], box[0])))


@dataclass(frozen=True)
class Line:
    text: str
    confidence: float
    box: tuple

    @property
    def words(self):
        text = normal_text(self.text)
        return LATIN_WORDS.findall(text) + ARABIC_WORDS.findall(text)

    @property
    def letters(self):
        return sum(len(word) for word in self.words)

    @property
    def credible(self):
        return self.confidence >= .83 and self.letters >= 6 and len(set(normal_text(self.text))) >= 5


@dataclass(frozen=True)
class Reading:
    lines: tuple
    boxes: tuple
    size: tuple

    @property
    def credible_lines(self):
        return [line for line in self.lines if line.credible]

    @property
    def letters(self):
        return sum(line.letters for line in self.credible_lines)

    @property
    def proof(self):
        lines = self.credible_lines
        return (len(lines) >= 2 and row_count([line.box for line in lines]) >= 2 and self.letters >= 22
                and np.mean([line.confidence for line in lines]) >= .88)

    @property
    def quality(self):
        value = 0.0
        for line in self.lines:
            if line.confidence < .65 or line.letters < 4:
                continue
            common = len(set(line.words) & COMMON)
            value += min(line.letters, 35) * line.confidence ** 3 + min(3, common) * 1.5
        return value

    @property
    def text(self):
        return ' '.join(normal_text(line.text) for line in self.lines if line.confidence >= .72)


class TextReader:
    def __init__(self, models, threads=2, device='auto'):
        self.models = Path(models)
        self.threads = min(4, max(1, threads))
        self.device = device
        self.sessions = {}
        self.characters = json.loads((self.models/'text_characters.json').read_text(encoding='utf8'))

    def session(self, name):
        if name not in self.sessions:
            self.sessions[name] = ModelSession(self.models/f'text_{name}.onnx', self.threads, self.device)
        return self.sessions[name]

    def detect(self, image):
        width, height = image.size
        if min(width, height) < 12:
            return ()
        scale = min(1.5, 960 / max(width, height))
        shape = tuple(max(32, round(n * scale / 32) * 32) for n in (width, height))
        rgb = np.asarray(image.resize(shape, Image.Resampling.BILINEAR), dtype=np.float32)
        pixels = ((rgb[..., ::-1] / 255 - MEAN) / STD).transpose(2, 0, 1)[None]
        values = np.asarray(self.session('detector').run(np.ascontiguousarray(pixels))[0])[0, 0]
        if values.ndim != 2 or not np.all(np.isfinite(values)):
            raise ValueError('Text detector returned invalid data')
        labels, _ = ndimage.label(values >= .30, structure=np.ones((3, 3), dtype=bool))
        scale_x, scale_y = width / values.shape[1], height / values.shape[0]
        boxes = []
        for index, region in enumerate(ndimage.find_objects(labels), 1):
            if region is None:
                continue
            y, x = region
            w, h = x.stop - x.start, y.stop - y.start
            if min(w, h) < 3 or max(w, h) < 12:
                continue
            score = values[region][labels[region] == index].mean()
            if score < .55:
                continue
            margin = max(2, round(.55 * min(w, h)))
            box = (max(0, round((x.start-margin)*scale_x)), max(0, round((y.start-margin)*scale_y)),
                   min(width, round((x.stop+margin)*scale_x)), min(height, round((y.stop+margin)*scale_y)))
            boxes.append(box)
        if len(boxes) > 512:
            boxes.sort(key=lambda box: (box[2]-box[0])*(box[3]-box[1]), reverse=True)
            boxes = boxes[:512]
        return join_words(boxes)

    @staticmethod
    def horizontal(boxes):
        return [box for box in boxes if box[2]-box[0] >= 1.6 * (box[3]-box[1])]

    @staticmethod
    def sample(boxes, limit):
        if len(boxes) <= limit:
            return boxes
        return [boxes[index] for index in np.linspace(0, len(boxes)-1, limit, dtype=int)]

    @staticmethod
    def decode(row, characters, arabic):
        indices = row.argmax(axis=1)
        confidence = row[np.arange(row.shape[0]), indices]
        keep = np.r_[True, indices[1:] != indices[:-1]] & (indices != 0)
        selected = indices[keep]
        text = ''.join(characters[index-1] for index in selected if index <= len(characters))
        if arabic and ARABIC.search(normal_text(text)):
            # Arabic recognition returns characters in visual order. Preserve
            # Latin and number runs while recovering right-to-left word order.
            runs = re.findall(r'[a-zA-Z0-9 :*./%+\-]+|[^a-zA-Z0-9 :*./%+\-]', text)
            text = ''.join(reversed(runs))
        return unicodedata.normalize('NFKC', text).strip(), float(confidence[keep].mean()) if keep.any() else 0.0

    def recognise(self, crops, language):
        if not crops:
            return []
        results = []
        for start in range(0, len(crops), 8):
            batch = crops[start:start+8]
            widths = [min(960, max(4, math.ceil(48 * im.width / im.height))) for im in batch]
            width = max(160, math.ceil(max(widths)/32)*32)
            pixels = np.zeros((len(batch), 3, 48, width), dtype=np.float32)
            for index, (image, target_width) in enumerate(zip(batch, widths)):
                resized = image.resize((target_width, 48), Image.Resampling.BILINEAR)
                data = np.asarray(resized, dtype=np.float32)[..., ::-1] / 127.5 - 1
                pixels[index, :, :, :target_width] = data.transpose(2, 0, 1)
            scores = np.asarray(self.session(language).run(pixels)[0])
            characters = self.characters[language]
            if scores.ndim != 3 or scores.shape[0] != len(batch) or scores.shape[2] != len(characters)+1 or not np.all(np.isfinite(scores)):
                raise ValueError('Text recognition returned invalid data')
            if np.min(scores) < 0 or not np.allclose(scores.sum(axis=2), 1, atol=.02):
                scores = np.exp(scores-scores.max(axis=2, keepdims=True))
                scores /= scores.sum(axis=2, keepdims=True)
            results.extend(self.decode(row, characters, language=='arabic') for row in scores)
        return results

    def read(self, image, boxes=None, limit=8, reverse=False):
        boxes = self.detect(image) if boxes is None else boxes
        selected = self.sample(self.horizontal(boxes), limit)
        if not selected:
            return Reading((), boxes, image.size)
        crops = [image.crop(box) for box in selected]
        if reverse:
            crops = [crop.transpose(Image.Transpose.ROTATE_180) for crop in crops]
        lines = [Line(text, score, box) for (text, score), box in zip(self.recognise(crops, 'arabic'), selected)]
        english = []
        for index, line in enumerate(lines):
            text = normal_text(line.text)
            arabic_letters = len(ARABIC.findall(text))
            if arabic_letters >= 4 and line.confidence >= .82:
                continue
            # The bilingual model can already read clear Latin words and
            # amounts. Run the English model only when it can add evidence.
            if line.confidence < .93 or (line.letters < 6 and sum(c.isdigit() for c in text) < 3):
                english.append(index)
        for index, (text, score) in zip(english, self.recognise([crops[index] for index in english], 'english')):
            previous = lines[index]
            alternative = Line(text, score, previous.box)
            # Short, confident noise should not beat a longer readable line.
            quality = min(40, alternative.letters) * alternative.confidence ** 3
            old_quality = min(40, previous.letters) * previous.confidence ** 3
            if quality > old_quality:
                lines[index] = alternative
        if reverse:
            width, height = image.size
            def upright(box):
                left, top, right, bottom = box
                return width-right, height-bottom, width-left, height-top
            lines = sorted((Line(line.text, line.confidence, upright(line.box)) for line in lines),
                           key=lambda line: (line.box[1], line.box[0]))
            boxes = tuple(upright(box) for box in boxes)
        return Reading(tuple(lines), boxes, image.size)
