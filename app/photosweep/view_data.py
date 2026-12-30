"""Prepare the initial result view without touching Qt widgets."""
from collections import Counter
from dataclasses import dataclass


def photo_key(order):
    return (lambda r: (-r.size, r.path.casefold()), lambda r: (r.size, r.path.casefold()),
            lambda r: (-r.mtime_ns, r.path.casefold()), lambda r: (r.mtime_ns, r.path.casefold()),
            lambda r: r.path.casefold())[max(0, min(4, order))]


def duplicate_paths(result):
    return {r.path for group in result.groups for r in group.members[1:]
            if not r.is_ref and not r.user_kept_at}


@dataclass
class ViewData:
    by_path: dict
    copies: set
    space: int
    counts: Counter
    sort_order: int
    gallery: list


def prepare_view(result, sort_order, check=None):
    by_path, gallery, counts = {}, [], Counter()
    for i, record in enumerate(result.records):
        if check and i % 1024 == 0:
            check()
        by_path[record.path] = record
        if not record.is_folder and not (result.settings.intake and record.is_ref):
            gallery.append(record)
            counts[record.kind] += 1
    gallery.sort(key=photo_key(sort_order))
    copies = duplicate_paths(result)
    if check:
        check()
    return ViewData(by_path, copies, sum(by_path[p].potential_space for p in copies if p in by_path),
                    counts, sort_order, gallery)
