from collections import defaultdict, deque

from .domain import norm


class IgnoreRules:
    def __init__(self, pairs=(), groups=()):
        self.pairs = defaultdict(set)
        self.groups = defaultdict(set)
        # A stable snapshot for scan-cache invalidation, including rules
        # affecting photos that may reappear after being restored.
        pairs = tuple(sorted({tuple(sorted((norm(first), norm(second)))) for first, second in pairs}))
        groups = tuple(sorted({tuple(sorted(set(map(norm, paths)))) for paths in groups}))
        self.signature = pairs, groups
        for first, second in pairs:
            self.pairs[first].add(second)
            self.pairs[second].add(first)
        for index, paths in enumerate(groups):
            for path in paths:
                self.groups[path].add(index)
        self.active = bool(self.pairs or self.groups)
        self._profiles = {}

    def profile(self, record):
        if not self.active:
            return None
        path = norm(record.path)
        if path not in self._profiles:
            self._profiles[path] = (frozenset(self.pairs.get(path, ())), frozenset(self.groups.get(path, ())))
        return self._profiles[path]

    def ignored(self, first, second):
        if not self.active:
            return False
        first_profile, second_profile = self.profile(first), self.profile(second)
        return bool(first_profile[1] & second_profile[1]) or norm(second.path) in first_profile[0]

    def partition(self, records, control=None):
        if not self.active:
            return [records]
        chunks = defaultdict(list)
        for record in records:
            chunks[self.profile(record)].append(record)
        slots = {profile: {True: deque(r for r in members if r.is_ref),
                           False: deque(r for r in members if not r.is_ref)}
                 for profile, members in chunks.items() if profile[1]}
        unprotected = {profile: any(not r.is_ref for r in members) for profile, members in chunks.items()}
        pending = list(chunks)
        results = []
        while pending:
            # A reported group needs an unprotected member. Retain protected
            # originals where possible, but do not discard an eligible copy
            # when a protected file shares its ignored profile.
            pivot = next((profile for profile in pending if unprotected[profile]), None)
            if pivot is None:
                break
            accepted = []
            for profile in [pivot, *(p for p in pending if p != pivot)]:
                if control:
                    control.check()
                if not any(self.ignored(chunks[profile][0], chunks[previous][0]) for previous in accepted):
                    accepted.append(profile)
            choices = {profile: [slots[profile][True][0] if slots[profile][True] else slots[profile][False][0]]
                       if profile in slots else chunks[profile] for profile in accepted}
            if all(r.is_ref for members in choices.values() for r in members):
                choices[pivot] = [slots[pivot][False][0]]
            members = [record for group in choices.values() for record in group]
            if len(members) < 2:
                pending.remove(pivot)
                continue
            results.append(members)
            for profile, members in choices.items():
                if profile in slots:
                    slots[profile][members[0].is_ref].popleft()
                    unprotected[profile] = bool(slots[profile][False])
                    if slots[profile][True] or slots[profile][False]:
                        continue
                pending.remove(profile)
        return results
