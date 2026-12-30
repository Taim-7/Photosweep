from __future__ import annotations

import csv
from collections import Counter
import errno
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import uuid

from .cache import Cache
from .domain import Record, Source, DuplicateGroup, Control, Cancelled, within, norm, human_size, has_link_component, in_recovery
from .matching import stable_hash


def raw_hash(path: Path, control: Control) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        while data := stream.read(1024*1024):
            control.check()
            h.update(data)
    return h.hexdigest()


def folder_hash(path: Path, control: Control) -> str:
    values = []
    for child in sorted(path.iterdir(), key=str):
        control.check()
        if has_link_component(child):
            raise ValueError('Folder contains a symbolic link or junction')
        values.append(folder_hash(child, control) if child.is_dir() else raw_hash(child, control))
    return hashlib.sha256(''.join(values).encode('ascii')).hexdigest()


def names_digest(files, directories) -> str:
    inventory = {'files': sorted(files), 'directories': sorted(directories)}
    return hashlib.sha256(json.dumps(inventory, ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def folder_layout(path: Path, control: Control) -> str:
    """Check relative names and item types independently of content matching."""
    if has_link_component(path) or not path.is_dir():
        raise ValueError('The folder is missing or became a link')
    files, directories = [], []
    def walk_error(exc):
        raise exc
    for directory, subdirs, filenames in os.walk(path, followlinks=False, onerror=walk_error):
        control.check()
        parent = Path(directory)
        directories.append(str(parent.relative_to(path)))
        for name in subdirs+filenames:
            control.check()
            child = parent/name
            if child.is_symlink() or (hasattr(child, 'is_junction') and child.is_junction()):
                raise ValueError('Folder contains a symbolic link or junction')
        files.extend(str((parent/name).relative_to(path)) for name in filenames)
    return names_digest(files, directories)


def record_layout(record: Record, control: Control) -> str:
    if not record.is_folder:
        return ''
    if record.folder_dirs:
        return names_digest((name for name, _ in record.folder_files), record.folder_dirs)
    # Earlier catalogues did not record directory names. Read that inventory
    # before a new action so its copies and future undo can still be checked.
    return folder_layout(Path(record.path), control)


def validate(record: Record, sources: list[Source], control: Control | None = None):
    if in_recovery(record.path):
        raise ValueError('This item belongs to PhotoSweep recovery. Use Undo to restore it.')
    if record.is_ref or any(s.protected and (within(record.path, s.path) or (record.is_folder and within(s.path, record.path))) for s in sources):
        raise ValueError('This file belongs to a protected folder')
    if not any(within(record.path, s.path) for s in sources):
        raise ValueError('File is outside the scanned folders')
    if has_link_component(Path(record.path)):
        raise ValueError('The file or a parent folder is now a link or junction; rescan it')
    if not record.current(control):
        raise ValueError('File changed or disappeared after scanning; rescan it')


def check_groups(records: list[Record], groups: list[DuplicateGroup], control: Control):
    selected = {r.path for r in records}
    lookup = {r.path: g for g in groups for r in g.members}
    for record in records:
        control.check()
        group = lookup.get(record.path)
        check_record_group(record, group, selected, control)


def check_record_group(record, group, selected, control):
    if not group or record is group.keeper or group.keeper.path in selected:
        raise ValueError(f'Keep one original in every group: {record.name}')
    if in_recovery(group.keeper.path):
        raise ValueError('A recovery copy cannot be the kept original. Rescan the original folders.')
    if not group.keeper.current(control) or has_link_component(Path(group.keeper.path)):
        raise ValueError(f'The kept original changed or disappeared: {group.keeper.path}')
    if group.exact and not record.is_folder:
        if record.size != group.keeper.size or stable_hash(record, control) != stable_hash(group.keeper, control):
            raise ValueError(f'The files no longer match exactly: {record.path}')


def copy_stream(source: Path, destination: Path, control: Control, on_bytes=None):
    if has_link_component(source):
        raise ValueError('The source became a link or junction')
    total = source.stat().st_size
    done = 0
    with source.open('rb') as original, destination.open('xb') as copied:
        while data := original.read(1024*1024):
            control.check()
            copied.write(data)
            done += len(data)
            if on_bytes:
                on_bytes(done, total)
        copied.flush()
        os.fsync(copied.fileno())
    shutil.copystat(source, destination)


def current_digest(record: Record, control: Control) -> str:
    if not record.is_folder:
        return stable_hash(record, control, force=True)
    if not record.current(control):
        raise ValueError('Folder changed after scanning; the source was kept')
    checksum = folder_hash(Path(record.path), control)
    if checksum != record.digest or not record.current(control):
        raise ValueError('Folder contents changed after scanning; the source was kept')
    return checksum


def copy_verified(record: Record, destination: Path, control: Control, on_bytes=None):
    source = Path(record.path)
    if record.is_folder:
        expected_layout = record_layout(record, control)
        def copy_child(src, dst):
            copy_stream(Path(src), Path(dst), control, on_bytes)
            return dst
        shutil.copytree(source, destination, copy_function=copy_child, symlinks=True)
        if folder_hash(destination, control) != record.digest or folder_layout(destination, control) != expected_layout or not record.current(control):
            raise OSError('The copied folder failed verification; the source was kept')
    else:
        copy_stream(source, destination, control, on_bytes)
        if raw_hash(destination, control) != record.digest or not record.current(control):
            raise OSError('The copied file failed verification; the source was kept')


def discard_partial(path: Path | None):
    # Only paths created in this operation's private slot or restore staging
    # name are passed here. User source paths are never passed here.
    if path is None or not os.path.lexists(path):
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def place_new(source: Path, destination: Path):
    """Publish a file without replacing another item at the destination."""
    if os.name == 'nt':
        # Windows os.rename already fails rather than replacing a destination.
        source.rename(destination)
        return
    # Keep the same no-replacement semantics on the Linux test environment.
    # An existence check followed by rename would not be atomic on POSIX.
    import ctypes
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is None:
        raise OSError(errno.ENOTSUP, 'Atomic placement without replacement is unavailable', destination)
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def copy_to_destination(record, destination, control, on_bytes=None, *,
                        published=None, warnings=None):
    """Only delete staging items created by this action, never the final path."""
    staging = Path(tempfile.mkdtemp(prefix='.PhotoSweep_partial_', dir=destination.parent))
    part = staging / record.name
    try:
        copy_verified(record, part, control, on_bytes)
        control.check()
        if has_link_component(destination.parent):
            raise ValueError('The destination became a link or junction; the source was kept')
        place_new(part, destination)
        if published:
            published()
    finally:
        try:
            if not os.path.lexists(part):
                staging.rmdir()
            elif (not has_link_component(Path(record.path)) and record.current()
                  and (not part.is_file() or part.stat().st_size != record.size
                       or raw_hash(Path(record.path), Control()) == record.digest)):
                discard_partial(staging)
            elif warnings is not None:
                warnings.append(f'The source could not be confirmed unchanged. A possible recovery copy was kept at {part}.')
        except OSError as exc:
            if warnings is not None:
                warnings.append(f'The staging copy was left at {part}: {exc}')


def move_verified(record: Record, destination: Path, control: Control, on_bytes=None,
                  before_remove=None, *, published=None, warnings=None) -> list[str]:
    source = Path(record.path)
    if os.path.lexists(destination):
        raise FileExistsError('The destination is occupied; nothing was overwritten')
    control.check()
    if not record.current(control):
        raise OSError('File changed after verification; the source was kept')
    if source.stat().st_dev == destination.parent.stat().st_dev:
        # The destination's parent is newly created for this operation. No
        # existing user file can be overwritten.
        try:
            if before_remove:
                before_remove()
            place_new(source, destination)
            if published:
                published()
            return []
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, 'winerror', None) != 17:
                raise
    if shutil.disk_usage(destination.parent).free < record.size:
        raise OSError('There is not enough free space in the destination; the source was kept')
    copy_to_destination(record, destination, control, on_bytes, published=published, warnings=warnings)
    current_digest(record, control)
    control.check()
    if not record.current(control):
        raise OSError('File changed after copying; the source was kept')
    if before_remove:
        before_remove()
    if record.is_folder:
        cleanup = source.parent / ('PhotoSweep_pending_' + uuid.uuid4().hex)
        source.rename(cleanup)
        try:
            shutil.rmtree(cleanup)
        except OSError as exc:
            return [f'Files were moved and verified. A leftover source copy remains at {cleanup}: {exc}']
    else:
        source.unlink()
    return []


def append_journal(root: Path, entry: dict):
    with (root/'restore-journal.jsonl').open('a', encoding='utf8') as stream:
        stream.write(json.dumps(entry, ensure_ascii=False)+'\n')
        stream.flush()
        os.fsync(stream.fileno())


def update_status(cache: Cache, op_id: int, status: str, warnings: list[str]):
    try:
        cache.db.execute('UPDATE operations SET status=? WHERE id=?', (status, op_id))
        cache.commit()
    except Exception as exc:
        warnings.append(f'The action history could not be updated: {exc}')


def retained_twins(groups, selected_paths):
    # Find per-group byte matches that are not part of this action.
    group_for = {}
    retained = {}
    for group in groups:
        if not any(member.path in selected_paths for member in group.members):
            continue
        for member in group.members:
            if member.path in selected_paths:
                group_for[member.path] = group
            elif member.digest and not member.is_folder and not in_recovery(member.path):
                retained.setdefault((id(group), member.size, member.digest), member)
    return group_for, retained


def exact_selection_count(records, groups):
    group_for, retained = retained_twins(groups, {r.path for r in records})
    return sum(bool(r.digest and not r.is_folder and
                    (id(group_for.get(r.path)), r.size, r.digest) in retained) for r in records)


def apply(records: list[Record], sources: list[Source], directory: Path, action: str,
          destination: Path | None = None, groups: list[DuplicateGroup] | None = None,
          control: Control | None = None, report=None, *, exact_only=False) -> dict:
    control = control or Control()
    report = report or (lambda *args: None)
    if action not in {'quarantine', 'recycle', 'copy'}:
        raise ValueError('Unknown file action')
    if len({norm(r.path) for r in records}) != len(records):
        raise ValueError('A source path was selected more than once')
    selected_folders = {norm(r.path) for r in records if r.is_folder}
    if selected_folders:
        for record in records:
            if any(str(parent) in selected_folders for parent in Path(norm(record.path)).parents):
                raise ValueError('Select a folder or its contents in one action, rather than both. Rescan to refresh folder matches.')
    try:
        for record in records:
            control.check()
            validate(record, sources, control)
        if groups is not None:
            check_groups(records, groups, control)
    except Cancelled:
        return {'successes': [], 'failures': [], 'warnings': [], 'cancelled': True, 'destination': '', 'action': action}
    selected_paths = {r.path for r in records}
    group_for, retained_exact = retained_twins(groups or [], selected_paths)
    remaining_exact = Counter((id(group_for[r.path]), r.size, r.digest) for r in records if r.digest and r.path in group_for)
    if exact_only and any(r.is_folder or not r.digest or
                          (id(group_for.get(r.path)), r.size, r.digest) not in retained_exact for r in records):
        raise ValueError('No identical retained file for part of an exact selection; rescan before trying again')
    if action in {'quarantine', 'copy'}:
        if destination is None or not destination.is_dir():
            raise ValueError('Choose an existing destination folder')
        if in_recovery(destination) or within(destination, directory):
            raise ValueError('Choose a destination outside PhotoSweep’s recovery and catalogue folders')
        if has_link_component(destination):
            raise ValueError('Choose a destination that is not a link or junction')
        if any(s.protected and within(destination, s.path) for s in sources):
            raise ValueError('Choose a destination outside protected folders')
        if any(r.is_folder and within(destination, r.path) for r in records):
            raise ValueError('The destination cannot be inside a selected folder')
        target_device = destination.stat().st_dev
        required = sum(r.size for r in records if action == 'copy' or r.dev != target_device)
        free = shutil.disk_usage(destination).free
        if free < required:
            raise ValueError(f'The destination has {human_size(free)} free; the selected files need {human_size(required)}')
    batch = uuid.uuid4().hex
    batch_root = None
    if destination:
        prefix = 'PhotoSweep_Copy_' if action == 'copy' else 'PhotoSweep_Quarantine_'
        batch_root = destination / (prefix + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + batch[:8])
        batch_root.mkdir()
    cache = Cache(directory)
    successes, failures, warnings = [], [], []
    manifest = []
    freshly_verified_keepers = set()
    cancelled = False
    try:
        for i, record in enumerate(records):
            control.check()
            op_id = None
            target = None
            entry = None
            exact_reference = None
            destination_published = False
            last_exact = False
            if record.digest and record.path in group_for:
                identity = (id(group_for[record.path]), record.size, record.digest)
                remaining_exact[identity] -= 1
                last_exact = remaining_exact[identity] == 0
            report('Moving selected files' if action == 'quarantine' else 'Processing selected files', i, len(records), record.name)
            last_byte_update = [0.0]
            def byte_progress(done, total):
                now = time.monotonic()
                if now-last_byte_update[0] >= .15 or done == total:
                    report('Copying selected files', i, len(records), f'{record.name} · {human_size(done)} / {human_size(total)}')
                    last_byte_update[0] = now
            def published():
                nonlocal destination_published
                destination_published = True

            try:
                validate(record, sources, control)
                if groups is not None:
                    check_record_group(record, group_for.get(record.path), selected_paths, control)
                checksum = current_digest(record, control)
                cache.store_verified_digest(record)
                if groups is not None:
                    group = group_for[record.path]
                    keepers = [group.keeper] if group.exact or group.keeper.digest else []
                    exact_reference = retained_exact.get((id(group), record.size, checksum))
                    if exact_only and (exact_reference is None or has_link_component(Path(exact_reference.path))):
                        raise ValueError('An identical retained file could not be verified; the source was kept')
                    if exact_reference and exact_reference not in keepers:
                        keepers.append(exact_reference)
                    for keeper in keepers:
                        final_reference = last_exact and action != 'copy' and (group.exact or keeper is exact_reference)
                        if keeper.path not in freshly_verified_keepers or final_reference:
                            try:
                                current_digest(keeper, control)
                            except (OSError, ValueError) as exc:
                                raise ValueError(f'A retained original could not be verified: {keeper.path}: {exc}') from exc
                            cache.store_verified_digest(keeper)
                            freshly_verified_keepers.add(keeper.path)
                    if group.exact and checksum != group.keeper.digest:
                        raise ValueError('The kept original and selected copy no longer match')
                target = None
                if batch_root:
                    # Each source gets its own slot, retaining its filename.
                    slot = batch_root / f'{i+1:06d}'
                    slot.mkdir()
                    target = slot / record.name
                layout = record_layout(record, control)
                cursor = cache.db.execute('INSERT INTO operations(kind,source,destination,size,digest,status,item_type,layout_digest) VALUES(?,?,?,?,?,?,?,?)',
                    (action+':'+batch, record.path, str(target) if target else '', record.size, checksum, 'pending', 'folder' if record.is_folder else 'file', layout))
                op_id = cursor.lastrowid
                cache.commit()
                if target:
                    entry = {'source': record.path, 'destination': str(target), 'size': record.size, 'sha256': checksum, 'folder': record.is_folder, 'layout_sha256': layout, 'status': 'pending'}
                    append_journal(batch_root, entry)
                    manifest.append(entry)
                def verify_before_removal():
                    control.check()
                    validate(record, sources, control)
                    if groups is not None:
                        check_record_group(record, group_for[record.path], selected_paths, control)
                    if exact_reference and (not exact_reference.current(control) or has_link_component(Path(exact_reference.path))):
                        raise ValueError(f'The retained exact copy changed or disappeared: {exact_reference.path}')

                verify_before_removal()
                if action == 'recycle':
                    from send2trash import send2trash
                    send2trash(record.path)
                elif action == 'copy':
                    copy_to_destination(record, target, control, None if record.is_folder else byte_progress,
                                        published=published, warnings=warnings)
                else:
                    warnings.extend(move_verified(record, target, control, None if record.is_folder else byte_progress,
                                                  before_remove=verify_before_removal, published=published, warnings=warnings))
                successes.append(record.path)
                update_status(cache, op_id, 'complete', warnings)
                if entry:
                    entry['status'] = 'complete'
                    try:
                        append_journal(batch_root, entry)
                    except OSError as exc:
                        warnings.append(f'The file action finished but its restore note could not be updated: {exc}')
            except Cancelled:
                cancelled = True
                status = 'pending' if destination_published and action == 'quarantine' else 'cancelled'
                if entry:
                    entry['status'] = status
                if op_id is not None:
                    update_status(cache, op_id, status, warnings)
                if destination_published:
                    warnings.append(f'The verified copy was kept at {target}.')
                break
            except Exception as exc:
                failures.append(f'{record.path}: {exc}')
                status = 'pending' if destination_published and action == 'quarantine' else 'failed'
                if entry:
                    entry['status'] = status
                if op_id is not None:
                    update_status(cache, op_id, status, warnings)
                if destination_published:
                    warnings.append(f'The verified copy was kept at {target}.')
    except Cancelled:
        cancelled = True
    finally:
        if batch_root and manifest:
            try:
                temporary = batch_root/'restore-manifest.tmp'
                temporary.write_text(json.dumps({'action': action, 'files': manifest}, ensure_ascii=False, indent=2), encoding='utf8')
                temporary.replace(batch_root/'restore-manifest.json')
            except OSError as exc:
                warnings.append(f'The restore summary could not be written. The action history and journal remain available: {exc}')
        try:
            cache.close()
        except Exception as exc:
            warnings.append(f'The action history could not be closed cleanly: {exc}')
    return {'successes': successes, 'failures': failures, 'warnings': warnings, 'cancelled': cancelled, 'destination': str(batch_root) if batch_root else '', 'action': action}


def file_signature(path: Path):
    stat = path.stat(follow_symlinks=False)
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_dev, stat.st_ino


def check_restore_paths(source, target, signature, control):
    control.check()
    if os.path.lexists(target):
        raise FileExistsError('The original path became occupied; nothing was overwritten')
    if has_link_component(source) or has_link_component(target.parent) or file_signature(source) != signature:
        raise ValueError('The quarantined item or its path changed during restore; it was kept')


def verify_restore_item(path, checksum, item_type, layout, control):
    if has_link_component(path) or not (path.is_file() or path.is_dir()):
        raise ValueError('The file is missing, unreadable or became a link')
    signature = file_signature(path)
    is_folder = path.is_dir()
    if item_type and is_folder != (item_type == 'folder'):
        raise ValueError('The item changed between a file and a folder')
    if layout and (not is_folder or folder_layout(path, control) != layout):
        raise ValueError('The folder names or layout changed')
    actual = folder_hash(path, control) if is_folder else raw_hash(path, control)
    if actual != checksum or file_signature(path) != signature or has_link_component(path):
        raise ValueError('The contents changed; review this item manually')
    return signature


def restore_last(directory: Path, control: Control | None = None, report=None) -> dict:
    control = control or Control()
    report = report or (lambda *args: None)
    cache = Cache(directory)
    successes, failures, warnings = [], [], []
    cancelled = False
    try:
        last = cache.db.execute("SELECT kind FROM operations WHERE kind LIKE 'quarantine:%' AND status IN ('complete','pending') ORDER BY id DESC LIMIT 1").fetchone()
        if not last:
            return {'successes': [], 'failures': [], 'warnings': [], 'cancelled': False, 'action': 'restore'}
        entries = cache.db.execute("SELECT id,source,destination,digest,item_type,layout_digest FROM operations WHERE kind=? AND status IN ('complete','pending') ORDER BY id DESC", last).fetchall()
        for i, (id_, original, moved, checksum, item_type, layout) in enumerate(entries):
            control.check()
            report('Restoring quarantined files', i, len(entries), Path(original).name)
            try:
                source, target = Path(moved), Path(original)
                if os.path.lexists(target):
                    # A previous restore may have moved the file back just
                    # before its completion was written to the history.
                    try:
                        verify_restore_item(target, checksum, item_type, layout, control)
                    except (OSError, ValueError) as exc:
                        raise ValueError('The original path is occupied by a different or unreadable item') from exc
                    if os.path.lexists(source):
                        warnings.append(f'Original verified. An item remains at the quarantine path {source}.')
                    successes.append(original)
                    update_status(cache, id_, 'restored', warnings)
                    continue
                if has_link_component(target.parent):
                    raise ValueError('The original folder became a link')
                signature = verify_restore_item(source, checksum, item_type, layout, control)
                target.parent.mkdir(parents=True, exist_ok=True)
                check_restore_paths(source, target, signature, control)
                if source.stat().st_dev == target.parent.stat().st_dev:
                    place_new(source, target)
                else:
                    reserve = Path(tempfile.mkdtemp(prefix='.PhotoSweep_restore_', dir=target.parent))
                    stage = reserve / target.name
                    try:
                        if source.is_dir():
                            def copy_child(src, dst):
                                copy_stream(Path(src), Path(dst), control)
                                return dst
                            shutil.copytree(source, stage, copy_function=copy_child, symlinks=True)
                            if folder_hash(stage, control) != checksum:
                                raise OSError('The restored folder failed verification; the quarantine copy was kept')
                            if layout and folder_layout(stage, control) != layout:
                                raise OSError('The restored folder layout failed verification; the quarantine copy was kept')
                        else:
                            copy_stream(source, stage, control)
                            if raw_hash(stage, control) != checksum:
                                raise OSError('The restored file failed verification; the quarantine copy was kept')
                        source_checksum = folder_hash(source, control) if source.is_dir() else raw_hash(source, control)
                        if source_checksum != checksum:
                            raise ValueError('The quarantine copy changed during restore; it was kept')
                        if layout and folder_layout(source, control) != layout:
                            raise ValueError('The quarantine folder layout changed during restore; it was kept')
                        check_restore_paths(source, target, signature, control)
                        place_new(stage, target)
                    finally:
                        try:
                            if not os.path.lexists(stage):
                                reserve.rmdir()
                            else:
                                # If the old copy was changed during restore,
                                # keep the staging copy for manual recovery.
                                verify_restore_item(source, checksum, item_type, layout, Control())
                                discard_partial(reserve)
                        except (OSError, ValueError) as exc:
                            warnings.append(f'A restore staging copy remains at {reserve}: {exc}')
                    try:
                        # Do not remove the verified quarantine copy if a
                        # sync/other process has changed either path since
                        # publication. A later undo can recheck both paths.
                        verify_restore_item(target, checksum, item_type, layout, control)
                        if verify_restore_item(source, checksum, item_type, layout, control) != signature:
                            raise ValueError('The quarantine item changed while restoring')
                        discard_partial(source)
                    except (OSError, ValueError) as exc:
                        if os.path.lexists(source):
                            warnings.append(f'The quarantine copy was kept at {source}: {exc}')
                        # Report a verified restore only if the published
                        # file still has the expected contents.
                        verify_restore_item(target, checksum, item_type, layout, control)
                successes.append(original)
                update_status(cache, id_, 'restored', warnings)
            except Cancelled:
                cancelled = True
                break
            except Exception as exc:
                failures.append(f'{original}: {exc}')
    except Cancelled:
        cancelled = True
    finally:
        try:
            cache.close()
        except Exception as exc:
            warnings.append(f'The action history could not be closed cleanly: {exc}')
    return {'successes': successes, 'failures': failures, 'warnings': warnings, 'cancelled': cancelled, 'action': 'restore'}


def export_csv(result, destination: Path):
    group_for = {r.id: (i+1, g) for i, g in enumerate(result.groups) for r in g.members}
    with destination.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['Path', 'Category', 'Classification reason', 'Size bytes', 'Width', 'Height', 'Duplicate group', 'Match method', 'Match score', 'Keeper', 'Protected', 'Read error'])
        for r in result.records:
            i, g = group_for.get(r.id, ('', None))
            row = [r.path, r.kind, r.reason, r.size, r.width, r.height, i, g.method if g else '', g.scores.get(r.id, '') if g else '', bool(g and r is g.keeper), r.is_ref, r.error]
            # Prevent spreadsheet applications interpreting filenames as formulas.
            writer.writerow(["'"+v if isinstance(v, str) and v.startswith(('=', '+', '-', '@')) else v for v in row])
