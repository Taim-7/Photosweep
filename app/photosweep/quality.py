"""Conservative clues for suggesting the file to retain."""
import re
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
