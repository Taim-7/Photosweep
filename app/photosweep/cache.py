from __future__ import annotations

import json
import hashlib
import math
from dataclasses import asdict, dataclass, fields, MISSING
from pathlib import Path
import sqlite3

from .domain import within, Record, ScanResult, DuplicateGroup, Settings, Source, Control, image_version, IMAGE_EXTS, KEEPER_VERSION
from .classifier import version_for
from .ignored import IgnoreRules
from .metadata import capture_time
from .similarity import VERSION as SIMILARITY_VERSION, valid_fingerprint

RECORD_NAMES = frozenset(f.name for f in fields(Record))
METADATA_NAMES = tuple(f.name for f in fields(Record) if f.name not in {'id', 'blocks', 'rotations', 'detail'})
METADATA_TYPES = {f.name: type(f.default if f.default is not MISSING else f.default_factory())
                  for f in fields(Record) if f.name in METADATA_NAMES and
                  (f.default is not MISSING or f.default_factory is not MISSING)}
FILE_METADATA = 'COALESCE(m.payload, f.metadata)'
FILE_JOIN = ' FROM files AS f LEFT JOIN file_metadata AS m ON m.file_id = f.id '


@dataclass(slots=True)
class SavedRow:
    signature: tuple
    blobs: tuple | None
    checksum: str
    metadata_hash: bytes
    image_state: tuple


def sqlite_integer(value: int):
    # File IDs on Windows can be wider than SQLite's signed integer range.
    return value if -(1 << 63) <= value < (1 << 63) else 'uint:'+str(value)


def read_integer(value):
    return int(value[5:]) if isinstance(value, str) and value.startswith('uint:') else value


def image_key(data):
    return hashlib.sha256(data).hexdigest() if data else ''


def record_state(record):
    return {'signature': list(record.signature), 'digest': record.digest,
            'blocks': image_key(record.blocks), 'rotations': image_key(record.rotations),
            'detail': image_key(record.detail), 'folder': record.is_folder}


def same_state(record, saved):
    if not isinstance(saved, dict) or not isinstance(saved.get('signature'), list):
        return False
    if list(record.signature) != saved['signature'] or record.is_folder != saved.get('folder', False):
        return False
    if saved.get('digest') and saved['digest'] != record.digest:
        return False
    for field in ['blocks', 'rotations', 'detail']:
        if saved.get(field) and saved[field] != image_key(getattr(record, field)):
            return False
    return True


def visual_checksum(blocks, detail):
    value = hashlib.sha256()
    value.update(blocks or b'')
    value.update(detail or b'')
    return value.hexdigest()


def valid_visual(metadata, blocks, detail):
    if blocks is not None and (not isinstance(blocks, bytes) or len(blocks) != 675):
        return False
    if detail is not None and not valid_fingerprint(detail):
        return False
    expected = metadata.get('_visual_checksum')
    return not expected or expected == visual_checksum(blocks, detail)


def metadata_dict(value):
    try:
        data = json.loads(value)
        return data if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return None


def record_metadata(value):
    data = metadata_dict(value)
    if data is None:
        return None
    if 'root' in data and not isinstance(data['root'], str):
        return None
    for name, expected in METADATA_TYPES.items():
        if name not in data:
            continue
        value = data[name]
        if name == 'reclaimable_bytes':
            valid = value is None or type(value) is int
        elif expected is float:
            valid = type(value) in {int, float} and math.isfinite(value)
        else:
            valid = type(value) is expected
        if not valid:
            return None
    return data


def valid_session(data):
    return (isinstance(data, dict) and isinstance(data.get('records'), list)
            and all(type(i) is int for i in data['records'])
            and isinstance(data.get('groups'), list)
            and isinstance(data.get('states', {}), dict)
            and isinstance(data.get('warnings'), list)
            and all(isinstance(w, str) for w in data['warnings'])
            and type(data.get('elapsed')) in {int, float} and math.isfinite(data['elapsed'])
            and type(data.get('cached')) is int and type(data.get('cancelled')) is bool
            and isinstance(data.get('settings'), dict) and isinstance(data.get('sources'), list)
            and all(isinstance(s, dict) and isinstance(s.get('path'), str)
                    and type(s.get('protected', False)) is bool
                    and set(s) <= {'path', 'protected'} for s in data['sources']))


