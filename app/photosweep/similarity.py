"""Small, cached image descriptors and direct visual comparisons."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import zlib

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates, zoom
from scipy.optimize import least_squares
from scipy.signal import fftconvolve
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QImage

VERSION = 'structure-colour-3'
SIDE = 192
COLOUR_SIDE = 24
HEADER = b'PSV2'
INVERSE = (0, 1, 2, 3, 4, 7, 6, 5)
_GRID_EDGES = np.linspace(0, COLOUR_SIDE, 16, dtype=np.float32)
_CELLS = np.arange(COLOUR_SIDE, dtype=np.float32)
_GRID_WEIGHTS = np.maximum(0, np.minimum(_GRID_EDGES[1:, None], _CELLS+1)
                           - np.maximum(_GRID_EDGES[:-1, None], _CELLS)) / (COLOUR_SIDE/15)


def transformed(array, orientation):
    """Identity and the seven other EXIF transforms, in display order."""
    if orientation == 1:
        return np.fliplr(array)
    if orientation == 2:
        return np.rot90(array, 2)
    if orientation == 3:
        return np.flipud(array)
    if orientation == 4:
        return np.swapaxes(array, 0, 1)
    if orientation == 5:
        return np.rot90(array, -1)
    if orientation == 6:
        return np.flipud(np.fliplr(np.swapaxes(array, 0, 1)))
    if orientation == 7:
        return np.rot90(array, 1)
    return array


def _pixels(image, side, grayscale=False):
    target = image.scaled(QSize(side, side), Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    target = target.convertToFormat(QImage.Format.Format_Grayscale8 if grayscale else QImage.Format.Format_RGB888)
    channels = 1 if grayscale else 3
    raw = np.frombuffer(target.constBits(), dtype=np.uint8, count=target.sizeInBytes())
    data = raw.reshape(side, target.bytesPerLine())[:, :side*channels].copy()
    return data.reshape((side, side) if grayscale else (side, side, 3))


def display_rgb(image: QImage) -> QImage:
    """Composite transparency consistently before either comparison stage."""
    if image.hasAlphaChannel():
        from PySide6.QtGui import QPainter, QColor
        background = QImage(image.size(), QImage.Format.Format_RGB32)
        background.fill(QColor('#eff2f7'))
        painter = QPainter(background)
        painter.drawImage(0, 0, image)
        painter.end()
        return background
    return image


def photo_pixels(image: QImage):
    if image.isNull():
        raise ValueError('Image decoder returned no pixels')
    image = display_rgb(image)
    grey = _pixels(image, SIDE, True)
    colour = _pixels(image, COLOUR_SIDE)
    return grey, colour


def fingerprint(image: QImage) -> bytes:
    grey, colour = photo_pixels(image)
    return HEADER + zlib.compress(grey.tobytes() + colour.tobytes(), 3)


def analyse_pixels(image: QImage):
    grey, colour = photo_pixels(image)
    # Reuse the area-resampled colour image. Reading all full-size pixels a
    # second time for the candidate grid was costly on large collections.
    cells = _GRID_WEIGHTS @ colour.transpose(2, 0, 1) @ _GRID_WEIGHTS.T
    blocks = np.rint(cells.transpose(1, 2, 0)).clip(0, 255).astype(np.uint8).tobytes()
    detail = HEADER + zlib.compress(grey.tobytes() + colour.tobytes(), 3)
    return blocks, detail


@dataclass(frozen=True)
class Descriptor:
    grey: np.ndarray
    colour: np.ndarray
    mean: np.ndarray
    variance: np.ndarray
    order_grid: np.ndarray


def unpack(data: bytes) -> bytes:
    if not isinstance(data, bytes) or not data.startswith(HEADER):
        raise ValueError('Visual analysis needs a new scan')
    size = SIDE*SIDE + COLOUR_SIDE*COLOUR_SIDE*3
    decoder = zlib.decompressobj()
    raw = decoder.decompress(data[len(HEADER):], size+1)
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise ValueError('Visual analysis is incomplete; rescan this image')
    return raw


def valid_fingerprint(data):
    try:
        unpack(data)
        return True
    except (ValueError, TypeError, zlib.error):
        return False


def _descriptor(grey, colour):
    mean = gaussian_filter(grey, 1.5, truncate=3.5)
    variance = np.maximum(0, gaussian_filter(grey*grey, 1.5, truncate=3.5)-mean*mean)
    order_grid = grey.reshape(COLOUR_SIDE, SIDE//COLOUR_SIDE, COLOUR_SIDE, SIDE//COLOUR_SIDE).mean(axis=(1, 3))
    return Descriptor(grey, colour, mean, variance, order_grid)


@lru_cache(maxsize=128)
def descriptor(data: bytes) -> Descriptor:
    raw = unpack(data)
    values = np.frombuffer(raw, dtype=np.uint8).astype(np.float64)/255
    grey = values[:SIDE*SIDE].reshape(SIDE, SIDE)
    colour = values[SIDE*SIDE:].reshape(COLOUR_SIDE, COLOUR_SIDE, 3)
    return _descriptor(grey, colour)


def _score(first: Descriptor, second: Descriptor, orientation: int) -> float:
    grey = transformed(first.grey, orientation)
    mean = transformed(first.mean, orientation)
    variance = transformed(first.variance, orientation)
    covariance = gaussian_filter(grey*second.grey, 1.5, truncate=3.5)-mean*second.mean
    c1, c2 = .01**2, .03**2
    local = ((2*mean*second.mean+c1)*(2*covariance+c2)
             / ((mean*mean+second.mean*second.mean+c1)*(variance+second.variance+c2)))
    # Give written/structured areas weight instead of letting a large white
    # margin make two different documents look almost identical.
    weight = np.sqrt(np.maximum(variance, second.variance)) + .002
    structure = float(np.sum(local*weight, dtype=np.float64)/np.sum(weight, dtype=np.float64))
    colour = 1-float(np.mean(np.abs(transformed(first.colour, orientation)-second.colour)))
    return max(0.0, min(100.0, 100*(.95*structure+.05*colour)))


def _upper_bound(first: Descriptor, second: Descriptor, orientation: int) -> float:
    mean = transformed(first.mean, orientation)
    variance = transformed(first.variance, orientation)
    c1, c2 = .01**2, .03**2
    luminance = (2*mean*second.mean+c1)/(mean*mean+second.mean*second.mean+c1)
    # Cauchy-Schwarz bounds covariance without another Gaussian filter.
    contrast = (2*np.sqrt(variance*second.variance)+c2)/(variance+second.variance+c2)
    weight = np.sqrt(np.maximum(variance, second.variance))+.002
    structure = float(np.sum(luminance*contrast*weight)/np.sum(weight))
    colour = 1-float(np.mean(np.abs(transformed(first.colour, orientation)-second.colour)))
    return min(100.0, 100*(.95*structure+.05*colour)+.0001)


@dataclass
class Pair:
    order: tuple
    scores: dict = field(default_factory=dict)
    bounds: dict = field(default_factory=dict)
    result: tuple | None = None


@lru_cache(maxsize=4096)
def _pair(first: bytes, second: bytes, rotated: bool):
    if first == second:
        return Pair((0,), {0:100.0}, result=(100.0,0))
    a, b = descriptor(first), descriptor(second)
    orientations = range(8) if rotated else (0,)
    # The small grid only decides which orientation to try first. The
    # full-size upper bound and score still decide which pairs qualify.
    order = tuple(sorted(orientations, key=lambda n: float(np.mean((transformed(a.order_grid,n)-b.order_grid)**2))))
    # Keep only scalars here. Holding descriptors in this cache would defeat
    # the separate 128-image memory limit.
    return Pair(order)


def _canonical(first, second):
    return (second, first, True) if first > second else (first, second, False)


def clear_comparisons():
    descriptor.cache_clear()
    _pair.cache_clear()
    _cropped.cache_clear()
    _resized_cropped.cache_clear()
    _crop_basis.cache_clear()


def compare(first: bytes, second: bytes, rotated: bool = True) -> tuple[float, int]:
    """Return the best permitted structural score and alignment transform."""
    first, second, reverse = _canonical(first, second)
    pair = _pair(first, second, rotated)
    if pair.result is None:
        a, b = descriptor(first), descriptor(second)
        if not pair.scores:
            initial = pair.order[0]
            pair.scores[initial] = _score(a,b,initial)
        best, orientation = max(((score,n) for n,score in pair.scores.items()), key=lambda item:(item[0],-item[1]))
        for n in pair.order:
            if n in pair.scores:
                continue
            if n not in pair.bounds:
                pair.bounds[n] = _upper_bound(a,b,n)
            if pair.bounds[n] < best:
                continue
            score = pair.scores[n] = _score(a,b,n)
            if score > best or score == best and n < orientation:
                best, orientation = score, n
        pair.result = round(best,4), orientation
    score, orientation = pair.result
    return score, INVERSE[orientation] if reverse else orientation


def qualifies(first: bytes, second: bytes, threshold: float, rotated=True) -> bool:
    """Reject impossible candidates; stop once one orientation qualifies."""
    first, second, _ = _canonical(first,second)
    pair = _pair(first,second,rotated)
    if pair.result is not None:
        return pair.result[0] >= threshold
    a, b = descriptor(first), descriptor(second)
    for n in pair.order:
        if n not in pair.scores:
            if n not in pair.bounds:
                pair.bounds[n] = _upper_bound(a,b,n)
            if pair.bounds[n] < threshold-.0001:
                continue
            pair.scores[n] = _score(a,b,n)
        if round(pair.scores[n],4) >= threshold:
            return True
    return False


def record_similarity(first, second, rotated=True):
    if first.digest and first.digest == second.digest and first.size == second.size:
        return 100.0, 0
    if not first.detail or not second.detail:
        return None, 0
    return compare(first.detail, second.detail, rotated)


def crop_ratios(first, second, turn):
    """Ratios of the smaller image to the larger image in aligned pixels."""
    w1, h1 = first.dimensions[::-1] if turn >= 4 else first.dimensions
    w2, h2 = second.dimensions
    if min(w1, h1, w2, h2) < 64:
        return None
    width, height = min(w1, w2)/max(w1, w2), min(h1, h2)/max(h1, h2)
    if (w1-w2)*(h1-h2) >= 0 and min(width, height) >= .72 and width*height <= .98:
        return width, height
    return None


def _integral(values):
    return np.pad(values, ((1, 0), (1, 0))).cumsum(axis=0).cumsum(axis=1)


def _local_sums(totals, height, width):
    return totals[height:, width:]-totals[:-height, width:]-totals[height:, :-width]+totals[:-height, :-width]


@lru_cache(maxsize=96)
def _crop_basis(data, shrink):
    side = SIDE//shrink
    grey = descriptor(data).grey.reshape(side, shrink, side, shrink).mean(axis=(1, 3))
    return grey, _integral(grey), _integral(grey**2)


def _offset(values, pos):
    if pos == 0 or pos == len(values)-1:
        return float(pos)
    left, middle, right = values[pos-1:pos+2]
    curvature = left+right-2*middle
    return pos+float(np.clip(.5*(left-right)/curvature, -.5, .5)) if curvature < -1e-8 else float(pos)


def _crop_positions(coarse, reduced, width, height, integrals=None):
    patch = zoom(reduced, (height, width), order=1, grid_mode=True, mode='nearest')
    ph, pw = patch.shape
    # Search only positions where the smaller photograph fits entirely.
    patch -= patch.mean()
    energy = float(np.sum(patch**2))
    if energy < ph*pw*.025**2:
        return None
    sums, squared = integrals if integrals is not None else (_integral(coarse), _integral(coarse**2))
    sums = _local_sums(sums, ph, pw)
    variance = np.maximum(0, _local_sums(squared, ph, pw)-sums**2/(ph*pw))
    return fftconvolve(coarse, patch[::-1, ::-1], mode='valid')/np.sqrt(np.maximum(1e-8, variance*energy))


@lru_cache(maxsize=1024)
def _cropped(larger, smaller, turn, width, height):
    parent, child = descriptor(larger), descriptor(smaller)
    colour = transformed(child.colour, turn)
    grey = transformed(child.grey, turn)
    side = SIDE//2
    coarse, integral, squared = _crop_basis(larger, 2)
    reduced = transformed(_crop_basis(smaller, 2)[0], turn)
    correlation = _crop_positions(coarse, reduced, width, height, (integral, squared))
    if correlation is None:
        return 0.0
    y, x = np.unravel_index(correlation.argmax(), correlation.shape)
    if correlation[y, x] < .972:
        return 0.0
    rightmost, lowest = 1-width, 1-height
    left = min(rightmost, _offset(correlation[y], x)/side)
    top = min(lowest, _offset(correlation[:, x], y)/side)

    def aligned(samples, top, left):
        n = samples.shape[0]
        axis = np.arange(n)+.5
        ys, xs = np.meshgrid(top*n+axis*height-.5, left*n+axis*width-.5, indexing='ij')
        return map_coordinates(samples, (ys, xs), order=1, mode='nearest')

    # The fitted window has integer dimensions in the search, but the true
    # region can start between pixels, including along the image edges.
    for step in (.5/side, .18/side):
        options = ((float(t), float(l)) for t in np.unique(np.clip(top+np.array([-step, 0, step]), 0, lowest))
                   for l in np.unique(np.clip(left+np.array([-step, 0, step]), 0, rightmost)))
        top, left = min(options, key=lambda p: np.mean((aligned(coarse, *p)-reduced)**2))
    patch_grey = gaussian_filter(aligned(parent.grey, top, left), 1.1)
    copy_grey = gaussian_filter(grey, 1.1)
    patch_colour = np.stack([aligned(parent.colour[..., channel], top, left)
                             for channel in range(3)], axis=-1)
    if np.mean(np.abs(patch_grey-copy_grey)) > .030 or np.mean(np.abs(patch_colour-colour)) > .055:
        return 0.0
    score = _score(_descriptor(patch_grey, patch_colour), _descriptor(copy_grey, colour), 0)
    return round(min(99.5, score), 4)


def crop_similarity(first, second, turn):
    ratios = crop_ratios(first, second, turn)
    if ratios is None:
        return 0.0
    if first.width*first.height > second.width*second.height:
        return _cropped(first.detail, second.detail, INVERSE[turn], *(ratios[::-1] if turn >= 4 else ratios))
    return _cropped(second.detail, first.detail, turn, *ratios)


@lru_cache(maxsize=512)
def _resized_cropped(larger, smaller, turn):
    # When an export restores the original dimensions, estimate its scale
    # and position on smaller previews before testing the full descriptors.
    side = SIDE//4
    full, integral, squared = _crop_basis(larger, 4)
    crop = _crop_basis(smaller, 4)[0]
    crop = transformed(crop, turn)
    best, initial = .90, None
    for size in range(37, side):
        ratio = size/side
        positions = _crop_positions(full, crop, ratio, ratio, (integral, squared))
        if positions is None:
            continue
        y, x = np.unravel_index(positions.argmax(), positions.shape)
        if positions[y, x] > best:
            best = positions[y, x]
            initial = (ratio, y/(side-size), x/(side-size))
    if initial is None:
        return 0.0
    rows, columns = np.indices(full.shape, dtype=np.float64)+.5

    def residual(parameters):
        ratio, top, left = parameters
        y = top*side*(1-ratio)+rows*ratio-.5
        x = left*side*(1-ratio)+columns*ratio-.5
        return (map_coordinates(full, (y, x), order=1, mode='nearest')-crop).ravel()

    fit = least_squares(residual, initial, bounds=((.76, 0, 0), (.985, 1, 1)),
                        max_nfev=16, ftol=.001)
    if np.mean(np.abs(fit.fun)) > .04:
        return 0.0
    size = round(float(fit.x[0]), 5)
    return _cropped(larger, smaller, turn, size, size)


def resized_crop_similarity(first, second, turns):
    side = SIDE//8
    layouts = []
    for record in (first, second):
        grey = descriptor(record.detail).grey
        mean = grey.reshape(side, 8, side, 8).mean(axis=(1, 3))
        mean -= mean.mean()
        magnitude = np.linalg.norm(mean)
        if magnitude < side*.025:
            return 0.0, 0
        layouts.append(mean/magnitude)
    a, b = layouts
    ranked = sorted(((float(np.sum(transformed(a, turn)*b)), turn) for turn in turns), reverse=True)
    best = 0.0, 0
    for correlation, turn in ranked[:2]:
        if correlation < .58:
            break
        score = max(_resized_cropped(second.detail, first.detail, turn),
                    _resized_cropped(first.detail, second.detail, INVERSE[turn]))
        if score >= 95 and score > best[0]:
            best = score, turn
    return best


def display_percentage(score):
    if score is None or not np.isfinite(score):
        return 'Rescan'
    # Normal decimal rounding; identical file bytes have a separate status.
    return f'{min(100.0, max(0.0, float(score))):.1f}%'
