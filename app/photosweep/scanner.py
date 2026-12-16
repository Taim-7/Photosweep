from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import fnmatch
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import time

from .cache import Cache
from .classifier import Classifier, IMAGE_READ_ERRORS, version_for
from .domain import Source, Settings, Record, ScanResult, Control, Cancelled, IMAGE_EXTS, AUDIO_EXTS, MODES, image_version, within, norm, has_link_component
from .imaging import analyse
from .matching import exact_groups, picture_groups, word_groups, exif_groups
from .similarity import HEADER, clear_comparisons
from .direct_bound import bound_features
from .processing import image_workers


# Revise when a change could affect which duplicate matches are returned.
MATCH_CACHE_VERSION = 3


def match_signature(records, sources, settings, control=None, ignored=None):
    digest = hashlib.sha256(repr((MATCH_CACHE_VERSION, asdict(settings), [asdict(s) for s in sources],
                                  ignored.signature if ignored is not None else ((), ()))).encode('utf8', 'backslashreplace'))
    for i, r in enumerate(records):
        if control is not None and i % 256 == 0:
            control.check()
        key = (r.id, r.path, r.signature, r.is_ref, r.width, r.height, r.image_version,
               r.digest, r.camera, r.exif_time, r.software, r.editing_metadata, r.editing_metadata_version,
               r.user_kept_at, r.view_orientation, r.view_rotation, r.animated, r.error)
        digest.update(repr(key).encode('utf8', 'backslashreplace'))
        for blob in (r.blocks, r.detail):
            digest.update(len(blob or b'').to_bytes(8, 'little'))
            if blob:
                digest.update(blob)
    return digest.hexdigest()