def valid_group(group):
    if (not isinstance(group, dict) or not isinstance(group.get('method'), str)
            or type(group.get('exact')) is not bool or not isinstance(group.get('keeper_reason', ''), str)
            or type(group.get('keeper_review', False)) is not bool
            or type(group.get('crop_review', False)) is not bool or type(group.get('recovered_colour', False)) is not bool):
        return False
    members, scores = group.get('members'), group.get('scores')
    if not isinstance(members, list) or not all(type(i) is int for i in members) or len(set(members)) != len(members) or not isinstance(scores, dict):
        return False
    return all(isinstance(k, str) and len(k) <= 19 and k.isascii() and k.isdigit()
               and (v is None or type(v) in {int, float} and 0 <= v <= 100)
               for k, v in scores.items())


class Cache:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._saved = {}
        self.directory.mkdir(parents=True, exist_ok=True)
        self.thumbs = self.directory / 'thumbnails'
        self.thumbs.mkdir(exist_ok=True)
        self.db = sqlite3.connect(self.directory / 'catalogue.sqlite3', timeout=30)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, size INTEGER, mtime INTEGER, ctime INTEGER, dev INTEGER, inode INTEGER, metadata TEXT NOT NULL, blocks BLOB, rotations BLOB)')
        if 'detail' not in {row[1] for row in self.db.execute('PRAGMA table_info(files)')}:
            self.db.execute('ALTER TABLE files ADD COLUMN detail BLOB')
        self.db.execute('CREATE TABLE IF NOT EXISTS file_metadata (file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS ignored (a TEXT, b TEXT, PRIMARY KEY(a,b))')
        self.db.execute('CREATE TABLE IF NOT EXISTS ignored_groups (id INTEGER PRIMARY KEY, paths TEXT NOT NULL)')
        self.db.execute("CREATE TABLE IF NOT EXISTS operations (id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, kind TEXT, source TEXT, destination TEXT, size INTEGER, digest TEXT, status TEXT, item_type TEXT NOT NULL DEFAULT '', layout_digest TEXT NOT NULL DEFAULT '')")
        operation_columns = {row[1] for row in self.db.execute('PRAGMA table_info(operations)')}
        for name in ['item_type', 'layout_digest']:
            if name not in operation_columns:
                self.db.execute(f"ALTER TABLE operations ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        # Recover actual previously indexed roots once, including scans older than the last result.
        # Never read private photo bytes to discover folders.
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='library_roots'").fetchone():
            with self.db:
                self.db.execute("CREATE TABLE library_roots (path TEXT PRIMARY KEY)")
                self.db.execute("INSERT OR IGNORE INTO library_roots SELECT json_extract("+FILE_METADATA+", '$.root') "+FILE_JOIN+
                                "WHERE json_valid("+FILE_METADATA+") AND typeof(json_extract("+FILE_METADATA+", '$.root'))='text'")
        self.db.commit()

    def archive_roots(self):
        return [r[0] for r in self.db.execute('SELECT path FROM library_roots ORDER BY path') if r[0]]

    def saved_samples(self, records, control):
        # Fetch only a sample key and its complete stat identity; don't decode JSON
        # into Python records or load visual blobs for 40k non-matching originals.
        lookup={r.path:r for r in records}
        keys=list(lookup)
        for start in range(0,len(keys),400):
            control.check()
            batch=keys[start:start+400]; q=','.join('?' for _ in batch)
            sql=('SELECT f.path,f.size,f.mtime,f.ctime,f.dev,f.inode,CASE WHEN json_valid('+FILE_METADATA+
                 ") THEN json_extract("+FILE_METADATA+",'$.sample') END "+FILE_JOIN+'WHERE f.path IN ('+q+')')
            for path,sz,mt,ct,dev,ino,sample in self.db.execute(sql,batch):
                if (isinstance(sample,str) and len(sample)==64 and all(c in '0123456789abcdef' for c in sample)
                        and lookup[path].signature==tuple(map(read_integer,(sz,mt,ct,dev,ino)))):
                    yield lookup[path],sample

    def remember_roots(self, roots):
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO library_roots VALUES(?)', [(str(p),) for p in roots])

    def get(self, record: Record, previous=None, *, load_visuals=True) -> bool:
        visual_columns = ',blocks,rotations,detail' if load_visuals else ''
        row = self.db.execute(f'SELECT f.id,size,mtime,ctime,dev,inode,{FILE_METADATA}{visual_columns}{FILE_JOIN}WHERE path=?', (record.path,)).fetchone()
        if row is None:
            return False
        record.id = row[0]
        if tuple(read_integer(value) for value in row[1:6]) != record.signature:
            return False
        meta = record_metadata(row[6])
        if meta is None:
            return False
        for key, value in meta.items():
            if key in RECORD_NAMES and key not in {'id', 'path', 'root', 'is_ref', 'words', 'nlink', 'size', 'mtime_ns', 'ctime_ns', 'dev', 'inode'}:
                setattr(record, key, value)
        if previous is not None and previous.signature == record.signature:
            record.user_kept_at = max(record.user_kept_at, previous.user_kept_at)
        metadata_hash = hashlib.sha256(row[6].encode('utf8')).digest()
        image_state = (record.image_version, record.analysed)
        if not load_visuals:
            record.blocks = record.rotations = record.detail = None
            self._saved[record.path] = SavedRow(record.signature, None, meta.get('_visual_checksum', ''),
                                                metadata_hash, image_state)
            return True
        record.blocks, record.rotations, record.detail = row[7:10]
        if not valid_visual(meta, record.blocks, record.detail):
            record.blocks = record.rotations = record.detail = None
            self._saved.pop(record.path, None)
        else:
            # Reopening a large scan need not keep two copies of each immutable
            # fingerprint while the old results are still on screen.
            if previous is not None and previous.signature == record.signature:
                for name in ('blocks', 'rotations', 'detail'):
                    old = getattr(previous, name)
                    if old == getattr(record, name):
                        setattr(record, name, old)
            checksum = meta.get('_visual_checksum') or visual_checksum(record.blocks, record.detail)
            blobs = record.blocks, record.rotations, record.detail
            self._saved[record.path] = SavedRow(record.signature, blobs, checksum, metadata_hash, image_state)
        return True

    def put(self, record: Record):
        blobs = record.blocks, record.rotations, record.detail
        image_state = (record.image_version, record.analysed)
        saved = self._saved.get(record.path)
        same_file = saved is not None and saved.signature == record.signature
        # Exact, filename and sorting scans can keep existing image data
        # without reading it. A changed analysis version still clears it.
        deferred = (same_file and saved.blobs is None and not any(blobs)
                    and saved.image_state == image_state)
        same_image = same_file and (deferred or saved.blobs == blobs)
        checksum = saved.checksum if same_image else visual_checksum(record.blocks, record.detail)
        meta = {name: getattr(record, name) for name in METADATA_NAMES}
        if record.blocks or record.detail or deferred and checksum:
            meta['_visual_checksum'] = checksum
        encoded = json.dumps(meta, ensure_ascii=False)
        metadata_hash = hashlib.sha256(encoded.encode('utf8')).digest()
        if same_image and record.id and saved.metadata_hash == metadata_hash:
            return
        # SQLite rewrites a large row's overflow pages even if an UPDATE only
        # names its metadata column. Keep the small, frequently changed data separate.
        if same_image and record.id:
            self._write_metadata(record.id, encoded)
        else:
            self._write_image(record, blobs, encoded)
        self._saved[record.path] = SavedRow(record.signature, None if deferred else blobs,
                                            checksum, metadata_hash, image_state)

    def _write_image(self, record, blobs, encoded):
        if not self.db.in_transaction:
            self.db.execute('BEGIN')
        self.db.execute('SAVEPOINT save_image')
        try:
            row = self.db.execute('''INSERT INTO files(path,size,mtime,ctime,dev,inode,metadata,blocks,rotations,detail)
                VALUES(?,?,?,?,?,?,'{}',?,?,?) ON CONFLICT(path) DO UPDATE SET
                size=excluded.size,mtime=excluded.mtime,ctime=excluded.ctime,dev=excluded.dev,
                inode=excluded.inode,metadata=excluded.metadata,blocks=excluded.blocks,
                rotations=excluded.rotations,detail=excluded.detail RETURNING id''',
                (record.path, *(sqlite_integer(value) for value in record.signature), *blobs)).fetchone()
            self._write_metadata(row[0], encoded)
        except Exception:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK TO save_image')
                self.db.execute('RELEASE save_image')
            raise
        self.db.execute('RELEASE save_image')
        record.id = row[0]

    def _write_metadata(self, record_id, encoded):
        self.db.execute('''INSERT INTO file_metadata(file_id,payload) VALUES(?,?)
            ON CONFLICT(file_id) DO UPDATE SET payload=excluded.payload''', (record_id, encoded))

    def update_metadata(self, record, names):
        """Write specific metadata fields without touching the image data."""
        row = self.db.execute(f'SELECT size,mtime,ctime,dev,inode,{FILE_METADATA},f.id{FILE_JOIN}WHERE path=?', (record.path,)).fetchone()
        if row is None:
            self.put(record)
            return
        if tuple(read_integer(value) for value in row[:5]) != record.signature:
            raise ValueError('File changed since scanning; rescan before saving the change')
        metadata = metadata_dict(row[5])
        if metadata is None:
            raise ValueError('Saved image metadata could not be read; rescan this file')
        for name in names:
            metadata[name] = getattr(record, name)
        self._write_metadata(row[6], json.dumps(metadata, ensure_ascii=False))
        self._saved.pop(record.path, None)

    def update_view(self, record):
        self.update_metadata(record, ('view_rotation', 'view_orientation', 'orientation_prediction',
                                      'class_version', 'visual_scores', 'category_evidence', 'scores', 'reason'))

    def store_verified_digest(self, record: Record) -> bool:
        """Publish a freshly checked hash without replacing newer image metadata."""
        if not record.id or not record.digest:
            return False
        row = self.db.execute(f'SELECT size,mtime,ctime,dev,inode,{FILE_METADATA}{FILE_JOIN}WHERE f.id=? AND path=?', (record.id, record.path)).fetchone()
        if row is None or tuple(read_integer(value) for value in row[:5]) != record.signature:
            return False
        metadata = metadata_dict(row[5])
        if metadata is None:
            return False
        previous = metadata.get('digest')
        if previous and previous != record.digest:
            return False
        if previous != record.digest:
            metadata['digest'] = record.digest
            self._write_metadata(record.id, json.dumps(metadata, ensure_ascii=False))
            self._saved.pop(record.path, None)
        return True

    def commit(self):
        self.db.commit()

    def close(self):
        try:
            self.db.commit()
        finally:
            self.db.close()

    def save_result(self, result: ScanResult):
        members = {record.id: record for group in result.groups for record in group.members}
        payload = {
            'similarity_version': SIMILARITY_VERSION,
            'keeper_version': result.keeper_version,
            'match_signature': result.match_signature,
            'records': [r.id for r in result.records],
            # Only group members need fingerprints in the saved session.
            # Every file's analysis already lives in the catalogue.
            'states': {str(id_): record_state(record) for id_, record in members.items()},
            'groups': [{'members': [r.id for r in g.members], 'scores': g.scores, 'method': g.method,
                        'exact': g.exact, 'keeper_reason': g.keeper_reason,
                        'keeper_review': g.keeper_review, 'crop_review': g.crop_review,
                        'recovered_colour': g.recovered_colour} for g in result.groups],
            'diagnostics': result.diagnostics, 'warnings': result.warnings, 'elapsed': result.elapsed, 'cached': result.cached,
            'cancelled': result.cancelled, 'settings': asdict(result.settings), 'sources': [asdict(s) for s in result.sources],
        }
        self.db.execute('INSERT OR REPLACE INTO sessions VALUES(1,?)', (json.dumps(payload, ensure_ascii=False),))
        self.commit()

    def reusable_match_session(self):
        row = self.db.execute('SELECT payload FROM sessions WHERE id=1').fetchone()
        data = metadata_dict(row[0]) if row else None
        if not (data and data.get('match_signature') and valid_session(data)
                and not data['cancelled'] and not data['warnings']
                and data.get('similarity_version') == SIMILARITY_VERSION
                and data.get('keeper_version') == KEEPER_VERSION):
            return None
        return data

    @staticmethod
    def reuse_matches(data, signature, records, settings):
        if data['match_signature'] != signature:
            return None
        indexed = {r.id: r for r in records}
        groups, used = [], set()
        for item in data['groups']:
            if not valid_group(item) or item['method'] not in {'Similar photos', 'Exact contents'}:
                return None
            ids = item['members']
            if len(ids) < 2 or any(i not in indexed or (i in used and
                    not (settings.intake and indexed[i].is_ref)) for i in ids):
                return None
            members = [indexed[i] for i in ids]
            if settings.intake and (not members[0].is_ref or all(r.is_ref for r in members)):
                return None
            scores = {int(k): v for k, v in item['scores'].items()}
            if scores.keys() != set(ids) or any(v is None or v < settings.threshold for v in scores.values()):
                return None
            if item['exact']:
                first = members[0]
                if not first.digest or any((r.size, r.digest) != (first.size, first.digest) for r in members):
                    return None
            used.update(ids)
            groups.append(DuplicateGroup(members, scores, item['method'], item['exact'],
                                         item.get('keeper_reason', ''), item.get('keeper_review', False),
                                         item.get('crop_review', False), item.get('recovered_colour', False)))
        return groups

    def load_result(self, control: Control | None = None, progress=None) -> ScanResult | None:
        row = self.db.execute('SELECT payload FROM sessions WHERE id=1').fetchone()
        if not row:
            return None
        data = metadata_dict(row[0])
        if not valid_session(data):
            return None
        if isinstance(data.get('settings'), dict) and data['settings'].get('mode') == 'folders':
            if control:
                control.check()
            result = ScanResult([], [], [], data['elapsed'], 0, data['cancelled'], Settings.from_saved(data['settings']), [Source(**s) for s in data['sources']])
            result.restore_issues.append('This saved scan used a scan type that is no longer available. Start a new scan to refresh your photos.')
            return result
        group_ids = {id_ for group in data['groups'] if valid_group(group) and group['method'] != 'Folder contents'
                     for id_ in group['members']}
        by_id = {}
        for start in range(0, len(data['records']), 800):
            if control:
                control.check()
            wanted = data['records'][start:start+800]
            placeholders = ','.join('?' for _ in wanted)
            query = f'SELECT f.id,path,size,mtime,ctime,dev,inode,{FILE_METADATA}{FILE_JOIN}WHERE f.id IN ({placeholders})'
            for id_, *row in self.db.execute(query, wanted):
                by_id[id_] = row
        # The gallery restores thumbnails and labels from metadata. Only
        # saved groups need their full comparison data before another scan.
        visuals = {}
        needed = sorted(group_ids.intersection(by_id))
        for start in range(0, len(needed), 800):
            if control:
                control.check()
            wanted = needed[start:start+800]
            placeholders = ','.join('?' for _ in wanted)
            for id_, blocks, rotations, detail in self.db.execute(
                    f'SELECT id,blocks,rotations,detail FROM files WHERE id IN ({placeholders})', wanted):
                visuals[id_] = (blocks, rotations, detail)
        records = []
        changed = set()
        damaged_entries = 0
        stale_categories = 0
        settings = Settings.from_saved(data['settings'])
        category_stamp = version_for(settings.careful)
        from .basic_types import BASIC, OLD_BASIC
        valid_stamps = {category_stamp, BASIC, *OLD_BASIC}
        for index, id_ in enumerate(data['records']):
            if index % 128 == 0:
                if control:
                    control.check()
                if progress:
                    progress('Opening saved scan', index, len(data['records']), '')
            row = by_id.pop(id_, None)
            if row is None:
                continue
            path, size, mt, ct, dev, ino, meta = row
            original_metadata = record_metadata(meta)
            if original_metadata is None:
                damaged_entries += 1
                continue
            metadata = {k: v for k, v in original_metadata.items() if k in RECORD_NAMES}
            metadata.setdefault('nlink', 0)
            metadata.update(path=path, size=read_integer(size), mtime_ns=read_integer(mt), ctime_ns=read_integer(ct), dev=read_integer(dev), inode=read_integer(ino))
            metadata.setdefault('root', str(Path(path).parent))
            try:
                record = Record(**metadata)
            except (TypeError, ValueError):
                damaged_entries += 1
                continue
            record.id = id_
            if settings.intake:
                record.is_ref=any(s.get('protected') and within(record.path,s['path']) for s in data['sources'])
            if id_ in group_ids:
                blocks, record.rotations, detail = visuals.pop(id_, (None, None, None))
                if valid_visual(original_metadata, blocks, detail):
                    record.blocks, record.detail = blocks, detail
                else:
                    record.rotations = None
                    changed.add(id_)
                    damaged_entries += 1
                saved_state = data.get('states', {}).get(str(id_))
                if saved_state and not same_state(record, saved_state):
                    changed.add(id_)
            if (record.suffix in IMAGE_EXTS and not record.override
                    and record.category in {'Documents', 'Receipts', 'Chats'} and record.class_version not in valid_stamps):
                record.category_evidence = {'unconfirmed_text': record.category}
                record.category = 'Needs review'
                record.reason = 'Rescan to check this photo type with the updated text and layout checks'
                stale_categories += 1
            records.append(record)
        retired_ids = {r.id for r in records if r.is_folder}
        records = [r for r in records if not r.is_folder]
        mapped = {r.id: r for r in records}
        groups = []
        dropped_groups = 0
        dropped_timestamps = 0
        dropped_matches = 0
        old_scores = 0
        for g in data['groups']:
            if control:
                control.check()
            if not valid_group(g):
                dropped_groups += 1
                continue
            if g['method'] == 'Folder contents' or any(id_ in retired_ids for id_ in g['members']):
                continue
            if g['method'] in {'Similar photos', 'Similar pictures'} and not g['exact'] and data.get('similarity_version') != SIMILARITY_VERSION:
                old_scores += 1
                continue
            if any(id_ in changed or id_ not in mapped for id_ in g['members']):
                dropped_groups += 1
                continue
            members = [mapped[x] for x in g['members'] if x in mapped]
            scores = {int(k): v for k, v in g['scores'].items()}
            if len(members) > 1 and g['method'] in {'Similar photos', 'Similar pictures'} and not g['exact']:
                # Earlier versions could keep weak matches after choosing a
                # different original. Their saved direct scores are valid;
                # filter those rows without decoding the images again.
                valid = [members[0]]+[r for r in members[1:] if scores.get(r.id) is not None and scores[r.id] >= settings.threshold]
                dropped_matches += len(members)-len(valid)
                members = valid
                scores = {r.id: scores[r.id] for r in members if r.id in scores}
            if len(members) > 1:
                if g['method'] == 'EXIF capture time':
                    dates = {capture_time(r.exif_time) for r in members}
                    if '' in dates or len(dates) != 1:
                        dropped_timestamps += 1
                        continue
                reason = g.get('keeper_reason', '')
                crop_review = g.get('crop_review', reason == 'Possible crop of the same photo')
                if reason in {'Possible crop of the same photo', 'Compare the text in both images'}:
                    reason = ''
                if reason == 'Selected by you' and not members[0].user_kept_at:
                    members[0].user_kept_at = 1
                old_keeper = data.get('keeper_version') != KEEPER_VERSION
                needs_review = (g.get('keeper_review', False)
                                or old_keeper and g['method'] in {'Similar photos', 'Similar pictures'}
                                and not g['exact'])
                groups.append(DuplicateGroup(members, scores, g['method'], g['exact'], reason, needs_review,
                                             crop_review, g.get('recovered_colour', False)))
        result = ScanResult(records, groups, data['warnings'], data['elapsed'], data['cached'], data['cancelled'], settings, [Source(**s) for s in data['sources']])
        result.diagnostics = data.get('diagnostics', {}) if isinstance(data.get('diagnostics'), dict) else {}
        keeper_version = data.get('keeper_version')
        result.keeper_version = keeper_version if isinstance(keeper_version, str) else ''
        if damaged_entries:
            result.restore_issues.append(f'Rescan to rebuild damaged cached analysis for {damaged_entries:,} entries.')
        if stale_categories:
            result.restore_issues.append(f'{stale_categories:,} older photo-type suggestions need a rescan using the updated text and layout checks.')
        if retired_ids:
            result.restore_issues.append('This saved scan used a scan type that is no longer available. Start a new scan to refresh your photos.')
        if dropped_groups:
            result.restore_issues.append(f'{dropped_groups:,} saved duplicate groups were not restored because their catalogue entries changed. Rescan to refresh those matches.')
        if dropped_timestamps:
            result.restore_issues.append(f'{dropped_timestamps:,} saved timestamp groups were not restored because their capture dates are invalid or inconsistent. Rescan to refresh those matches.')
        if dropped_matches:
            result.restore_issues.append(f'{dropped_matches:,} saved matches fell below the similarity threshold against their chosen original. Those files remain in Photo types.')
        if old_scores:
            result.restore_issues.append('Visual similarity has changed. Rescan once to refresh the comparison scores. Existing image analysis, category corrections and action history stay available.')
        if result.keeper_version != KEEPER_VERSION and any(g.method == 'Similar photos' and not g.exact for g in groups):
            result.restore_issues.append('Run Find similar photos again to refresh main photo suggestions using saved image analysis.')
        unknown_space = sum(r.reclaimable_bytes is None if r.is_folder else r.nlink <= 0 for r in records)
        if unknown_space:
            result.restore_issues.append(f'Space estimates are unavailable for {unknown_space:,} saved entries. Rescan to refresh file information and hard-link counts.')
        if any(r.analysed and r.suffix in IMAGE_EXTS and r.image_version != image_version(r.suffix) for r in records):
            result.restore_issues.append('Rescan to refresh older image previews and comparisons. Category corrections and action history stay available.')
        return result

    def ignored_pairs(self) -> set[tuple[str, str]]:
        return set(self.db.execute('SELECT a,b FROM ignored'))

    def ignore_rules(self):
        # Do not silently discard a damaged ignore rule. That could resurrect a
        # match the user already rejected and make it selectable for removal.
        groups = []
        try:
            for (raw,) in self.db.execute('SELECT paths FROM ignored_groups'):
                paths = json.loads(raw)
                if not isinstance(paths, list) or any(not isinstance(p, str) or not p for p in paths):
                    raise ValueError('Invalid ignored group')
                groups.append(paths)
            pairs = self.ignored_pairs()
            if any(not isinstance(a, str) or not a or not isinstance(b, str) or not b for a,b in pairs):
                raise ValueError('Invalid ignored pair')
            return IgnoreRules(pairs, groups)
        except (TypeError, ValueError) as exc:
            raise ValueError('Saved ignored matches could not be read. The scan stopped without changing your photos. Restore a valid catalogue backup before running duplicate scans.') from exc

    def ignore_group(self, paths):
        self.db.execute('INSERT INTO ignored_groups(paths) VALUES(?)', (json.dumps(sorted(set(paths)), ensure_ascii=False),))
        self.commit()

    def ignore(self, a: str, b: str):
        self.db.execute('INSERT OR IGNORE INTO ignored VALUES(?,?)', tuple(sorted([a, b])))
        self.commit()
