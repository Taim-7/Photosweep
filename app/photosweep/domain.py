from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path
import os
import re
import threading

APP_NAME = 'PhotoSweep'
IMAGE_VERSION = 'orientation-2'
LOCAL_TEXT_FILES = ('text_detector.onnx', 'text_arabic.onnx', 'text_english.onnx', 'text_characters.json')
KEEPER_VERSION = 'compare-variants-9'
IMAGE_EXTS = {'.jpg', '.jpeg', '.jpe', '.jfif', '.png', '.apng', '.webp', '.bmp', '.gif', '.tif', '.tiff', '.heic', '.heif', '.avif', '.ico'}
AUDIO_EXTS = {'.mp3', '.flac', '.ogg', '.m4a', '.aac', '.wav', '.wma', '.aiff', '.ape', '.opus'}
CATEGORIES = ['Photos', 'Screenshots', 'Documents', 'Receipts', 'Chats', 'Memes & graphics', 'Needs review', 'Other files', 'Unreadable']
TEXT_CONTENT_TYPES = {'Documents', 'Receipts', 'Chats', 'Screenshots'}
MODES = {
    'picture': 'Find similar photos',
    'exact': 'Exact file contents',
    'organise': 'Photo types only · fastest sorting',
    'filename': 'Filename',
    'fields': 'Filename · fields',
    'fields_no_order': 'Filename · fields in any order',
    'exif': 'EXIF capture time',
    'tags': 'Music tags',
}


def image_version(suffix):
    return IMAGE_VERSION+'-tiff' if suffix in {'.tif', '.tiff'} else IMAGE_VERSION


def data_dir() -> Path:
    base = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / '.local' / 'share'))
    path = Path(os.environ.get('PHOTOSWEEP_DATA', str(base / APP_NAME)))
    path.mkdir(parents=True, exist_ok=True)
    return path


def norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def within(path: str | Path, parent: str | Path) -> bool:
    try:
        return os.path.commonpath([norm(path), norm(parent)]) == norm(parent)
    except ValueError:
        return False


# Names PhotoSweep actually creates. Match the generated suffix, not ordinary
# photos/folders that just happen to start with "PhotoSweep_pending_".
_RECOVERY_DIRECTORY = re.compile(
    r'(?:PhotoSweep_Quarantine_\d{8}_\d{6}_[a-f0-9]{8}|PhotoSweep_pending_[a-f0-9]{32}|'
    r'\.PhotoSweep_(?:restore|partial)_(?:[a-z0-9_]{8}|[a-f0-9]{32}))', re.I)

def recovery_name(name):
    return bool(_RECOVERY_DIRECTORY.fullmatch(name))

def in_recovery(path):
    return any(recovery_name(part) for part in Path(path).parts)

def has_link_component(path: Path) -> bool:
    for part in [path, *path.parents]:
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            return True
    return False


@dataclass
class Source:
    path: str
    protected: bool = False


@dataclass
class Settings:
    intake: bool = False
    basic_types: bool = False
    text_types: bool = False
    mode: str = 'picture'
    threshold: int = 95
    scaled: bool = True
    rotated: bool = True
    mixed: bool = True
    classify: bool = True
    careful: bool = True
    photos_only: bool = True
    workers: int = 0
    ai_device: str = 'cpu'
    wider_search: bool = False
    reuse_matches: bool = True
    word_weighting: bool = False
    similar_words: bool = False
    tags: str = 'artist,title'
    exclusions: str = '$RECYCLE.BIN\nSystem Volume Information\n.git\n.venv'
    min_size: int = 0

    @classmethod
    def from_saved(cls, values):
        settings = cls()
        if not isinstance(values, dict):
            return settings
        for item in fields(cls):
            default = getattr(settings, item.name)
            value = values.get(item.name, default)
            if type(value) is type(default):
                setattr(settings, item.name, value)
        settings.threshold = max(1, min(100, settings.threshold))
        settings.workers = max(-1, min(16, settings.workers))
        if settings.ai_device not in {'auto', 'gpu', 'cpu'}:
            settings.ai_device = 'cpu'
        settings.min_size = max(0, settings.min_size)
        if settings.mode not in MODES:
            settings.mode = 'picture'
            settings.photos_only = True
            if values.get('mode') == 'folders':
                settings.classify = True
                settings.threshold = 95
                settings.scaled = True
                settings.rotated = False
                settings.mixed = True
                settings.min_size = 0
        return settings


