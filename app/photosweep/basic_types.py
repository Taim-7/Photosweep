"""Conservative, optional suggestions that do not need model downloads."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import warnings
from pathlib import Path
import re
import numpy as np
from PIL import Image, ImageFilter
from .domain import IMAGE_EXTS, CATEGORIES
from .sorting_evidence import image_layout
BASIC='builtin-photo-types-4'
PREVIOUS_BASIC='builtin-photo-types-3'
OLD_BASIC={'builtin-photo-types-1','builtin-photo-types-2',PREVIOUS_BASIC}
PIXEL_MATCH='Same image pixels as a labelled copy'
PIXEL_CONFLICT='Images with identical pixels have conflicting labels'
PIXEL_MAX=24_000_000
HIGH_EVIDENCE={'Screen capture information and image layout','Camera capture information and photographic detail','Scanner information and page layout','Camera exposure information and photographic detail'}
def partial_camera(record):
    """Some exports retain exposure information but drop the camera name or date.
    Require one established capture identifier plus three plausible optical/ISO
    values. The final image still needs strong photographic detail.
    """
    if not (record.camera or record.exif_time):return False
    try:
        if not record.current():return False
        from .metadata import camera_ifd
        with Image.open(record.path) as image:
            exif=image.getexif();details=camera_ifd(exif)
            def valid(tag,low,high):
                try: return low<=float(details.get(tag,exif.get(tag,0)))<=high
                except (ValueError,TypeError,OverflowError,ZeroDivisionError):return False
            good=valid(33434,1/100000,600) and sum((
                valid(33437,.6,100),valid(37386,.5,4000),valid(34855,1,2_000_000)))>=2
        return bool(good and record.current())
    except (OSError,ValueError,TypeError,OverflowError,Image.DecompressionBombError):
        return False

def classify_basic(record):
    # Producer and capture hints aren't ground truth: require a corroborating image pattern.
    software=record.software.casefold()
    name=Path(record.path).stem.casefold()
    capture=bool(re.search(r'(?:screenshot|screen[ _-]?(?:shot|capture)|snipping[ _-]?tool|sharex|snagit|gnome-screenshot|spectacle|flameshot|greenshot)',software))
    named=bool(re.match(r'^(?:screenshot|screen[ _-]?shot|capture d.écran)(?:[ _.-]|$)',name))
    scanned=bool(re.search(r'epson scan|vuescan|naps2|scansnap|hp scan|canon ij scan',software))
    # Restrict the unsigned document path to page-shaped, reasonably large images.
    # Require several independent visual signs. Never infer sensitive sub-types from shape.
    w,h=record.dimensions
    sideways = w > h
    page = min(w,h)>=380 and .56 <= min(w,h)/max(1,w,h) <= .91 and not (capture or named or scanned or record.camera)
    complete_camera=bool(record.camera and record.exif_time)
    possible_camera=complete_camera or bool(record.camera or record.exif_time) and not (capture or named or scanned)
    if not (capture or named or scanned or possible_camera or page):
        return '', ''
    try:
        with Image.open(record.thumb) as im:
            preview=im.convert('RGB'); flat,saturated=image_layout(preview)
            if capture and (flat>.16 or named) or named and not record.camera and flat>.52 and min(record.dimensions)>=250:
                return 'Screenshots','Screen capture information and image layout'
            # Reuse inexpensive layout checks. A tag-free monochrome landscape,
            # for example, is not classifiable by this conservative engine.
            if not (scanned or possible_camera or page):
                return '', ''
            rgb=np.asarray(preview.resize((192,192)),dtype=np.int16)
            white=float(np.mean(np.min(rgb,axis=2)>206))
            if not (scanned or possible_camera or page and saturated<.035 and white>.72 and flat>.20):
                return '', ''
            # Evaluate the same evidence as an upright page. Never rotate,
            # mirror, or change the orientation of the user's image itself.
            grey=preview.convert('L')
            if page and sideways:
                grey=grey.transpose(Image.Transpose.ROTATE_90)
            grey.thumbnail((384,384))
            luma=np.asarray(grey,dtype=np.int16)
            ink=(np.asarray(grey.filter(ImageFilter.BoxBlur(8)),dtype=np.int16)-luma)>21
            rows,cols=ink.mean(axis=1),ink.mean(axis=0)
            bands=max(float(rows.std()),float(cols.std()))
            weaker=min(float(rows.std()),float(cols.std()))
            page_lines=.04<float(ink.mean())<.48 and bands>.065 and bands>1.65*(weaker+.001)
            entropy=grey.entropy()
    except (OSError,ValueError):
        return '', ''
    if capture and (flat>.16 or named) or named and not record.camera and flat>.52 and min(record.dimensions)>=250:
        # Sensitive content types (chat/receipt) cannot be inferred by screen format.
        return 'Screenshots','Screen capture information and image layout'
    if scanned and saturated<.12 and (white>.62 and flat>.30 or page_lines):
        return 'Documents','Scanner information and page layout'
    if page and saturated<.035 and white>.72 and flat>.20 and rows.std()>.062 and rows.std()>1.14*cols.std():
        # Real typeset lines occupy a run of Y positions, not the repeated edges of a
        # barcode, fence, diagram or horizontal rule. Examine separated ink components.
        # Reduced thumbnails render small black type as grey. Treat dark grey as ink;
        # the strong alignment, margin and component tests below reject solid shapes.
        mask=np.asarray(grey,dtype=np.int16)<185
        runs=np.diff(np.r_[False,mask.mean(1)>.038,False].astype(np.int8))
        lines=[]
        for a,b in zip(np.where(runs==1)[0],np.where(runs==-1)[0]):
            if not 1<=b-a<=.045*mask.shape[0]: continue
            occupied=mask[a:b].any(0)
            inds=np.flatnonzero(occupied)
            if len(inds)<8:continue
            segments=np.count_nonzero(np.diff(np.r_[False,occupied].astype(np.int8))==1)
            if segments>=7 and inds[-1]-inds[0]>.29*mask.shape[1]:
                lines.append((a,b,inds[0],inds[-1]))
        if len(lines)>=8 and lines[-1][1]-lines[0][0]>.35*mask.shape[0]:
            edges=np.asarray(lines)[:,2:]
            aligned=any(np.count_nonzero(np.abs(edge-np.median(edge))<.036*mask.shape[1])>=.64*len(lines) for edge in edges.T)
            if aligned and np.mean(mask[:,:max(1,mask.shape[1]//30)])<.016 and np.mean(mask[:,-max(1,mask.shape[1]//30):])<.016:
                return 'Documents','Aligned text lines on a paper-like page'
    if possible_camera and (flat<.34 and saturated>.14 or entropy>5.8 and flat<.54) and white<.40 and not (capture or named or scanned or page_lines):
        if complete_camera:return 'Photos','Camera capture information and photographic detail'
        if partial_camera(record):
            return 'Photos','Camera exposure information and photographic detail'
    return '', ''

def preview_key(record,control,counts):
    if record.label_preview_hash:
        return record.label_preview_hash
    control.check()
    try:
        if not record.thumb or not record.current(): return ''
        # Only filters candidates. The full image must still match bit for bit.
        b=Path(record.thumb).read_bytes()
        key=hashlib.sha256(b).hexdigest()
        record.label_preview_hash=key;counts['pixel_preview_reads']+=1
        return key
    except OSError:
        return ''

def verified_pixel_key(record,control,counts):
    # This is deliberately stricter than perceived similarity. No resampling,
    # no lossy comparison, no guessing other crops of the same subject.
    if record.label_pixel_hash:
        if record.current(): return record.label_pixel_hash
        return ''
    control.check()
    from .processing import available_memory,MIB
    limit=min(PIXEL_MAX,max(0,(available_memory()-256*MIB)//12))
    if record.animated or record.width*record.height>limit or not record.current():
        return ''
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(record.path) as im:
                if im.mode not in ('RGB','RGBA','L') or im.width*im.height>PIXEL_MAX or getattr(im,'is_animated',False):
                    return ''
                orientation=int(im.getexif().get(274,1))
                if orientation!=1: return ''
                key=hashlib.sha256()
                key.update(str((im.mode,im.size)).encode())
                key.update(hashlib.sha256(im.info.get('icc_profile') or b'').digest())
                key.update(str(tuple(im.info.get(field) for field in ('transparency','gamma','chromaticity','srgb'))).encode())
                key.update(im.tobytes())
                counts['pixel_full_reads']+=1
        control.check()
        if not record.current(): return ''
        record.label_pixel_hash=key.hexdigest()
        return record.label_pixel_hash
    except (OSError,ValueError,TypeError,OverflowError,Image.DecompressionBombWarning,Image.DecompressionBombError):
        return ''

def transfer_identical_pixels(records,control,progress,counts):
    # Manual labels outrank automatic ones. Only tagged screen/camera/scanner
    # evidence donates an automatic label; the heuristic never teaches itself.
    donors=defaultdict(list); eligible=defaultdict(list)
    for r in records:
        control.check()
        if (r.error or r.suffix not in IMAGE_EXTS or not r.analysed or r.animated
                or not 0<r.width*r.height<=PIXEL_MAX):continue
        if (r.override in CATEGORIES) or (not r.override and r.reason in HIGH_EVIDENCE):
            donors[r.dimensions].append(r)
        elif not r.override and (r.class_version==BASIC or r.class_version in OLD_BASIC) and not r.is_ref and r.reason!='Copies have different manual labels':
            # Inferred Photos may actually be a stripped screenshot. Reconsider it.
            eligible[r.dimensions].append(r)
    n=sum(len(a) for key,a in eligible.items() if key in donors)
    if not n:return
    progress('Checking identical image pixels',0,n,'')
    done=0
    for dim,items in eligible.items():
        if dim not in donors:continue
        by_preview=defaultdict(list)
        for donor in donors[dim]:
            key=preview_key(donor,control,counts)
            if key:by_preview[key].append(donor)
        labels={}
        for r in items:
            control.check();done+=1
            if done%64==0:progress('Checking identical image pixels',done,n,'')
            key=preview_key(r,control,counts)
            if not key or key not in by_preview:continue
            if key not in labels:
                labels[key]=defaultdict(lambda:[set(),set()])
                for donor in by_preview[key]:
                    deep=verified_pixel_key(donor,control,counts)
                    if deep:labels[key][deep][0 if donor.override else 1].add(donor.kind)
            deep=verified_pixel_key(r,control,counts)
            if not deep or deep not in labels[key]:continue
            manual,auto=labels[key][deep]; choices=manual or auto
            # Preserve the stronger exact-file explanation. If separately
            # verified pixels add a conflicting manual label, abstain.
            if r.reason=='Matches a copy you categorised':
                if not manual or manual=={r.category}:continue
                choices=manual|{r.category}
            if len(choices)==1:
                r.pixel_fallback_category,r.pixel_fallback_reason=r.category,r.reason
                r.category=next(iter(choices));r.reason=PIXEL_MATCH;counts['pixel_labels']+=1
            elif choices:
                r.pixel_fallback_category,r.pixel_fallback_reason=r.category,r.reason
                r.category='Needs review';r.reason=PIXEL_CONFLICT;counts['pixel_conflicts']+=1

def suggest_types(records,cache,control,progress,counts,workers=1):
    from .matching import stable_hash
    # Size then stable sample then full digest, only for candidate copies of manual
    # labels. Unrelated folders/files need no full hashing for this operation.
    donors=[r for r in records if r.override in CATEGORIES and not r.error and r.suffix in IMAGE_EXTS]
    wanted={r.size for r in donors}
    lookup=defaultdict(list); eligible=[]
    for r in records:
        if not r.error and r.suffix in IMAGE_EXTS and r.size in wanted:
            if r.override in CATEGORIES: lookup[r.size].append(r)
            elif not r.is_ref: eligible.append(r)
    sizes={r.size for r in eligible}
    verified={}; labels=defaultdict(set); by_sample=defaultdict(list); candidates=defaultdict(list)
    def hashed(r,sample):
        if sample and not r.sample: counts['label_samples']+=1
        if not sample and not r.digest: counts['label_full_reads']+=1
        try: return stable_hash(r,control,sample)
        except OSError: return None
    if eligible:
        progress('Checking labelled copies',0,len(eligible),'')
        for n in sizes:
            for r in lookup[n]:
                control.check(); key=hashed(r,True)
                if key:by_sample[(n,key)].append(r)
        for i,r in enumerate(eligible):
            control.check()
            if i%128==0:progress('Checking labelled copies',i,len(eligible),'')
            key=hashed(r,True)
            if (r.size,key) in by_sample:candidates[r.size,key].append(r)
        for key,rows in candidates.items():
            for donor in by_sample[key]:
                control.check(); dg=hashed(donor,False)
                if dg:labels[(key[0],dg)].add(donor.override)
            for row in rows:
                control.check(); dg=hashed(row,False)
                if dg:verified[row]=(row.size,dg)
    counts['label_candidates']+=len(eligible)
    pending=[]
    def apply(r,label,reason):
        r.category=label or 'Needs review';r.reason=reason or 'Not enough evidence to suggest a type'
        r.class_version=BASIC;r.category_evidence={};r.scores={};r.visual_scores={};r.confidence=0
        counts['suggested_types' if label else 'unresolved_types']+=1
    for i,r in enumerate(records):
        control.check()
        if i%64==0: progress('Suggesting photo types',i,len(records),'')
        if r.override or r.error or r.suffix not in IMAGE_EXTS or r.is_ref:continue
        if r.class_version not in ('',BASIC,*OLD_BASIC):continue
        if r.class_version==PREVIOUS_BASIC:
            # Only unresolved, potentially sideways pages need another pass.
            # Keep user/model/OCR decisions and reuse all other cached work.
            w,h=r.dimensions
            retry_sideways=(w>h and h>=380 and .56 <= h/max(1,w) <= .91 and not r.camera
                and (r.reason=='Not enough evidence to suggest a type' or
                     r.reason in (PIXEL_MATCH,PIXEL_CONFLICT) and r.pixel_fallback_reason=='Not enough evidence to suggest a type'))
            if not retry_sideways:
                r.class_version=BASIC
        previous=labels.get(verified.get(r),set())
        if len(previous)==1: label=next(iter(previous));reason='Matches a copy you categorised'
        elif previous: label='';reason='Copies have different manual labels';counts['label_conflicts']+=1
        elif r.class_version==BASIC and r.reason in (PIXEL_MATCH,PIXEL_CONFLICT) and r.pixel_fallback_category in CATEGORIES and r.pixel_fallback_reason not in ('Matches a copy you categorised','Copies have different manual labels'):
            label=r.pixel_fallback_category if r.pixel_fallback_category!='Needs review' else '';reason=r.pixel_fallback_reason
            counts['sort_basic_cached']+=1
        elif r.class_version==BASIC and r.reason not in ('Matches a copy you categorised','Copies have different manual labels',PIXEL_MATCH,PIXEL_CONFLICT):
            counts['sort_basic_cached']+=1; continue
        else:
            counts['sort_basic_examined']+=1
            pending.append(r);continue
        apply(r,label,reason)
    if pending:
        # All SQLite work and record mutation remains on the scanner thread.
        # Bound submitted work to 32 at a time; Stop/Pause is checked for
        # each record. CPU choice respects More options and available memory.
        limit=max(1,min(4,workers));counts['sort_basic_workers']=limit
        def classify(r):
            control.check()
            return classify_basic(r)
        progress('Classifying photo types',0,len(pending),'')
        if limit==1:
            for i,r in enumerate(pending):
                apply(r,*classify(r))
                if i%64==0:progress('Classifying photo types',i,len(pending),'')
        else:
            with ThreadPoolExecutor(max_workers=limit) as pool:
                for i in range(0,len(pending),32):
                    control.check()
                    # map retains the input order for deterministic labels.
                    batch=pending[i:i+32]
                    for r,out in zip(batch,pool.map(classify,batch)):
                        control.check();apply(r,*out)
                    progress('Classifying photo types',min(i+32,len(pending)),len(pending),'')
    transfer_identical_pixels(records,control,progress,counts)
    cache.commit()
