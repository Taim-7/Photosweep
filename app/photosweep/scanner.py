from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import fnmatch
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import time

from .cache import Cache
from .intake import cross_groups, ensure_separate, narrow_exact
from .classifier import Classifier, IMAGE_READ_ERRORS, version_for
from .domain import Source, Settings, Record, ScanResult, Control, Cancelled, IMAGE_EXTS, AUDIO_EXTS, MODES, image_version, within, norm, has_link_component, in_recovery, recovery_name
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
        self.counts=Counter(); self.times=Counter(); self.stage_at=time.monotonic()

    def progress(self, phase, current=0, total=0, name=''):
        now = time.monotonic()
        if phase != self.last_stage:
            if self.last_stage: self.times[self.last_stage.split(' · ')[0]] += now-self.stage_at
            self.stage_at=now
        if phase != self.last_stage or now - self.last_update > .08 or (total and current == total):
            self.report(phase, current, total, name)
            self.last_update = now
            self.last_stage = phase

    def discover(self, sources: list[Source], settings: Settings):
        records = []
        visited, identities = set(), {}
        patterns = [p.strip().casefold() for p in settings.exclusions.splitlines() if p.strip()]
        protected = {norm(s.path) for s in sources if s.protected}
        images_only = settings.mode in {'picture', 'exif', 'organise'} or (settings.photos_only and settings.mode != 'tags')
        roots = sorted({norm(s.path) for s in sources}, key=len)
        minimal = [p for p in roots if not any(within(p, r) for r in roots if len(r) < len(p))]
        required_roots = set(minimal)
        source_roots = set(roots)
        for r in roots:
            if in_recovery(r) or within(r, self.directory):
                raise ValueError('Choose a photo folder, not PhotoSweep’s recovery or catalogue folder. Use Undo to restore quarantined photos.')
        stack = [(r,r,r in protected) for r in reversed(minimal)]
        skipped_links = 0
        while stack:
            self.control.check()
            directory, owner, protected_here = stack.pop()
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
                        try:
                            path = Path(entry.path)
                            if entry.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
                                skipped_links += 1
                                continue
                            if recovery_name(entry.name):
                                self.counts['skipped_recovery_items']+=1
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                child = norm(entry.path)
                                stack.append((entry.path, child if child in source_roots else owner, protected_here or child in protected))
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
                            record = Record(str(path.absolute()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                                            stat.st_dev, stat.st_ino, owner, protected_here,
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
        self.counts['skipped_links']+=skipped_links
        if skipped_links:
            self.warnings.append(f'Skipped {skipped_links} symbolic links or junctions to avoid scanning the same tree twice.')
        return sorted(records, key=lambda r: r.path.casefold())

    def prepare(self, records, settings, cache, force_images=False, reload_cache=True):
        cached = 0
        pending = []
        need_blocks = settings.mode == 'picture' and settings.threshold < 100
        need_images = force_images or need_blocks or settings.mode in {'exif', 'organise'} or settings.classify or settings.basic_types
        for index, record in enumerate(records, 1):
            self.control.check()
            self.progress('Checking saved analysis', index, len(records), record.name)
            hit = (cache.get(record, self.previous.get(record.path), load_visuals=need_blocks)
                   if reload_cache else record.analysed)
            if reload_cache: self.counts['unchanged_catalogue' if hit else 'changed_catalogue' if record.id else 'new_catalogue']+=1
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
                    self.counts['library_image_reads' if record.is_ref else 'folder_image_reads']+=1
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
        self.counts['sort_eligible'] += len(todo)
        self.counts['sort_model_cached'] += sum(not r.override and not r.error and r.class_version==stamp for r in records)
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
                    self.counts['sort_model_prepared']+=len(batch)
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
                self.counts['sort_model_exact_reused']+=1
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
            self.counts.clear(); self.times.clear(); self.stage_at=time.monotonic()
            if settings.intake:
                new=[x for x in sources if not x.protected]
                if len(new)!=1 or settings.mode not in {'exact','picture'}: raise ValueError('Choose one incoming photo folder.')
                ensure_separate(new[0].path,[x.path for x in sources if x.protected])
                unavailable=[x for x in sources if x.protected and (not Path(x.path).is_dir() or has_link_component(Path(x.path)))]
                self.counts['archive_folders']=len(sources)-1; self.counts['incoming_folders']=1
                self.counts['unavailable_library_folders']=len(unavailable)
                if unavailable:
                    self.warnings.append(f'{len(unavailable)} library folder(s) were unavailable; these results are partial.')
                sources=[x for x in sources if x not in unavailable]
                if not any(x.protected for x in sources): raise ValueError('No saved library folders are connected. Reconnect your library and try again.')
            for source in sources:
                p = Path(source.path)
                if not p.is_dir():
                    raise ValueError(f'Folder is unavailable: {source.path}')
                if has_link_component(p):
                    raise ValueError(f'Choose the original folder rather than a shortcut or junction: {source.path}')
            records = self.discover(sources, settings)
            self.counts['metadata_checks']=len(records)
            if settings.intake:
                known=cache.db.execute('SELECT path FROM files')
                connected={norm(s.path) for s in sources if s.protected}
                # Missing paths never participate; changed paths are analysed under the new signature.
                seen={norm(r.path) for r in records}
                self.counts['missing_since_last_scan']=sum(1 for (p,) in known if norm(p) not in seen and
                    any(within(p,root) for root in connected) and not os.path.lexists(p))
            if settings.intake and (settings.mode=='exact' or settings.threshold==100):
                records=narrow_exact(records,settings,cache,self.control,self.progress,self.counts)
            cached = self.prepare(records, settings, cache)
            prepared = True
            self.control.check()
            eligible = []
            for record in records:
                self.control.check()
                if record.current():
                    if settings.intake or not record.error or settings.mode not in {'picture', 'exif'} or picture_exact:
                        eligible.append(record)
                else:
                    record.error = 'File changed during this scan; rescan it'
                    record.category = 'Needs review'
                    self.warnings.append(f'{record.path}: {record.error}')
            ignored = cache.ignore_rules()
            if settings.intake:
                # The previous comparison is reusable only when the exact same
                # connected libraries, incoming folder, settings, fingerprints,
                # keeper decisions and ignore rules are present. Partial or
                # changed-directory results never inherit old matches.
                can_reuse = settings.mode == 'picture' and not picture_exact and settings.reuse_matches and not self.warnings
                session = cache.reusable_match_session() if can_reuse else None
                reused = None
                if session is not None:
                    self.progress('Checking previous duplicate matches',0,0,'Checking for any changes in the photo collection')
                    match_key = match_signature(eligible,sources,settings,self.control,ignored)
                    reused = cache.reuse_matches(session,match_key,eligible,settings)
                if reused is not None:
                    groups=reused
                    self.counts['reused_intake_groups']=len(groups)
                    self.counts['reused_intake_comparison']=1
                    self.progress('Reusing unchanged duplicate matches',len(groups),len(groups))
                else:
                    try: groups=cross_groups(eligible,settings,self.control,self.progress,self.warnings,ignored,self.counts)
                    finally: clear_comparisons(); bound_features.cache_clear()
                    if can_reuse and not self.warnings:
                        self.progress('Saving duplicate comparison state',0,0)
                        match_key=match_signature(eligible,sources,settings,self.control,ignored)
            elif settings.mode == 'exact':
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
            if settings.basic_types and not settings.classify:
                from .basic_types import suggest_types
                suggest_types(records,cache,self.control,self.progress,self.counts,image_workers(settings.workers))
                if settings.text_types and settings.mode=='organise':
                    from .deep_text import read_unknowns
                    read_unknowns(records,self.models,self.control,self.progress,self.counts,image_workers(settings.workers))
                    if self.counts['ocr_unavailable']:
                        self.warnings.append('Optional text recognition was unavailable. Basic sorting results are retained.')
            if settings.classify or (settings.mode == 'organise' and not settings.basic_types):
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
                now=time.monotonic()
                if self.last_stage: self.times[self.last_stage.split(' · ')[0]]+=now-self.stage_at
                result.diagnostics={'counts':dict(self.counts),'seconds':{k:round(v,3) for k,v in self.times.items()}}
                if completed and not cancelled and not settings.intake:
                    cache.remember_roots([s.path for s in sources])
                if completed and not self.warnings and not cancelled:
                    result.match_signature = match_key
                if completed or (cancelled and records):
                    cache.save_result(result)
            finally:
                cache.close()
        return result
