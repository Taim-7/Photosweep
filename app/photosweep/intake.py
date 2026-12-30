"""One incoming folder against a read-only collection. Never compare archive to archive."""
from collections import defaultdict
from pathlib import Path
import numpy as np
from scipy.spatial import cKDTree

from .domain import DuplicateGroup, norm, within
from .quality import original_order
from .matching import (stable_hash, exact_groups, rank, coarse_filter, candidate_features, luminance_features,
                       luminance_blocks, transformed, picture_score)


def ensure_separate(incoming, roots):
    if any(within(incoming, old) or within(old, incoming) for old in roots):
        raise ValueError('Choose a folder outside the saved library. Folders inside one another cannot be compared safely.')


def narrow_exact(records,settings,cache,control,report,counts):
    incoming=[r for r in records if not r.is_ref]
    size_key=lambda r:(r.size,'' if settings.mixed else r.suffix)
    wanted={size_key(r) for r in incoming}
    archive=[r for r in records if r.is_ref and size_key(r) in wanted]
    counts['library_files_examined']=len(records)-len(incoming)
    counts['different_size_skipped']=len(records)-len(incoming)-len(archive)
    samples=set(); unknown=set()
    for r in incoming:
        control.check()
        try: samples.add((size_key(r),stable_hash(r,control,True)))
        except OSError: unknown.add(size_key(r))
    excluded=set()
    report('Checking library fingerprints',0,len(archive),'')
    for r,signature in cache.saved_samples(archive,control):
        if size_key(r) not in unknown and (size_key(r),signature) not in samples: excluded.add(r)
    counts['different_sample_skipped']=len(excluded)
    return [r for r in archive if r not in excluded]+incoming


def cross_groups(records, settings, control, report, warnings, ignored, counts):
    # Exact matching comes first, including animated or undecodable images.
    # No full hashes necessary for archive sizes not present in the incoming folder.
    sizes = {(r.size, '' if settings.mixed else r.suffix) for r in records if not r.is_ref}
    ref_sizes = {(r.size, '' if settings.mixed else r.suffix) for r in records if r.is_ref}
    shared = sizes & ref_sizes
    needed = [r for r in records if (r.size, '' if settings.mixed else r.suffix) in shared]
    complete = exact_groups(needed, settings, control, report, warnings, ignored)
    exact = [g for g in complete if any(r.is_ref for r in g.members) and any(not r.is_ref for r in g.members)]
    if settings.mode == 'exact' or settings.threshold == 100:
        return exact
    found = {r.id for group in exact for r in group.members if not r.is_ref}
    visual = [r for r in records if not r.error and not r.animated and r.detail and r.blocks]
    queries = [r for r in visual if not r.is_ref and r.id not in found]
    if not queries:
        return exact
    def preference(r):
        return (*original_order(r),r.path.casefold(),r.path)
    unique = {}
    for r in (r for r in visual if r.is_ref):
        # Same image descriptors; keep separate incompatible or ignored editions.
        key = (r.blocks, r.detail, r.dimensions, r.suffix, ignored.profile(r))
        if key not in unique or preference(r)<preference(unique[key]):
            unique[key] = r
    refs = list(unique.values())
    if not refs:
        return exact
    def colour(r):
        raw = np.frombuffer(r.blocks,dtype=np.uint8).reshape(225,3)
        return np.rint(np.clip(raw.astype(np.float32)*(128/max(16,float(raw.mean()))),0,255)).astype(np.uint8)
    report('Indexing library fingerprints',0,len(refs),'')
    colours = np.empty((len(refs),225,3),dtype=np.uint8)
    greys = np.empty((len(refs),225),dtype=np.uint8) if settings.careful else None
    # Bounded batches preserve the scalar normalisation and exact matching
    # thresholds; avoid tens of thousands of tiny NumPy allocations.
    for i in range(0,len(refs),128):
        control.check()
        rows=refs[i:i+128]
        raw=np.frombuffer(b''.join(r.blocks for r in rows),dtype=np.uint8).reshape(-1,225,3)
        rawf=raw.astype(np.float32)
        # Scalar legacy code divides in Python double then multiplies float32.
        levels=(128./np.maximum(16.,raw.mean(axis=(1,2)))).astype(np.float32)
        colours[i:i+len(rows)]=np.rint(np.clip(rawf*levels[:,None,None],0,255))
        if greys is not None:
            lum=rawf @ np.asarray([.299,.587,.114],dtype=np.float32)
            levels=(128./np.maximum(16.,lum.mean(axis=1).astype(np.float64))).astype(np.float32)
            greys[i:i+len(rows)]=np.rint(np.clip(lum*levels[:,None],0,255))
    tree = cKDTree(colours.reshape(-1,3,75,3).mean(axis=2).reshape(-1,9),leafsize=32)
    gtree = cKDTree(greys.reshape(-1,9,25).mean(axis=2),leafsize=32) if greys is not None else None
    limit=100-min(70 if settings.careful else 85,settings.threshold)
    turns=range(8) if settings.rotated else (0,)
    groups=defaultdict(list)
    counts['indexed_visual_templates']=len(refs)
    for i,r in enumerate(queries):
        control.check()
        report('Matching the new folder',i,len(queries),r.name)
        raw=colour(r)
        t=[transformed(raw.reshape(15,15,3),n).reshape(225,3) for n in turns]
        grey=luminance_blocks(np.frombuffer(r.blocks,dtype=np.uint8)) if gtree is not None else None
        g=[transformed(grey.reshape(15,15),n).reshape(225) for n in turns] if grey is not None else []
        ids=set()
        for a in t: ids.update(tree.query_ball_point(candidate_features(a),3*limit+1e-9,p=1))
        for a in g: ids.update(gtree.query_ball_point(luminance_features(a),9*limit+1e-9,p=1))
        best=None
        for j in coarse_filter(np.asarray(sorted(ids),dtype=np.intp),colours,greys,t,g,limit,control):
            control.check()
            ref=refs[j]
            if ignored.ignored(ref,r) or (not settings.mixed and ref.suffix!=r.suffix): continue
            if not settings.scaled and ref.dimensions!=r.dimensions and not (settings.rotated and ref.dimensions==r.dimensions[::-1]): continue
            score,_,crop=picture_score(r,ref,settings)
            counts['direct_visual_checks']+=1
            if score is not None and score>=settings.threshold and (best is None or score>best[0] or
                    score==best[0] and preference(ref)<preference(best[1])):
                best=score,ref,crop
        if best: groups[best[1]].append((r,best[0],best[2]))
    for ref,items in groups.items():
        # Respect an explicit ignore between two incoming members as well.
        batches=[]
        for item in items:
            for batch in batches:
                if not ignored.active or all(not ignored.ignored(item[0],other[0]) for other in batch):
                    batch.append(item);break
            else: batches.append([item])
        for batch in batches:
            exact.append(DuplicateGroup([ref,*[x[0] for x in batch]],{ref.id:100,**{x[0].id:x[1] for x in batch}},
                                       'Similar photos',False,'Library original',True,any(x[2] for x in batch)))
    return exact
