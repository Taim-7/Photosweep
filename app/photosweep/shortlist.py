"""Compact visual signatures for large, high-threshold searches."""
import numpy as np
from scipy.fft import dctn
from scipy.spatial import cKDTree

from .similarity import SIDE, transformed, unpack


RECOVERY_CORRELATION = .992
COLOUR_RECOVERY_CORRELATION = .987


def project(layout):
    # Average disjoint 3x3 tiles, scaled to form an orthonormal projection.
    return layout.reshape(*layout.shape[:-2], 4, 3, 4, 3).sum(axis=(-3, -1))/3


class PhotoShortlist:
    def __init__(self, buckets, rotated, threshold, control, report, partitions=None):
        self.turns = 8 if rotated else 1
        self.partition_ids = None
        self.partitions = []
        if partitions is not None:
            by_key = {}
            self.partition_ids = np.empty(len(buckets), dtype=np.intp)
            for i, key in enumerate(partitions):
                if i % 1024 == 0:
                    control.check()
                id_, indices = by_key.setdefault(key, (len(by_key), []))
                indices.append(i)
                self.partition_ids[i] = id_
            self.partitions = [np.asarray(indices, dtype=np.intp) for _, indices in by_key.values()]
            if len(self.partitions) == 1:
                self.partition_ids = None
        self.signatures = np.empty((self.turns, len(buckets)), dtype=np.uint64)
        self.weak = np.zeros(len(buckets), dtype=bool)
        self.chroma = np.zeros(len(buckets), dtype=np.int8)
        self.distance = max(12, min(18, 14 + (95 - threshold) // 2))
        self.min_correlation = .65 + (threshold - 90) * .02
        self.count = len(buckets)
        self.layout = np.empty((self.count, 12, 12), dtype=np.float32)
        side = 24
        tile = SIDE // side
        for start in range(0, self.count, 256):
            control.check()
            batch = buckets[start:start+256]
            grids = np.empty((len(batch), side, side), dtype=np.float32)
            for index, bucket in enumerate(batch):
                raw = unpack(bucket.records[0].detail)
                grey = np.frombuffer(raw, dtype=np.uint8, count=SIDE*SIDE)
                colour = np.frombuffer(raw, dtype=np.uint8, offset=SIDE*SIDE).reshape(-1, 3)
                chroma = np.ptp(colour, axis=1)
                if np.count_nonzero(chroma > 5) < .04*len(chroma):
                    self.chroma[start+index] = 1
                elif np.count_nonzero(chroma > 12) >= .12*len(chroma):
                    self.chroma[start+index] = 2
                grids[index] = grey.reshape(side, tile, side, tile).mean(axis=(1, 3))
            end = start + len(batch)
            layout = grids.reshape(len(batch), 12, 2, 12, 2).mean(axis=(2, 4))
            self.weak[start:end] = np.ptp(layout, axis=(1, 2)) < 8
            layout -= layout.mean(axis=(1, 2), keepdims=True)
            lengths = np.linalg.norm(layout.reshape(len(batch), -1), axis=1)
            self.layout[start:end] = layout / np.maximum(lengths[:, None, None], 1)
            # Permute the two spatial axes, keeping the image batch separate.
            grids = grids.transpose(1, 2, 0)
            for turn in range(self.turns):
                oriented = transformed(grids, turn).transpose(2, 0, 1)
                low = dctn(oriented, axes=(1, 2), norm='ortho')[:, :8, :8]
                coefficients = low.reshape(len(batch), 64)
                coefficients[:, 0] = 0
                bits = coefficients > np.median(coefficients, axis=1, keepdims=True)
                self.signatures[turn, start:end] = np.packbits(bits, axis=1).view(np.uint64).ravel()
            report('Indexing photo shapes', end, self.count, batch[-1].records[0].name)

        projected = project(self.layout).reshape(len(buckets), -1)
        energy = np.einsum('ij,ij->i', projected, projected)
        self.smooth = (energy >= .78) & ~self.weak
        self.recovery_indices = np.flatnonzero(self.smooth)
        self.recovery = cKDTree(projected[self.recovery_indices]) if self.recovery_indices.size >= 2 else None
        self.colour_recovery = {}
        if self.recovery is not None:
            for kind in (1, 2):
                ids = np.flatnonzero(self.smooth & (self.chroma == kind))
                if len(ids):
                    self.colour_recovery[kind] = (cKDTree(projected[ids]), ids)

    def candidates(self, index, available, colour_only=None):
        # Different types or sizes need not be visited when the user has
        # disabled cross-type or cross-size matching. This retains all pairs
        # that satisfy the later compatibility checks.
        partition = self.partition_ids[index] if self.partition_ids is not None else None
        if partition is None:
            remaining = np.flatnonzero(available)
        else:
            eligible = self.partitions[partition]
            remaining = eligible[available[eligible]]
        if not remaining.size:
            return remaining
        possible = self.weak[remaining]
        base = self.signatures[0, remaining]
        for turn, code in enumerate(self.signatures[:, index]):
            nearby = np.flatnonzero((np.bitwise_count(base ^ code) <= self.distance) & ~possible)
            if nearby.size:
                reference = transformed(self.layout[index], turn)
                correlation = np.einsum('ijk,jk->i', self.layout[remaining[nearby]], reference)
                possible[nearby[correlation >= self.min_correlation]] = True
        accepted = remaining[possible]
        if not self.smooth[index] or self.recovery is None:
            return accepted
        # Near-identical gradients can have very different hash bits. Use
        # a second indexed route for them, still requiring the normal visual
        # score later. Do not lower the user's similarity setting.
        recovered = []
        radius = (2*(1-RECOVERY_CORRELATION))**.5 + 3e-5
        for turn in range(self.turns):
            reference = transformed(self.layout[index], turn)
            local = np.asarray(self.recovery.query_ball_point(project(reference).ravel(), radius), dtype=np.intp)
            nearby = self.recovery_indices[local]
            nearby = nearby[available[nearby]]
            if partition is not None:
                nearby = nearby[self.partition_ids[nearby] == partition]
            for start in range(0, nearby.size, 512):
                chunk = nearby[start:start+512]
                correlation = np.einsum('ijk,jk->i', self.layout[chunk], reference)
                recovered.append(chunk[correlation >= RECOVERY_CORRELATION])
        accepted = np.union1d(accepted, np.concatenate(recovered)) if recovered else accepted
        if colour_only is None:
            return accepted
        # A colourised or greyscale export can change the hash while keeping
        # nearly the same brightness layout. Search the opposite cohort only.
        # The main scorer still has to pass, and this path requires review.
        other_kind = 3-int(self.chroma[index]) if self.chroma[index] else 0
        alternate = self.colour_recovery.get(other_kind)
        if alternate is None:
            return accepted
        tree, ids = alternate
        radius = (2*(1-COLOUR_RECOVERY_CORRELATION))**.5 + 3e-5
        extra = []
        for turn in range(self.turns):
            reference = transformed(self.layout[index], turn)
            local = np.asarray(tree.query_ball_point(project(reference).ravel(), radius), dtype=np.intp)
            nearby = ids[local]
            nearby = nearby[available[nearby]]
            if partition is not None:
                nearby = nearby[self.partition_ids[nearby] == partition]
            for start in range(0, nearby.size, 512):
                chunk = nearby[start:start+512]
                correlation = np.einsum('ijk,jk->i', self.layout[chunk], reference)
                extra.append(chunk[correlation >= COLOUR_RECOVERY_CORRELATION])
        if not extra:
            return accepted
        additions = np.setdiff1d(np.concatenate(extra), accepted)
        colour_only.update(additions)
        return np.union1d(accepted, additions)
