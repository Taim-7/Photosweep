"""Conservative upper bound from tile summaries of the existing score."""
from functools import lru_cache

import numpy as np

from .similarity import SIDE, transformed, descriptor

GRID = 16
NOISE = .03**2
RANGE = .01**2
FLOOR = .002
# Near a cutoff always use the original full-precision comparison.
MARGIN = .02


def tile_mean(values):
    return values.reshape(GRID, SIDE//GRID, GRID, SIDE//GRID).mean(axis=(1, 3))


@lru_cache(maxsize=2048)
def bound_features(data):
    image = descriptor(data)
    contrast = np.sqrt(image.variance)
    std_mean = tile_mean(contrast)
    std_deviation = np.sqrt(np.maximum(0, tile_mean(image.variance)-std_mean*std_mean))
    inverse = 1/(contrast+FLOOR)
    return np.stack((std_mean, std_deviation, tile_mean(inverse), tile_mean(image.mean),
                     tile_mean(image.mean*image.mean*inverse)), axis=2).astype(np.float32)


def upper_score(a, b):
    # Inputs place summary fields first so the remaining axes are vectorised.
    spreads = a[0]+b[0]
    delta = a[0]-b[0]
    # The mean of max(stddev a, stddev b) is no more than their combined
    # average or half this sum plus an RMS bound on the absolute difference.
    upper_weight = np.minimum(spreads, .5*(spreads+np.hypot(delta, a[1]+b[1])))+FLOOR
    inverse_cap = np.minimum(a[2], b[2])
    # Weighted Cauchy-Schwarz: sum(w*d^2/q) >= sum(d)^2/sum(q/w).
    contrast_loss = delta**2/(spreads+NOISE*inverse_cap)
    luma_loss = (a[3]-b[3])**2/(a[4]+b[4]+RANGE*inverse_cap)
    # Their combined loss is at least the greater of the two separately.
    # Dropping all colour loss (i.e. assuming perfect colour) is safe.
    loss = np.sum(np.maximum(contrast_loss, luma_loss), axis=-1, dtype=np.float64)
    return 100-95*loss/np.sum(upper_weight, axis=-1, dtype=np.float64)


def reject(index, candidates, buckets, orientations, threshold):
    a = bound_features(buckets[index].records[0].detail)
    b = np.asarray([bound_features(buckets[j].records[0].detail) for j in candidates])
    active = np.arange(len(candidates))
    data = b.reshape(len(candidates), -1, 5).transpose(2, 0, 1)
    for turn in orientations:
        x = transformed(a, turn).reshape(-1, 5).T[:, None, :]
        passing = upper_score(x, data) >= threshold-MARGIN
        active = active[~passing]
        if not active.size:
            break
        data = data[:, ~passing, :]
    result = np.zeros(len(candidates), dtype=bool)
    result[active] = True
    return result

