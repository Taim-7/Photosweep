"""Conservative clues for suggesting the file to retain."""
import re
import warnings
from pathlib import Path

import numpy as np

from .metadata import EDIT_SOFTWARE, NO_EDIT_METADATA
from .similarity import SIDE, descriptor, transformed

EDIT_NAME = re.compile(
    r'(^|[ _().\-])(?:edit(?:ed)?|crop(?:ped)?|filter(?:ed)?|retouch(?:ed)?|enhanc(?:e|ed)|upscal(?:e|ed)'
    r'|modified|adjusted|processed|mono(?:chrome)?|gr[ae]yscale|sepia|b[&-]?w|black[ _-]*(?:and|&)[ _-]*white'
    r'|colou?ri[sz]ed|beautif(?:y|ied)|makeup|facetune|faceapp|airbrush|beautyplus|remini|snapseed|picsart|meitu|b612'
    r'|remaster(?:ed)?|portraitlight|preset|vintage|skin[ _-]?smooth(?:ing)?)'
    r'(?=[ _().\-\d]|$)',
    re.I,
)
COPY_NAME = re.compile(
    r'(^copy(?:[ _.-]|$)|[ _.-](?:copy|duplicate|export(?:ed)?|resized|compressed)(?=[ _().\-\d]|$))',
    re.I,
)


def edit_clue(record):
    if record.editing_metadata and record.editing_metadata != NO_EDIT_METADATA:
        return 2, record.editing_metadata
    if EDIT_SOFTWARE.search(record.software):
        return 2, 'Editing app in software metadata'
    if EDIT_NAME.search(Path(record.path).stem):
        return 1, 'Filename suggests an edited copy'
    return 0, ''


def original_order(record):
    copy_name = bool(COPY_NAME.search(Path(record.path).stem))
    clue, _ = edit_clue(record)
    return (not record.is_ref, -record.user_kept_at, clue == 2, copy_name,
            not bool(record.camera and record.exif_time), not bool(record.camera or record.exif_time),
            clue == 1,
            -record.width*record.height, record.mtime_ns, -record.size)


def original_reason(record):
    if record.is_ref:
        return 'Protected folder'
    if record.user_kept_at:
        return 'Selected by you'
    if record.camera or record.exif_time:
        return 'Camera or capture metadata, resolution and file dates'
    return 'Resolution, modification date and file size'


def named_variant(first, second):
    # Require a matching capture name for iPhone edited exports.
    a, b = Path(first.path).stem.casefold(), Path(second.path).stem.casefold()
    if re.fullmatch(r'img_\d{4,}', a) and b == 'img_e'+a[4:]:
        return first
    if re.fullmatch(r'img_\d{4,}', b) and a == 'img_e'+b[4:]:
        return second
    return None


def _colour_extent(image):
    chroma = np.ptp(image.colour, axis=2)
    almost_grey = np.mean(chroma > .02) < .04
    has_colour = np.mean(chroma > .045) >= .12
    return almost_grey, has_colour