class Scanner:
    def __init__(self, directory: Path, models: Path, control: Control | None = None, report=None, previous=None):
        self.directory, self.models = directory, models
        self.control = control or Control()
        self.report = report or (lambda *args: None)
        self.warnings = []
        self.last_update = 0
        self.last_stage = ''
        self.previous = previous or {}

    def progress(self, phase, current=0, total=0, name=''):
        now = time.monotonic()
        if phase != self.last_stage or now - self.last_update > .08 or (total and current == total):
            self.report(phase, current, total, name)
            self.last_update = now
            self.last_stage = phase

    def discover(self, sources: list[Source], settings: Settings):
        records = []
        visited, identities = set(), {}
        patterns = [p.strip().casefold() for p in settings.exclusions.splitlines() if p.strip()]
        protected = [s.path for s in sources if s.protected]
        images_only = settings.mode in {'picture', 'exif', 'organise'} or (settings.photos_only and settings.mode != 'tags')
        roots = sorted({norm(s.path) for s in sources}, key=len)
        minimal = [p for p in roots if not any(within(p, r) for r in roots if len(r) < len(p))]
        required_roots = set(minimal)
        stack = list(reversed(minimal))
        skipped_links = 0
        while stack:
            self.control.check()
            directory = stack.pop()
            if norm(directory) in visited:
                continue
            visited.add(norm(directory))
            if within(directory, self.directory):
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        self.control.check()
                        if any(fnmatch.fnmatch(entry.name.casefold(), p) or fnmatch.fnmatch(entry.path.casefold(), p) for p in patterns):
                            continue
                        if entry.name.startswith(('PhotoSweep_Quarantine_', '.PhotoSweep_restore_', 'PhotoSweep_pending_')):
                            continue
                        try:
                            path = Path(entry.path)
                            if entry.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
                                skipped_links += 1
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            extension = path.suffix.lower()
                            if images_only and extension not in IMAGE_EXTS:
                                continue
                            if settings.mode == 'tags' and extension not in AUDIO_EXTS:
                                continue
                            # Windows DirEntry.stat() omits file/device identities.
                            # Use the same complete metadata as Record.current().
                            stat = os.stat(entry.path, follow_symlinks=False)
                            if stat.st_size < settings.min_size:
                                continue
                            # Hardlinks share the same allocation; deleting one does
                            # not reclaim its advertised size. Analyse that data once.
                            identity = (stat.st_dev, stat.st_ino)
                            root = max((r for r in roots if within(entry.path, r)), key=len)
                            record = Record(str(path.absolute()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                                            stat.st_dev, stat.st_ino, root, any(within(entry.path, r) for r in protected),
                                            nlink=getattr(stat, 'st_nlink', 0))
                            if stat.st_ino and identity in identities:
                                previous = identities[identity]
                                if record.is_ref and not records[previous].is_ref:
                                    records[previous] = record
                                continue
                            if stat.st_ino:
                                identities[identity] = len(records)
                            records.append(record)
                            self.progress('Listing files', len(records), 0, entry.path)
                        except OSError as exc:
                            self.warnings.append(f'{entry.path}: {exc}')
            except OSError as exc:
                if norm(directory) in required_roots:
                    raise ValueError(f'Folder could not be read: {directory}: {exc}') from exc
                self.warnings.append(f'{directory}: {exc}')
        if skipped_links:
            self.warnings.append(f'Skipped {skipped_links} symbolic links or junctions to avoid scanning the same tree twice.')
        return sorted(records, key=lambda r: r.path.casefold())

    def prepare(self, records, settings, cache, force_images=False, reload_cache=True):
        cached = 0
        pending = []
        need_blocks = settings.mode == 'picture' and settings.threshold < 100
        need_images = force_images or need_blocks or settings.mode in {'exif', 'organise'} or settings.classify
        for index, record in enumerate(records, 1):
            self.control.check()
            self.progress('Checking saved analysis', index, len(records), record.name)
            hit = (cache.get(record, self.previous.get(record.path), load_visuals=need_blocks)
                   if reload_cache else record.analysed)
            if record.suffix not in IMAGE_EXTS:
                record.category = 'Other files'
                record.reason = 'File extension'
                cache.put(record)
                continue
            if not need_images:
                cache.put(record)
                continue
            if hit and record.analysed and record.image_version == image_version(record.suffix) and not record.error and record.thumb and Path(record.thumb).is_file() and (not need_blocks or record.animated or (record.blocks and record.detail and record.detail.startswith(HEADER))):
                cached += 1
            else:
                pending.append(record)
        if not pending:
            cache.commit()
            return cached
        completed = 0
        worker_count = image_workers(settings.workers)
        live_limit = worker_count
        self.progress('Reading photos', 0, len(pending), f'Up to {worker_count} image readers')
        pool = ThreadPoolExecutor(max_workers=worker_count)
        futures = set()
        try:
            iterator = iter(pending)
            exhausted = False
            while futures or not exhausted:
                self.control.check()
                while not exhausted and len(futures) < live_limit:
                    try:
                        record = next(iterator)
                        futures.add(pool.submit(analyse, record, cache.thumbs, need_blocks, settings.rotated, self.control))
                    except StopIteration:
                        exhausted = True
                if not futures:
                    break
                done, futures = wait(futures, timeout=.15, return_when=FIRST_COMPLETED)
                for future in done:
                    record = future.result()
                    cache.put(record)
                    completed += 1
                    if record.error:
                        self.warnings.append(f'{record.path}: {record.error}')
                    if completed % 64 == 0:
                        cache.commit()
                        live_limit = min(worker_count, image_workers(settings.workers))
                    self.progress('Reading photos', completed, len(pending), f'{live_limit} readers · {record.name}')
        finally:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
        for record in records:
            if not record.id:
                cache.put(record)
        cache.commit()
        return cached

    def sort_photos(self, records, settings, cache):
        stamp = version_for(settings.careful)
        todo = [r for r in records if r.suffix in IMAGE_EXTS and not r.error and r.class_version != stamp and not r.override]
        if not todo:
            return
        classifier = None
        def visual_identity(r):
            return r.size, r.digest, r.view_orientation, r.view_rotation
        by_digest = {visual_identity(r): r for r in records
                     if r.digest and r.visual_scores and r.class_version == stamp and not r.error and r.suffix in IMAGE_EXTS}
        fresh, copies = [], []
        for record in todo:
            key = visual_identity(record)
            if record.digest and key in by_digest:
                copies.append((record, by_digest[key]))
            else:
                fresh.append(record)
                if record.digest:
                    by_digest[key] = record
        completed = 0
        workers = image_workers(settings.workers)
        prepare_workers = min(3, max(1, workers // 3))
        threads = max(1, workers - prepare_workers) if workers > 1 else 1

        def predict_batches(items):
            nonlocal completed, classifier
            if not items:
                return
            if classifier is None:
                self.progress('Starting the photo model', 0, 0, 'Checking available processing devices')
                classifier = Classifier(self.models, threads=threads, careful=settings.careful, device=settings.ai_device)
            batch_size = 4 if settings.careful else 12

            def prepare(record):
                self.control.check()
                try:
                    return classifier.prepare_photo(record)
                except IMAGE_READ_ERRORS as exc:
                    return exc

            with ThreadPoolExecutor(max_workers=prepare_workers) as pool:
                def submit(batch):
                    return {record: pool.submit(prepare, record) for record in batch}

                pending = submit(items[:batch_size])
                for offset in range(0, len(items), batch_size):
                    self.control.check()
                    ready = {record: job.result() for record, job in pending.items()}
                    # Only one future batch overlaps inference. Large photos
                    # never accumulate in an unbounded decoding queue.
                    pending = submit(items[offset+batch_size:offset+2*batch_size])
                    batch = list(ready)
                    classifier.predict(batch, ready, self.control)
                    for record in batch:
                        cache.put(record)
                        if not record.class_version and record.reason.startswith('Image classification failed:'):
                            self.warnings.append(f'{record.path}: {record.reason}')
                    completed += len(batch)
                    if (offset + batch_size) % (batch_size * 8) == 0:
                        cache.commit()
                    detail = f'{classifier.model.notice} {batch[-1].name}'.strip()
                    self.progress(f'Sorting photo types · {classifier.backend}', completed, len(todo), detail)
                cache.commit()

        predict_batches(fresh)
        retry = []
        for index, (record, original) in enumerate(copies):
            self.control.check()
            if original.visual_scores:
                Classifier.assign(record, original.visual_scores, stamp, original.category_evidence)
                if record.class_version != stamp:
                    retry.append(record)
                    continue
                cache.put(record)
                completed += 1
                self.progress('Reusing saved photo types', completed, len(todo), record.name)
            else:
                retry.append(record)
            if index % 128 == 127:
                cache.commit()
        predict_batches(retry)
        cache.commit()

    def run(self, sources: list[Source], settings: Settings) -> ScanResult:
        if not isinstance(settings.mode, str) or settings.mode not in MODES:
            raise ValueError('Choose an available scan type')
        self.warnings = []
        self.last_update = 0
        self.last_stage = ''
        start = time.monotonic()
        records, groups = [], []
        match_key = ''
        cached, cancelled, prepared, completed = 0, False, False, False
        cache = Cache(self.directory)
        picture_exact = settings.mode == 'picture' and settings.threshold == 100
        try:
            for source in sources:
                p = Path(source.path)
                if not p.is_dir():
                    raise ValueError(f'Folder is unavailable: {source.path}')
                if has_link_component(p):
                    raise ValueError(f'Choose the original folder rather than a shortcut or junction: {source.path}')
            records = self.discover(sources, settings)
            cached = self.prepare(records, settings, cache)
            prepared = True
            self.control.check()
            eligible = []
            for record in records:
                self.control.check()
                if record.current():
                    if not record.error or settings.mode not in {'picture', 'exif'} or picture_exact:
                        eligible.append(record)
                else:
                    record.error = 'File changed during this scan; rescan it'
                    record.category = 'Needs review'
                    self.warnings.append(f'{record.path}: {record.error}')
            ignored = cache.ignore_rules()
            if settings.mode == 'exact':
                groups = exact_groups(eligible, settings, self.control, self.progress, self.warnings, ignored)
            elif settings.mode == 'picture':
                can_reuse = settings.reuse_matches and not picture_exact and not self.warnings
                previous_matches = cache.reusable_match_session() if can_reuse else None
                reused = None
                if previous_matches is not None:
                    self.progress('Checking previous duplicate matches', 0, 0, 'Checking for any changes in the photo collection')
                    match_key = match_signature(eligible, sources, settings, self.control, ignored)
                    reused = cache.reuse_matches(previous_matches, match_key, eligible, settings)
                if reused is not None:
                    groups = reused
                    self.progress('Reusing unchanged duplicate matches', len(groups), len(groups))
                else:
                    try:
                        groups = picture_groups(eligible, settings, self.control, self.progress, self.warnings, ignored)
                    finally:
                        clear_comparisons()
                        bound_features.cache_clear()
                    if can_reuse and not self.warnings:
                        self.progress('Saving duplicate comparison state', 0, 0)
                        match_key = match_signature(eligible, sources, settings, self.control, ignored)
            elif settings.mode == 'exif':
                groups = exif_groups(eligible, settings, ignored)
            elif settings.mode == 'organise':
                groups = []
            else:
                groups = word_groups(eligible, settings, self.control, self.progress, ignored)
            if groups:
                current_groups = []
                for group in groups:
                    changed = []
                    for record in group.members:
                        self.control.check()
                        if not record.current():
                            changed.append(record)
                    if changed:
                        for record in changed:
                            record.error = 'File changed during this scan; rescan it'
                            self.warnings.append(f'{record.path}: {record.error}')
                    else:
                        current_groups.append(group)
                groups = current_groups
            if not settings.classify and (picture_exact or settings.mode not in {'picture', 'exif', 'organise'}):
                preview_records = list({r.id: r for g in groups for r in g.members if r.suffix in IMAGE_EXTS}.values())
                self.prepare(preview_records, settings, cache, force_images=True, reload_cache=False)
            if settings.classify or settings.mode == 'organise':
                try:
                    self.sort_photos(records, settings, cache)
                except Cancelled:
                    raise
                except Exception as exc:
                    self.warnings.append(f'Photo sorting did not finish: {exc}')
            completed = True
        except Cancelled:
            cancelled = True
        finally:
            try:
                if prepared:
                    for i, record in enumerate(records):
                        if i % 128 == 0:
                            self.progress('Saving catalogue', i, len(records), '')
                        cache.put(record)
                    self.progress('Saving catalogue', len(records), len(records), '')
                else:
                    # An early stop can leave untouched entries in the list.
                    # Keep their saved details and the previous scan session.
                    records = []
                groups.sort(key=lambda g: -sum(r.size for r in g.members[1:] if not r.is_ref))
                result = ScanResult(records, groups, self.warnings, time.monotonic()-start, cached, cancelled, settings, sources)
                if completed and not self.warnings and not cancelled:
                    result.match_signature = match_key
                if completed or (cancelled and records):
                    cache.save_result(result)
            finally:
                cache.close()
        return result