@dataclass(eq=False, slots=True)
class Record:
    path: str
    size: int
    mtime_ns: int
    ctime_ns: int
    dev: int
    inode: int
    root: str
    is_ref: bool = False
    id: int = 0
    width: int = 0
    height: int = 0
    exif_time: str = ''
    camera: str = ''
    software: str = ''
    editing_metadata: str = ''
    editing_metadata_version: str = ''
    user_kept_at: int = 0
    animated: bool = False
    blocks: bytes | None = None
    rotations: bytes | None = None
    detail: bytes | None = None
    view_rotation: int = 0
    view_orientation: int = 0
    orientation_prediction: dict = field(default_factory=dict)
    thumb: str = ''
    category: str = 'Needs review'
    confidence: float = 0.0
    reason: str = 'Not analysed'
    scores: dict = field(default_factory=dict)
    visual_scores: dict = field(default_factory=dict)
    category_evidence: dict = field(default_factory=dict)
    label_preview_hash: str = ''
    label_pixel_hash: str = ''
    pixel_fallback_category: str = ''
    pixel_fallback_reason: str = ''
    text_sort_stamp: str = ''
    text_sort_category: str = ''
    override: str = ''
    sample: str = ''
    digest: str = ''
    error: str = ''
    analysed: bool = False
    image_version: str = ''
    class_version: str = ''
    words: list = field(default_factory=list)
    is_folder: bool = False
    folder_files: list = field(default_factory=list)
    folder_dirs: list = field(default_factory=list)
    nlink: int = 1
    reclaimable_bytes: int | None = None

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix.lower()

    @property
    def dimensions(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def kind(self) -> str:
        if self.error and self.category == 'Unreadable':
            return 'Unreadable'
        return self.override or self.category

    @property
    def potential_space(self) -> int:
        if self.is_folder:
            return max(0, self.reclaimable_bytes or 0)
        return self.size if self.nlink == 1 else 0

    def current(self, control: Control | None = None) -> bool:
        try:
            if self.is_folder:
                expected = {p: tuple(sig) for p, sig in self.folder_files}
                actual = {}
                actual_dirs = []
                def walk_error(exc):
                    raise exc
                for directory, subdirs, filenames in os.walk(self.path, followlinks=False, onerror=walk_error):
                    if control:
                        control.check()
                    actual_dirs.append(str(Path(directory).relative_to(self.path)))
                    for name in subdirs + filenames:
                        child = Path(directory) / name
                        if child.is_symlink() or (hasattr(child, 'is_junction') and child.is_junction()):
                            return False
                    for name in filenames:
                        if control:
                            control.check()
                        child = Path(directory) / name
                        s = child.stat(follow_symlinks=False)
                        actual[str(child.relative_to(self.path))] = (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino)
                return expected == actual and (not self.folder_dirs or sorted(self.folder_dirs) == sorted(actual_dirs)) and Path(self.path).is_dir()
            s = os.stat(self.path, follow_symlinks=False)
            return (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_dev, s.st_ino) == self.signature
        except OSError:
            return False

    @property
    def signature(self) -> tuple:
        return self.size, self.mtime_ns, self.ctime_ns, self.dev, self.inode


@dataclass
class DuplicateGroup:
    members: list[Record]
    scores: dict[int, float]
    method: str
    exact: bool = False
    keeper_reason: str = ''
    keeper_review: bool = False
    crop_review: bool = False
    recovered_colour: bool = False
    _exact_cache: set = field(default_factory=set, init=False, repr=False)
    _exact_fingerprint: tuple = field(default_factory=tuple, init=False, repr=False)
    _display_bytes: int | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.method == 'Similar pictures':
            self.method = 'Similar photos'

    @property
    def keeper(self) -> Record:
        return self.members[0]

    def set_keeper(self, record: Record) -> bool:
        if self.keeper.is_ref or record not in self.members:
            return False
        self.members.remove(record)
        self.members.insert(0, record)
        self.keeper_reason = 'Selected by you'
        self.keeper_review = False
        return True

    @property
    def match_review(self) -> str:
        if self.exact or self.method != 'Similar photos':
            return ''
        if any(record.kind in TEXT_CONTENT_TYPES or not record.override
               and record.category_evidence.get('unconfirmed_text') in TEXT_CONTENT_TYPES for record in self.members):
            return 'Compare the text in both images'
        if self.crop_review:
            return 'Review the cropped area'
        if self.recovered_colour:
            return 'Compare the greyscale and colour versions'
        return ''

    def exact_copy(self, record: Record) -> bool:
        return record.path in self.exact_paths()

    def exact_paths(self) -> set[str]:
        fingerprint = (len(self.members), id(self.keeper), self.exact)
        if fingerprint != self._exact_fingerprint:
            paths = set()
            if self.exact:
                paths = {r.path for r in self.members[1:] if not r.is_ref}
            else:
                by_digest = {}
                for record in self.members:
                    if record.digest:
                        by_digest.setdefault((record.size, record.digest), []).append(record)
                for equal in by_digest.values():
                    if len(equal) < 2:
                        continue
                    kept = self.keeper if self.keeper in equal else prioritise(equal)[0]
                    paths.update(r.path for r in equal if r is not kept and not r.is_ref)
            self._exact_cache, self._exact_fingerprint = paths, fingerprint
        return self._exact_cache

    def display_space(self) -> int:
        if self._display_bytes is None:
            self._display_bytes = sum(r.potential_space for r in self.members[1:] if not r.is_ref and not r.user_kept_at)
        return self._display_bytes

    def invalidate(self):
        self._exact_fingerprint = ()
        self._display_bytes = None

    @property
    def has_exact_copies(self) -> bool:
        return bool(self.exact_paths())


@dataclass
class ScanResult:
    records: list[Record]
    groups: list[DuplicateGroup]
    warnings: list[str]
    elapsed: float
    cached: int = 0
    cancelled: bool = False
    settings: Settings = field(default_factory=Settings)
    sources: list[Source] = field(default_factory=list)
    restore_issues: list[str] = field(default_factory=list)
    keeper_version: str = KEEPER_VERSION
    match_signature: str = ''
    diagnostics: dict = field(default_factory=dict)


class Cancelled(Exception):
    pass


class Control:
    def __init__(self):
        self.cancelled = threading.Event()
        self.running = threading.Event()
        self.running.set()

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()
        while not self.running.wait(.15):
            if self.cancelled.is_set():
                raise Cancelled()
        if self.cancelled.is_set():
            raise Cancelled()

    def cancel(self):
        self.cancelled.set()
        self.running.set()


def human_size(size: int) -> str:
    value = float(size)
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if abs(value) < 1024 or unit == 'TB':
            return f'{value:,.0f} {unit}' if unit == 'B' else f'{value:,.1f} {unit}'
        value /= 1024


def prioritise(records: list[Record]) -> list[Record]:
    import re
    from .quality import original_order
    return sorted(records, key=lambda r: (
        *original_order(r), bool(re.search(r'copy|\(\d+\)$|\[\d+\]$', Path(r.path).stem, re.I)),
        -len(Path(r.path).parts), r.path.casefold(),
    ))