def _tile_mean(pixels):
    # Each tile covers 16×16 pixels of the cached comparison image.
    return pixels.reshape(SIDE//16, 16, SIDE//16, 16).mean(axis=(1, 3))


def _smoothing_evidence(first, second, first_mean, second_mean):
    delta = first-second
    difference = _tile_mean(np.abs(delta))
    if np.mean(difference < .009) < .55:
        return 0
    delta_power = _tile_mean(delta**2)
    first_texture, second_texture = first-first_mean, second-second_mean

    def fit_power(texture, change):
        # Amount of the change explained by a positive multiple of the
        # image's fine detail. This compares smoothing and sharpening fits.
        agreement = np.maximum(0, _tile_mean(texture*change))
        return agreement**2 / (_tile_mean(texture**2) + 1e-10)

    def reduced_detail(soft, sharp_mean, soft_texture, sharp_texture, change):
        soft_detail = _tile_mean(np.abs(soft_texture))
        sharp_detail = _tile_mean(np.abs(sharp_texture))
        close_blurred = _tile_mean(np.abs(soft-sharp_mean)) < .85*difference
        blur_fit, sharpen_fit = fit_power(sharp_texture, change), fit_power(soft_texture, change)
        return np.count_nonzero(close_blurred & (sharp_detail >= .009)
                                & (sharp_detail >= 1.55*soft_detail + .002)
                                & (blur_fit >= .6*delta_power)
                                & (blur_fit-sharpen_fit > .18*delta_power))

    first_loss = reduced_detail(first, second_mean, first_texture, second_texture, -delta)
    second_loss = reduced_detail(second, first_mean, second_texture, first_texture, delta)
    if first_loss >= 3 and first_loss >= 3*(second_loss+1):
        return -1
    if second_loss >= 3 and second_loss >= 3*(first_loss+1):
        return 1
    return 0


def _lost_tones(clipped, retained, retained_mean):
    lost = ((clipped <= .012) | (clipped >= .988)) & (retained > .055) & (retained < .945)
    return np.mean(lost) >= .035 and np.mean(np.abs(retained-retained_mean)[lost]) >= .009


def _clipped_colours(clipped, retained):
    # Look for channels pushed to the limits by a filter. Require a wider
    # range of source tones and a colour change in the same region.
    lost = ((clipped <= .012) | (clipped >= .988)) & (retained > .065) & (retained < .935)
    return np.mean(lost) >= .035 and np.std(retained[lost]) >= .10


def _saturation_increase(source, edited):
    """Test whether the same colours were amplified and clipped by a filter."""
    weights = np.asarray([.299, .587, .114])
    luminance = (source @ weights)[..., None]
    chroma = source-luminance
    target_chroma = edited-(edited @ weights)[..., None]
    power = np.sum(chroma*chroma, axis=2)
    usable = ((power >= .0025) & (np.min(source, axis=2) >= .04)
              & (np.max(source, axis=2) <= .96)
              & (np.min(edited, axis=2) >= .025) & (np.max(edited, axis=2) <= .975))
    if np.count_nonzero(usable) < .20*power.size:
        return False
    ratio = np.sum(chroma*target_chroma, axis=2)[usable] / power[usable]
    gain = float(np.median(ratio))
    if not 1.3 <= gain <= 3.5 or np.mean(np.abs(ratio-gain) <= .18*gain) < .85:
        return False
    unbounded = luminance+gain*chroma
    predicted = np.clip(unbounded, 0, 1)
    if np.quantile(np.abs(predicted-edited), .90) > .05:
        return False
    target_clipped = ((edited <= .012) | (edited >= .988))
    # The fit must specifically predict new clipped channels in several regions.
    newly_clipped = (target_clipped & ((unbounded <= .015) | (unbounded >= .985))
                     & (source >= .065) & (source <= .935))
    regions = newly_clipped.any(axis=2).reshape(4, 6, 4, 6).any(axis=(1, 3))
    return np.mean(newly_clipped) >= .035 and np.count_nonzero(regions) >= 3


def visual_preference(first, second, turn, score):
    """Look for colour or detail loss in an already matched pair."""
    if score < 90 or first.detail == second.detail:
        return None, ''
    width, height = first.dimensions
    if turn >= 4:
        width, height = height, width
    other_width, other_height = second.dimensions
    if min(width, height, other_width, other_height) < 32:
        return None, ''
    aspect_a, aspect_b = width*other_height, height*other_width
    if abs(aspect_a-aspect_b) > .04*max(aspect_a, aspect_b):
        return None, ''
    size_a, size_b = width*height, other_width*other_height
    a, b = descriptor(first.detail), descriptor(second.detail)
    grey_a, colour_a = _colour_extent(a)
    grey_b, colour_b = _colour_extent(b)
    # Colour can be removed, added, or toned. On its own this difference
    # cannot identify the original (for example, colourised old photographs).
    if grey_a != grey_b:
        return None, ''
    if (score < 95 or min(size_a, size_b) < .8*max(size_a, size_b)
            or min(width, height, other_width, other_height) < SIDE
            or first.exif_time and second.exif_time and first.exif_time != second.exif_time):
        return None, ''
    colour_first = transformed(a.colour, turn)
    if colour_a and colour_b:
        increased_a = _saturation_increase(b.colour, colour_first)
        increased_b = _saturation_increase(colour_first, b.colour)
        if increased_a != increased_b:
            return (second if increased_a else first), 'Likely saturation filter with clipped colours'
    clipped_a = _clipped_colours(colour_first, b.colour)
    clipped_b = _clipped_colours(b.colour, colour_first)
    if colour_a and colour_b and clipped_a != clipped_b:
        return (second if clipped_a else first), 'More colour detail before clipping'
    pixels, mean = transformed(a.grey, turn), transformed(a.mean, turn)
    a_lost_tones = _lost_tones(pixels, b.grey, b.mean)
    b_lost_tones = _lost_tones(b.grey, pixels, mean)
    if a_lost_tones != b_lost_tones:
        return (second if a_lost_tones else first), 'More detail in shadows or highlights'
    detail = _smoothing_evidence(pixels, b.grey, mean, b.mean)
    if detail:
        return (first if detail > 0 else second), 'Fine detail retained in a smoothed area'
    return None, ''


# The 192-pixel matching descriptor deliberately ignores much fine detail.
# Inspect full-resolution samples only for close, substantially resized
# variants. Keep this secondary check bounded for large collections.
class ResolutionBudget:
    def __init__(self, pixels=500_000_000, pairs=256):
        self.pixels = pixels
        self.pairs = pairs

    def reserve(self, pixels):
        if pixels > self.pixels or self.pairs <= 0:
            return False
        self.pixels -= pixels
        self.pairs -= 1
        return True


def resized_preference(first, second, turn, score, budget, control):
    """Suggest the smaller source only if larger pixels are reconstructible.

    A close match alone cannot establish provenance. This returns a visual
    suggestion, never confirmation for removal. Smooth, cropped, altered,
    very large or insufficiently textured images are deliberately inconclusive.
    """
    from PIL import Image, ImageOps
    from .domain import Cancelled

    a_size = first.dimensions[::-1] if turn >= 4 else first.dimensions
    b_size = second.dimensions
    a_pixels, b_pixels = a_size[0]*a_size[1], b_size[0]*b_size[1]
    if (score < 95 or min(*a_size, *b_size) < 128
            or min(a_pixels, b_pixels) > .72*max(a_pixels, b_pixels)
            or max(a_pixels, b_pixels) > 16_000_000
            or first.animated or second.animated):
        return None, ''
    if abs(a_size[0]*b_size[1]-a_size[1]*b_size[0]) > .005*max(a_size[0]*b_size[1], a_size[1]*b_size[0]):
        return None, ''
    smaller, larger = (first, second) if a_pixels < b_pixels else (second, first)
    if (edit_clue(smaller)[0] > edit_clue(larger)[0]
            or (larger.camera and larger.exif_time and not (smaller.camera and smaller.exif_time))
            or not first.current() or not second.current()
            or not budget.reserve(a_pixels + b_pixels)):
        return None, ''
    transforms = (None, Image.Transpose.FLIP_LEFT_RIGHT, Image.Transpose.ROTATE_180,
                  Image.Transpose.FLIP_TOP_BOTTOM, Image.Transpose.TRANSPOSE,
                  Image.Transpose.ROTATE_270, Image.Transpose.TRANSVERSE,
                  Image.Transpose.ROTATE_90)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(first.path) as aa, Image.open(second.path) as bb:
                # Do not transform alpha or high-bit-depth data into a misleading match.
                if any(im.mode not in {'RGB', 'L'} or getattr(im, 'is_animated', False)
                       or im.width*im.height > 16_000_000 for im in (aa, bb)):
                    return None, ''
                a = ImageOps.exif_transpose(aa).convert('RGB')
                b = ImageOps.exif_transpose(bb).convert('RGB')
                if transforms[turn] is not None:
                    a = a.transpose(transforms[turn])
                if a.size != a_size or b.size != b_size:
                    return None, ''
                small, large = (a, b) if smaller is first else (b, a)
                lw, lh = large.size
                sw, sh = small.size
                # Compare reconstruction in the large image's native coordinate
                # system. Resizing via box retains exact sampling phase and avoids
                # materialising four large interpolations.
                side = min(160, lw//5, lh//5)
                if side < 48:
                    return None, ''
                kernels = (Image.Resampling.NEAREST, Image.Resampling.BILINEAR,
                           Image.Resampling.BICUBIC, Image.Resampling.LANCZOS)
                tile_errors = [[] for _ in kernels]
                working = [True]*len(kernels)
                lossy = aa.format in {'JPEG', 'WEBP'} or bb.format in {'JPEG', 'WEBP'}
                mean_limit, tail_limit = (1.8, 6.0) if lossy else (.55, 2.0)
                informative = 0
                for fy in (.16, .39, .62, .84):
                    for fx in (.13, .38, .63, .87):
                        control.check()
                        x = max(0, min(lw-side, round(lw*fx-side/2)))
                        y = max(0, min(lh-side, round(lh*fy-side/2)))
                        observed = np.asarray(large.crop((x, y, x+side, y+side)), dtype=np.float32)
                        luma = observed @ np.array([.299, .587, .114], dtype=np.float32)
                        gradient = np.concatenate((np.abs(np.diff(luma, axis=0)).ravel(),
                                                   np.abs(np.diff(luma, axis=1)).ravel()))
                        # Smooth images or tiles don't provide compelling evidence.
                        useful = np.mean(gradient) >= 2.5 and np.quantile(gradient, .90) >= 7
                        informative += int(useful)
                        box = (x*sw/lw, y*sh/lh, (x+side)*sw/lw, (y+side)*sh/lh)
                        for index, (errors, kernel) in enumerate(zip(tile_errors, kernels)):
                            if not working[index]:
                                continue
                            reconstruction = np.asarray(small.resize((side, side), kernel, box=box),
                                                        dtype=np.float32)
                            error = np.abs(observed-reconstruction)
                            mean = float(error.mean())
                            tail = float(np.quantile(error, .95)) if useful else 0.
                            if mean > 2*mean_limit or (useful and tail > tail_limit):
                                working[index] = False
                            else:
                                errors.append((mean, tail, useful))
                        if not any(working):
                            return None, ''
                if informative < 5 or not first.current() or not second.current():
                    return None, ''
                # Compression allows a little residual; reject coherent lost texture
                # or scene changes instead of interpreting them as enlargement.
                for active, errors in zip(working, tile_errors):
                    if not active:
                        continue
                    selected = [(mean, tail) for mean, tail, useful in errors if useful]
                    if (np.mean([v[0] for v in selected]) <= mean_limit
                            and max(mean for mean, _, _ in errors) <= 2*mean_limit
                            and max(tail for _, tail in selected) <= tail_limit):
                        return smaller, 'Larger copy closely reconstructs from this smaller image; compare originals'
    except Cancelled:
        raise
    except (OSError, ValueError, TypeError, OverflowError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        pass
    return None, ''
