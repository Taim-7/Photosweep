from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import sys
import numpy as np
from scipy.spatial import cKDTree

from .domain import Control, Record, Settings, DuplicateGroup, prioritise
from .ignored import IgnoreRules
from .imaging import read_cached_editing_metadata
from .metadata import capture_time
from .quality import ResolutionBudget, resized_preference, edit_clue, named_variant, original_order, visual_preference
from .similarity import crop_ratios, crop_similarity, record_similarity, resized_crop_similarity, transformed, qualifies
from .shortlist import PhotoShortlist
from .direct_bound import reject as reject_direct

VENDOR = Path(__file__).resolve().parent.parent / 'vendor' / 'dupeguru'
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))
from core import engine
from core.scanner import Scanner as GuruScanner

SAMPLE_LIMIT = 196608
SHORTLIST_MIN = 2048
DENSE_BOUND_MIN = 8192


def stable_hash(record: Record, control: Control, sample=False, force=False) -> str:
    existing = record.sample if sample else record.digest
    if existing and not force:
        if not record.current():
            raise OSError('File changed since the scan started')
        return existing
    if not record.current():
        raise OSError('File changed since the scan started')
    digest = hashlib.sha256()
    with open(record.path, 'rb') as stream:
        if sample and record.size > SAMPLE_LIMIT:
            for offset in [0, max(0, record.size//2 - 32768), max(0, record.size - 65536)]:
                control.check()
                stream.seek(offset)
                digest.update(stream.read(65536))
        else:
            while block := stream.read(1024*1024):
                control.check()
                digest.update(block)
    if not record.current():
        raise OSError('File changed while hashing')
    value = digest.hexdigest()
    if force and existing and value != existing:
        raise OSError('File contents changed after the scan; the source was kept')
    if sample:
        # Small files were read in full, so this is already their complete
        # SHA-256. Do not reopen them during the verification phase.
        if record.size <= SAMPLE_LIMIT:
            if record.digest and record.digest != value:
                raise OSError('File contents changed after the scan; the source was kept')
            record.digest = value
        record.sample = value
    else:
        record.digest = value
    return value


def rank(records):
    ordered = sorted(records, key=lambda r: (*original_order(r), r.path.casefold()))
    if not ordered:
        return ordered
    reference = ordered[0]
    for other in ordered[1:]:
        if original_order(other) != original_order(reference):
            break
        # Use dupeGuru's own copy-name and directory-depth tie breaker.
        class FileView:
            def __init__(self, record):
                self.path = Path(record.path)
                self.name = record.name
        if GuruScanner._tie_breaker(FileView(reference), FileView(other)):
            reference = other
    ordered.remove(reference)
    ordered.insert(0, reference)
    return ordered


def exact_groups(records, settings, control, report, warnings, ignored=None):
    ignored = ignored or IgnoreRules()
    sizes = defaultdict(list)
    for record in records:
        sizes[(record.size, '' if settings.mixed else record.suffix)].append(record)
    candidates = [r for group in sizes.values() if len(group) > 1 and any(not r.is_ref for r in group) for r in group]
    samples = defaultdict(list)
    for i, record in enumerate(candidates):
        control.check()
        report('Checking file samples', i, len(candidates), record.name)
        try:
            samples[(record.size, '' if settings.mixed else record.suffix, stable_hash(record, control, True))].append(record)
        except OSError as exc:
            warnings.append(f'{record.path}: {exc}')
    full = defaultdict(list)
    todo = [r for group in samples.values() if len(group) > 1 and any(not r.is_ref for r in group) for r in group]
    for i, record in enumerate(todo):
        control.check()
        report('Verifying full file contents', i, len(todo), record.name)
        try:
            full[(record.size, '' if settings.mixed else record.suffix, stable_hash(record, control))].append(record)
        except OSError as exc:
            warnings.append(f'{record.path}: {exc}')
    groups = []
    for candidates in full.values():
        for members in ignored.partition(rank(candidates), control):
            if len(members) > 1 and any(not r.is_ref for r in members):
                members = rank(members)
                groups.append(DuplicateGroup(members, {r.id: 100 for r in members}, 'Exact contents', True))
    return groups


def block_score(first: np.ndarray, second: np.ndarray, threshold: int) -> int:
    delta = np.abs(first.astype(np.int16) - second.astype(np.int16)).reshape(225, 3).sum(axis=1, dtype=np.int32)
    sums = np.cumsum(delta)
    limit = 100 - threshold
    if np.any(sums[2:] > limit * np.arange(3, 226)):
        return threshold - 1
    value = int(sums[-1]) // 225
    if value == 0 and sums[-1]:
        value = 1
    return max(0, 100 - value)


def candidate_features(blocks):
    """Use all pixels in three equal bands, rather than three corner cells."""
    return blocks.reshape(3, 75, 3).mean(axis=1).reshape(-1)


def candidate_distance(first, second):
    return float(np.abs(first.astype(np.int16)-second.astype(np.int16)).sum(dtype=np.int32))/225


def luminance_blocks(blocks):
    raw = np.asarray(blocks, dtype=np.float32).reshape(225, 3)
    grey = raw @ np.asarray([.299, .587, .114], dtype=np.float32)
    return np.rint(np.clip(grey*(128/max(16, float(grey.mean()))), 0, 255)).astype(np.uint8)


def luminance_features(blocks):
    return blocks.reshape(9, 25).mean(axis=1)


def crop_search(settings):
    return settings.careful and settings.scaled and 90 <= settings.threshold < 100


def find_crop(first, second, settings):
    turns = range(8) if settings.rotated else (0,)
    score, turn = max(((crop_similarity(first, second, turn), turn) for turn in turns), key=lambda p:p[0])
    if score < settings.threshold and settings.wider_search and min(first.dimensions) >= 64:
        eligible = [n for n in turns if (first.dimensions[::-1] if n >= 4 else first.dimensions) == second.dimensions]
        if eligible:
            return max((score, turn), resized_crop_similarity(first, second, eligible))
    return score, turn


def picture_score(first, second, settings):
    score, turn = record_similarity(first, second, settings.rotated)
    if score is not None and score < settings.threshold and crop_search(settings):
        cropped, crop_turn = find_crop(first, second, settings)
        if cropped >= settings.threshold:
            return cropped, crop_turn, True
    return score, turn, False


def coarse_filter(candidates, colours, greys, transforms, grey_transforms, limit, control):
    """Apply the same grid thresholds in batches when a search is crowded."""
    survivors = []
    for start in range(0, len(candidates), 1024):
        control.check()
        remaining = candidates[start:start+1024]
        for pool, grids in ((colours, transforms), (greys, grey_transforms)):
            for grid in grids:
                if not remaining.size:
                    break
                distances = np.abs(pool[remaining].astype(np.int16)-grid).reshape(len(remaining), -1)
                passed = distances.sum(axis=1, dtype=np.int32) <= 225*limit
                survivors.extend(remaining[passed])
                remaining = remaining[~passed]
    return sorted(survivors)


def refresh_group_scores(group: DuplicateGroup, settings: Settings):
    """Recheck the current keeper and return visual copies below the threshold."""
    keeper = group.keeper
    scores = {keeper.id: 100}
    removed = []
    if group.exact or group.method in {'EXIF capture time', 'Folder contents'}:
        scores.update((record.id, 100) for record in group.members[1:])
    elif group.method == 'Similar photos':
        matched = [keeper]
        group.crop_review = False
        for record in group.members[1:]:
            score, _, cropped = picture_score(record, keeper, settings)
            if score is not None and score >= settings.threshold:
                matched.append(record)
                scores[record.id] = score
                group.crop_review = group.crop_review or cropped
            else:
                removed.append(record)
        group.members[:] = matched
    elif group.method in {'Filename', 'Music tags'}:
        flags = []
        if settings.word_weighting:
            flags.append(engine.WEIGHT_WORDS)
        if settings.similar_words:
            flags.append(engine.MATCH_SIMILAR_WORDS)
        if settings.mode == 'fields_no_order':
            flags.append(engine.NO_FIELD_ORDER)

        def words(record):
            if group.method == 'Music tags':
                return record.words
            return engine.getfields(Path(record.name).stem) if settings.mode.startswith('fields') else engine.getwords(Path(record.name).stem)

        first = words(keeper)
        for record in group.members[1:]:
            second = words(record)
            if first and second:
                scores[record.id] = engine.compare(first, second, flags)
    else:
        scores.update((r.id, group.scores[r.id]) for r in group.members[1:] if r.id in group.scores)
    group.scores = scores
    group.invalidate()
    return removed


def choose_photo_keeper(group, settings, control, resolution_budget=None):
    """Compare edit clues across variants of a close match."""
    resolution_budget = resolution_budget if resolution_budget is not None else ResolutionBudget()
    initial = group.keeper
    if group.exact:
        return []
    if initial.is_ref or initial.user_kept_at:
        group.keeper_reason = 'Protected folder' if initial.is_ref else 'Selected by you'
        # A keeper choice does not confirm every edit that appears later.
        group.keeper_review = True
        return []
    unique = {}
    for record in group.members:
        control.check()
        # Exact clones need only one vote, even if their filenames differ.
        identity = (record.size, record.digest) if record.digest else (record.detail, record.dimensions, record.size)
        unique.setdefault(identity, record)
    variants = list(unique.values())[:8]
    wins = defaultdict(int)
    losses = defaultdict(int)
    confirmed_wins = defaultdict(int)
    rejected = set()
    reasons = {}
    capture_conflict = False
    edited = {record: edit_clue(record)[0] for record in variants}
    for index, first in enumerate(variants):
        for second in variants[index+1:]:
            control.check()
            score, turn, cropped = picture_score(first, second, settings)
            if score is None or score < settings.threshold:
                rejected.update((first, second))
                continue
            visual, visual_reason = (None, '') if cropped else visual_preference(first, second, turn, score)
            first_date, second_date = capture_time(first.exif_time), capture_time(second.exif_time)
            conflicting_capture = bool(first_date and second_date and first_date != second_date
                                       or first.camera and second.camera and first.camera != second.camera)
            if conflicting_capture:
                capture_conflict = True
                continue
            if not cropped and visual is None and settings.careful:
                visual, visual_reason = resized_preference(first, second, turn, score, resolution_budget, control)
            source = named_variant(first, second)
            same_capture = bool(first_date and second_date and first_date == second_date)
            source_confirmed = source is not None and same_capture
            source_reason = ('Matching filename and capture time for the iPhone export' if source_confirmed
                             else 'Filename suggests an iPhone edit; compare originals')
            if source is None and edited[first] != edited[second] and max(edited[first], edited[second]) == 2:
                source = first if edited[first] < edited[second] else second
                source_confirmed = bool(source.camera and capture_time(source.exif_time))
                source_reason = 'Editing metadata on another copy'
            # Visual differences describe a transformation, not its history.
            # They can help order a review, but cannot authorise bulk marking.
            winner, reason = (source, source_reason) if source else (visual, visual_reason)
            pair_confirmed = source_confirmed and (visual is None or visual is source)
            if winner:
                loser = second if winner is first else first
                wins[winner] += 1
                losses[loser] += 1
                if pair_confirmed:
                    confirmed_wins[winner] += 1
                reasons.setdefault(winner, reason)
    # Keep direct matches to every variant and cap the work on large groups.
    eligible = [record for record in variants if record not in rejected] if len(unique) <= 8 else [initial]
    keeper = max(eligible or [initial], key=lambda record: (wins[record]-losses[record], wins[record]))
    group.keeper_review = len(unique) <= 1 or confirmed_wins[keeper] != len(unique)-1 or bool(losses[keeper])
    group.keeper_reason = reasons.get(keeper, 'Capture details differ; compare originals'
                                      if capture_conflict else 'Original could not be confirmed')
    if keeper is initial:
        return []
    group.members.remove(keeper)
    group.members.insert(0, keeper)
    return refresh_group_scores(group, settings)


@dataclass(eq=False)
class Bucket:
    records: list[Record]
    blocks: np.ndarray
    is_ref: bool

    def __hash__(self):
        # Preserve dupeGuru's orphan-match ordering when a node represents a
        # single file. Its grouping code iterates sets of match pairs.
        return hash(self.records[0])


def picture_members(values, matches, ignored, control):
    # Grids shared by ignored files still use one search node. Keep separate
    # file slots so that two different new matches can each retain an old
    # original, without expanding a large ignored set into all pair edges.
    limited = {}
    for bucket in values:
        if ignored.active and ignored.profile(bucket.records[0])[1]:
            ordered = rank(bucket.records)
            limited[bucket] = {True: deque(r for r in ordered if r.is_ref),
                               False: deque(r for r in ordered if not r.is_ref)}
    available = set(values)
    results = []
    while available:
        control.check()
        matches = [m for m in matches if m.first in available and m.second in available
                   and not (m.first.is_ref and m.second.is_ref)]
        groups = [list(group) for group in engine.get_groups(matches)]
        used = {bucket for group in groups for bucket in group}
        groups.extend([[bucket] for bucket in values if bucket in available and bucket not in used
                       and bucket not in limited and len(bucket.records) > 1 and not bucket.is_ref])
        progressed = False
        for group in groups:
            control.check()
            choices = {}
            for bucket in group:
                if bucket in limited:
                    slots = limited[bucket]
                    choices[bucket] = [slots[True][0] if slots[True] else slots[False][0]]
                else:
                    choices[bucket] = bucket.records
            if all(record.is_ref for records in choices.values() for record in records):
                replacement = next((bucket for bucket in group if bucket in limited and limited[bucket][False]), None)
                if replacement is None:
                    continue
                choices[replacement] = [limited[replacement][False][0]]
            members = [record for records in choices.values() for record in records]
            if len(members) < 2:
                continue
            results.append(members)
            progressed = True
            for bucket, records in choices.items():
                if bucket in limited:
                    slots = limited[bucket]
                    slots[records[0].is_ref].popleft()
                    bucket.is_ref = not slots[False]
                    if not slots[True] and not slots[False]:
                        available.remove(bucket)
                else:
                    available.remove(bucket)
        if not progressed:
            break
        if not any(bucket in available for bucket in limited):
            break
    return results


def picture_groups(records, settings, control, report, warnings, ignored=None):
    ignored = ignored or IgnoreRules()
    if all(record.is_ref for record in records):
        return []
    if settings.threshold == 100:
        return exact_groups(records, settings, control, report, warnings, ignored)
    buckets = {}
    for record in records:
        if not record.blocks or not record.detail or record.animated or record.error:
            continue
        signature = (record.blocks, record.detail,
                     record.dimensions if not settings.scaled else None,
                     record.suffix if not settings.mixed else None, ignored.profile(record))
        if signature not in buckets:
            raw = np.frombuffer(record.blocks, dtype=np.uint8).reshape(225, 3)
            # Candidate search tolerates mild exposure changes. The final
            # percentage still uses the actual, unnormalised image data.
            blocks = np.rint(np.clip(raw.astype(np.float32)*(128/max(16, float(raw.mean()))), 0, 255)).astype(np.uint8)
            buckets[signature] = Bucket([], blocks, True)
        bucket = buckets[signature]
        bucket.records.append(record)
        bucket.is_ref = bucket.is_ref and record.is_ref
    values = list(buckets.values())
    if not values:
        return exact_groups(records, settings, control, report, warnings, ignored)
    editable = np.asarray([not bucket.is_ref for bucket in values])
    # Colour grids are a cheap candidate index. The displayed percentage and
    # final membership use structure and colour, compared directly to a keeper.
    # A wider colour gate retains modest lighting/compression changes.
    candidate_threshold = min(70 if settings.careful else 85, settings.threshold)
    # A high-threshold scan often uses the shortlist for every photo.
    # Build the broader indexes only if a query needs them.
    tree = luminance_tree = None
    luminance = [luminance_blocks(np.frombuffer(b.records[0].blocks, dtype=np.uint8)) for b in values] if settings.careful else []
    shortlist = None
    if len(values) >= SHORTLIST_MIN and settings.threshold >= 90 and not settings.wider_search:
        def compatibility(bucket):
            first = bucket.records[0]
            dimensions = first.dimensions
            if settings.rotated:
                dimensions = tuple(sorted(dimensions))
            return (None if settings.mixed else first.suffix, None if settings.scaled else dimensions)
        partitions = [compatibility(bucket) for bucket in values] if not (settings.mixed and settings.scaled) else None
        shortlist = PhotoShortlist(values, settings.rotated, settings.threshold, control, report, partitions)
    available = np.ones(len(values), dtype=bool)
    colour_pool = grey_pool = None
    matches = []
    stars = []
    colour_review = set()
    priority = {record: n for n, record in enumerate(rank(records))}
    order = range(len(values)) if ignored.active else sorted(range(len(values)), key=lambda n: min(priority[r] for r in values[n].records))
    limit = 100 - candidate_threshold
    turns = range(8) if settings.rotated else (0,)
    check_crops = crop_search(settings)
    for completed, i in enumerate(order):
        control.check()
        if not ignored.active and not available[i]:
            continue
        bucket = values[i]
        star = list(bucket.records)
        report('Comparing photos', completed, len(values), bucket.records[0].name)
        available[i] = False
        colour_only = set()
        if shortlist is not None and not shortlist.weak[i]:
            candidate_ids = shortlist.candidates(i, available & editable if bucket.is_ref else available,
                                                  colour_only if settings.careful else None)
            if not candidate_ids.size:
                if not ignored.active and len(star) > 1:
                    stars.append(star)
                continue
        else:
            candidate_ids = None
        transforms = [transformed(bucket.blocks.reshape(15, 15, 3), n).reshape(225, 3) for n in turns]
        grey_transforms = [transformed(luminance[i].reshape(15, 15), n).reshape(225) for n in turns] if luminance else []
        if candidate_ids is None:
            if tree is None:
                tree = cKDTree(np.asarray([candidate_features(b.blocks) for b in values], dtype=np.float64), leafsize=32)
                if luminance:
                    luminance_tree = cKDTree(np.asarray([luminance_features(b) for b in luminance]), leafsize=32)
            broad_candidates = set()
            for blocks in transforms:
                # Averaging each band gives a lower bound on the full-grid
                # distance, by the triangle inequality.
                broad_candidates.update(tree.query_ball_point(candidate_features(blocks), 3*limit+1e-9, p=1))
            if luminance_tree is not None:
                for grey in grey_transforms:
                    broad_candidates.update(luminance_tree.query_ball_point(luminance_features(grey), 9*limit+1e-9, p=1))
            candidate_ids = np.fromiter(sorted(broad_candidates), dtype=np.intp)
        mask = available[candidate_ids]
        if bucket.is_ref:
            mask &= editable[candidate_ids]
        candidate_ids = candidate_ids[mask]
        dense = candidate_ids.size >= 32
        if dense:
            if colour_pool is None:
                colour_pool = np.asarray([value.blocks for value in values])
                grey_pool = np.asarray(luminance)
            candidate_ids = coarse_filter(candidate_ids, colour_pool, grey_pool, transforms, grey_transforms, limit, control)
        definitely_no_direct = set()
        if shortlist is not None and len(values) >= DENSE_BOUND_MIN and len(candidate_ids) >= 8:
            for start in range(0, len(candidate_ids), 128):
                control.check()
                batch = np.asarray(candidate_ids[start:start+128], dtype=np.intp)
                definitely_no_direct.update(batch[reject_direct(i, batch, values, turns, settings.threshold)])
        for n, j in enumerate(candidate_ids):
            if n % 16 == 0:
                control.check()
            if not available[j]:
                continue
            other = values[j]
            if bucket.is_ref and other.is_ref:
                continue
            a, b = bucket.records[0], other.records[0]
            if ignored.ignored(a, b):
                continue
            if not settings.mixed and a.suffix != b.suffix:
                continue
            if not settings.scaled and a.dimensions != b.dimensions:
                if not settings.rotated or a.dimensions[::-1] != b.dimensions:
                    continue
            if (not dense and not any(candidate_distance(t, other.blocks) <= limit for t in transforms)
                    and not any(float(np.abs(t.astype(np.int16)-luminance[j].astype(np.int16)).mean()) <= limit for t in grey_transforms)):
                continue
            # This upper bound applies only to the whole-image score.
            # A real crop can score higher, so keep the existing crop search.
            accepted = j not in definitely_no_direct and qualifies(a.detail, b.detail, settings.threshold, settings.rotated)
            score = None
            if not accepted and check_crops and (
                    crop_ratios(a, b, 0) or settings.rotated and crop_ratios(a, b, 5)
                    or settings.wider_search and (a.dimensions == b.dimensions
                                                  or settings.rotated and a.dimensions[::-1] == b.dimensions)):
                score, _ = find_crop(a, b, settings)
                accepted = score >= settings.threshold
            if accepted:
                if j in colour_only:
                    colour_review.update(bucket.records)
                    colour_review.update(other.records)
                if ignored.active:
                    if score is None:
                        score, _ = record_similarity(a, b, settings.rotated)
                    matches.append(engine.Match(bucket, other, score))
                else:
                    star.extend(other.records)
                    available[j] = False
            if len(matches) > 2_000_000:
                raise RuntimeError('Too many similar-picture pairs for this scan. Raise the match threshold or scan fewer folders. Cached analysis is kept.')
        if not ignored.active and len(star) > 1:
            stars.append(star)
    results = []
    resolution_budget = ResolutionBudget()
    member_groups = picture_members(values, matches, ignored, control) if ignored.active else stars
    for i, candidates in enumerate(member_groups):
        control.check()
        if len(candidates) < 2 or all(r.is_ref for r in candidates):
            continue
        report('Verifying duplicate groups', i, len(member_groups), candidates[0].name)
        by_size = defaultdict(list)
        for record in candidates:
            by_size[record.size].append(record)
        for equal_size in by_size.values():
            if len(equal_size) > 1:
                for record in equal_size:
                    control.check()
                    try:
                        stable_hash(record, control)
                    except OSError as exc:
                        warnings.append(f'{record.path}: {exc}')
        first = candidates[0]
        if not first.digest or any((r.size, r.digest) != (first.size, first.digest) for r in candidates[1:]):
            for record in candidates:
                control.check()
                read_cached_editing_metadata(record)
        members = rank(candidates)
        # Break chains where A matches B and B matches C but A does not match
        # C. Every displayed copy now meets the threshold against its keeper.
        remaining = members
        while len(remaining) > 1:
            keeper, rest = remaining[0], remaining[1:]
            chosen, remaining = [keeper], []
            scores = {keeper.id: 100.0}
            has_crop = False
            for member in rest:
                control.check()
                compatible = ((settings.mixed or member.suffix == keeper.suffix)
                              and (settings.scaled or member.dimensions == keeper.dimensions
                                   or settings.rotated and member.dimensions[::-1] == keeper.dimensions))
                score, _, cropped = picture_score(member, keeper, settings) if compatible else (None, 0, False)
                permitted = not ignored.active or not any(ignored.ignored(previous, member) for previous in chosen)
                if score is not None and score >= settings.threshold and permitted:
                    chosen.append(member)
                    scores[member.id] = score
                    has_crop = has_crop or cropped
                else:
                    remaining.append(member)
            if len(chosen) > 1 and any(not r.is_ref for r in chosen):
                exact = bool(keeper.digest) and all(r.size == keeper.size and r.digest == keeper.digest for r in chosen)
                group = DuplicateGroup(chosen, scores, 'Similar photos', exact, crop_review=has_crop,
                                       recovered_colour=any(record in colour_review for record in chosen))
                removed = choose_photo_keeper(group, settings, control, resolution_budget)
                if removed:
                    remaining = rank(remaining + removed)
                results.append(group)
    # Animated images have to match as whole files, not just as first frames.
    animated = [r for r in records if r.animated or not r.blocks or not r.detail]
    results.extend(exact_groups(animated, settings, control, report, warnings, ignored))
    return results


class JobAdapter:
    def __init__(self, control, report):
        self.control, self.report = control, report
        self.total, self.value = 1, 0

    def start_subjob(self, *args, **kwargs):
        self.control.check()
        return self

    def start_job(self, count, desc=''):
        self.total, self.value = max(1, count), 0
        self.control.check()

    def set_progress(self, value, desc=''):
        self.value = value
        self.control.check()
        self.report('Comparing names or metadata', value, self.total, desc)

    def add_progress(self, value=1, desc=''):
        self.set_progress(self.value + value, desc)

    def iter_with_progress(self, values, desc='', every=1, count=None):
        self.start_job(count or len(values))
        for i, item in enumerate(values):
            self.control.check()
            if i % every == 0:
                self.set_progress(i)
            yield item


def word_groups(records, settings, control, report, ignored=None):
    ignored = ignored or IgnoreRules()
    if settings.mode == 'tags':
        import mutagen
        for record in records:
            control.check()
            try:
                tags = mutagen.File(record.path, easy=True)
                record.words = [engine.getwords(' '.join(tags.get(t.strip(), []))) for t in settings.tags.split(',')] if tags else []
            except Exception:
                record.words = []
    else:
        for record in records:
            record.words = engine.getfields(Path(record.name).stem) if settings.mode.startswith('fields') else engine.getwords(Path(record.name).stem)
    matches = engine.getmatches(records, min_match_percentage=settings.threshold,
        match_similar_words=settings.similar_words, weight_words=settings.word_weighting,
        no_field_order=settings.mode == 'fields_no_order', j=JobAdapter(control, report))
    matches = [m for m in matches if not (m.first.is_ref and m.second.is_ref) and (settings.mixed or m.first.suffix == m.second.suffix)
               and not ignored.ignored(m.first, m.second)]
    groups = []
    for group in engine.get_groups(matches):
        group.prioritize(lambda r: -r.size)
        members = rank(list(group))
        if len(members) > 1:
            result = DuplicateGroup(members, {}, 'Music tags' if settings.mode == 'tags' else 'Filename', False)
            refresh_group_scores(result, settings)
            groups.append(result)
    return groups


def exif_groups(records, settings, ignored=None):
    ignored = ignored or IgnoreRules()
    timestamps = defaultdict(list)
    for record in records:
        timestamp = capture_time(record.exif_time)
        if timestamp and not record.error:
            timestamps[(timestamp, None if settings.scaled else record.dimensions,
                        None if settings.mixed else record.suffix)].append(record)
    return [DuplicateGroup(rank(v), {r.id: 100 for r in v}, 'EXIF capture time', False)
            for candidates in timestamps.values() for v in ignored.partition(rank(candidates))
            if len(v) > 1 and any(not r.is_ref for r in v)]
