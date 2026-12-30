"""Optional on-device reading. Only short typed evidence is retained, not image text."""
from pathlib import Path
from collections import defaultdict
import importlib.util
import re
import warnings
import unicodedata
import numpy as np
from PIL import Image,ImageFilter
from .domain import IMAGE_EXTS,Cancelled,LOCAL_TEXT_FILES
from .processing import available_memory,MIB
from .sorting_evidence import image_layout,billing_layout,RECEIPT_FIELDS,UI_FIELDS,ADDRESS,NAVIGATION,TIME,AMOUNT
from .text_reading import TextReader,rgb_preview,row_count,normal_text

VERSION='local-paddle-reading-3'
CAMERA_VERSION='local-paddle-camera-guard-3'
READING_OLD='local-paddle-reading-1'
READING_PREVIOUS='local-paddle-reading-2'
CAMERA_PREVIOUS='local-paddle-camera-guard-2'
CAMERA_REASONS={'Camera capture information and photographic detail','Camera exposure information and photographic detail'}
CAMERA_REVIEW='Possible receipt photographed by a camera'
MODELS=LOCAL_TEXT_FILES
REASONS={'Receipts':'Receipt heading, billing fields and prices read from the image',
         'Screenshots':'Screen controls and a status or address bar read from the image',
         'Documents':'Aligned paragraphs read across a paper-like page'}
def available(models):
    try:return all((Path(models)/n).is_file() for n in MODELS) and importlib.util.find_spec('onnxruntime') is not None
    except (ImportError,ValueError,OSError):return False

def candidate(record):
    if not record.thumb or min(record.dimensions)<220 or record.animated:return False
    try:
        with Image.open(record.thumb) as im:
            rgb=im.convert('RGB'); flat,sat=image_layout(rgb)
            aspect=record.width/max(1,record.height)
            # Folds, shadows, small print and camera backgrounds lower the
            # old flatness score, even on clear receipts. On narrow images use
            # a text-density check rather than ruling them out by flatness.
            if flat<.34 and not (.12<=flat and aspect<.84):return False
            g=rgb.convert('L'); a=np.asarray(g,dtype=np.int16)
            contrast=a-np.asarray(g.filter(ImageFilter.BoxBlur(6)),dtype=np.int16)
            density=float(np.mean(np.abs(contrast)>20))
            # A nearly uniform picture, even if perfectly flat, contains no readable layout.
            if not .009<density<.42: return False
            if flat>=.34: return True
            # The expensive OCR reading remains the evidence; this gate only
            # avoids reading blank or almost textureless narrow photos.
            return density>.028
    except (OSError,ValueError):return False

TRANSACTION = re.compile(
    r'\b(?:tax invoice|cash sale|vat receipt|receipt (?:no|number)|invoice (?:no|number)|'
    r'transaction (?:no|id|number)|auth(?:orisation|orization)? code|payment method|customer copy|'
    r'goods and services tax|change due)\b|'
    r'فاتور[ةه]\s+ضريبي[ةه]|رقم\s+(?:الفاتور[ةه]|الإيصال|الايصال|الطلب|العملي[ةه])|'
    r'الرقم\s+الضريبي|طريق[ةه]\s+الدفع|نسخ[ةه]\s+(?:العميل|الزبون)')
EDUCATION = re.compile(r'\b(?:worksheet|exercise|practice question|worked example|calculate the|sample invoice|sample receipt|mock invoice|mock receipt)\b|احسب|تمرين|نموذج\s+(?:فاتور[ةه]|إيصال)|مثال\s+(?:محلول|تدريبي)')

ARABE=re.compile(r'[\u0621-\u064a]')
def normal(s):
    s=normal_text(s)
    s=''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in s)
    return s.translate(str.maketrans({'أ':'ا','إ':'ا','آ':'ا','ٱ':'ا','ى':'ي','ی':'ي','ة':'ه','ک':'ك','٫':'.','٬':','}))
def words_regex(*words): return re.compile(r'(?<![\u0621-\u064a])(?:'+ '|'.join(words) + r')(?![\u0621-\u064a])')
HEADER_ITEMS=(
words_regex(r'(?:اسم\s+)?(?:ال)?صنف',r'الاصناف',r'الوصف',r'البيان',r'(?:اسم\s+)?المنتج',r'اسم\s+الماده',r'اسم\s+الخدمه'),
words_regex(r'(?:ال)?كميه',r'(?:ال)?عدد',r'عدد\s+القطع'),
words_regex(r'(?:ال)?سعر',r'سعر\s+الوحده',r'(?:ال)?قيمه',r'المبلغ\s+بالجنيه',r'تكلفه\s+الخدمه',r'قيمه\s+الشحن'),
)
TOTAL=words_regex(r'(?:ال)?اجمالي',r'المجموع',r'الصافي',r'صافي\s+(?:الحساب|المبلغ|الفاتوره|الشحن)',r'(?:المبلغ\s+)?المطلوب',r'(?:المبلغ\s+)?المستحق')
ISSUED=words_regex(r'(?:رقم|(?:ال)?مسلسل)\s+(?:الطلب|الفاتوره|الايصال|العمليه|المعامله|(?:امر\s+)?البيع)',r'(?:ال)?فاتوره(?:\s+(?:ضريبيه|بيع|شراء))?',r'(?:ال)?ايصال(?:\s+(?:دفع|استلام|بيع))?',r'الرقم\s+الضريبي',r'رقم\s+التسجيل\s+الضريبي')
TENDER=words_regex(r'(?:ال)?مدفوع',r'المدفوعات',r'(?:نقدا|نقدي|نقديه)',r'الباقي',r'طريقه\s+الدفع',r'بطاقه\s+(?:الدفع|بنكيه|ائتمانيه)',r'فيزا',r'الضريبه',r'القيمه\s+المضافه')
NOT_RECEIPT=words_regex(r'تمرين',r'تدريب',r'احسب',r'اختبار',r'امتحان',r'مساله',r'قائمه\s+الاسعار',r'قائمه\s+الطعام',r'عرض\s+سعر',r'عرض\s+اسعار',r'تسعيره',r'تقرير\s+الحسابات',r'ميزانيه',r'مثال\s+(?:محلول|تدريبي)',r'نموذج\s+(?:فاتوره|ايصال)')
DATE=re.compile(r'(?<!\d)(?:(?:20\d{2}|19\d{2})[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])|(?:0?[1-9]|[12]\d|3[01])[-/.](?:0?[1-9]|1[0-2])[-/.](?:20\d{2}|19\d{2}|\d{2}))(?!\d)')
CLOCK=re.compile(r'(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?:[:][0-5]\d)?(?!\d)')
MONEY=re.compile(r'(?<!\d)\d{1,6}(?:[.,]\d{2,3})(?!\d|[.,]\d)')
CURRENCY=r'(?:جنيه|ريال|درهم|دينار|ليره|ج\.?م|ر\.?س|د\.?ك|EGP|SAR|AED|KD|USD|LE|[£$€])'
AMOUNTONLY=re.compile(r'^\s*(?:'+CURRENCY+r'\s*)?\d{1,7}(?:[.,]\d{1,3})?\s*(?:'+CURRENCY+r')?\s*$',re.I)

def arabic_table_receipt(reading):
    w,h=reading.size
    lines=[(normal(l.text),l) for l in reading.lines if l.confidence>=.76]
    rtl=sum(len(ARABE.findall(s)) for s,l in lines)
    if not lines or rtl<20 or w/max(h,1)>.88:return False
    text=' '.join(s for s,_ in lines)
    if EDUCATION.search(text) or NOT_RECEIPT.search(text): return False
    markers=[]
    for s,l in lines:
        hit={i for i,rx in enumerate(HEADER_ITEMS) if rx.search(s)}
        if hit and l.box[1]<.78*h:markers.append((hit,l.box))
    # It must have at least two distinct table headings on one horizontal
    # band, and a price/value column. Adjacent separate OCR boxes count.
    candidates=[]
    for seed,box in markers:
        same=[(k,b) for k,b in markers if abs((b[1]+b[3]-box[1]-box[3])/2)<.065*h]
        kinds=set().union(*(k for k,_ in same))
        if 2 in kinds and len(kinds)>=2:
            y=max(b[3] for _,b in same)
            candidates.append((len(kinds),y))
    totals=[l.box for s,l in lines if TOTAL.search(s)]
    issued=bool(ISSUED.search(text))
    paid=bool(TENDER.search(text))
    date=bool(DATE.search(text));clock=bool(CLOCK.search(text))
    numeric=[l.box for s,l in lines if AMOUNTONLY.match(s)]
    decimal=[l.box for s,l in lines if MONEY.search(s) and not DATE.fullmatch(s)]
    # Require several amount rows below the table header, aligned to a price
    # column. Numbers that are simply in headings or dates do not count.
    for num,y in candidates:
        if not any(b[1]>=y+.025*h for b in totals):continue
        below=[b for b in numeric if b[1]>y]
        dec=[b for b in decimal if b[1]>y]
        column=max((row_count([other for other in below if abs((other[0]+other[2]-b[0]-b[2])/2)<.08*w]) for b in below),default=0)
        decrows=row_count(dec)
        numrows=row_count(below)
        if not (issued or (date and clock) or (date and paid)):continue
        if num==3:
            enough=(decrows>=3 or column>=3 and numrows>=4)
        else:
            enough=(issued and decrows>=3 and column>=2) or (date and clock and paid and column>=4 and numrows>=5)
        if enough:return True
    return False


def stronger_receipt(reading,img):
    # Fiscal labels alone are also found in menus, textbooks and spreadsheets.
    # For photographed paper require several confidently read lines, repeated
    # prices, a settlement label, and additional transaction/column evidence.
    if arabic_table_receipt(reading): return True
    width,height=reading.size
    if width/max(1,height)>=.84:return False
    text=reading.text
    if EDUCATION.search(text):return False
    credible=reading.credible_lines
    if len(credible)<6 or row_count([line.box for line in credible])<5:return False
    prices,column=billing_layout(reading)
    heading,total,tax,paid=[bool(re.search(pattern,text)) for pattern in RECEIPT_FIELDS]
    if prices<3 or not total:return False
    top=' '.join(normal_text(line.text) for line in reading.lines if line.confidence>=.78 and line.box[1]<.45*height)
    titled=bool(re.search(RECEIPT_FIELDS[0],top))
    transaction=bool(TRANSACTION.search(text))
    return ((titled and (transaction or tax or paid) and (column>=3 or prices>=5 or transaction))
            or (transaction and (tax or paid) and (column>=3 or prices>=5))
            or (tax and paid and column>=4 and prices>=5))

def decide(reading,img):
    flat,sat=image_layout(img);width,height=reading.size;text=reading.text
    credible=reading.credible_lines;rows=row_count([l.box for l in credible])
    short=sum(len(l.words)<=3 for l in credible);prices,column=billing_layout(reading)
    receipts=[bool(re.search(pattern,text)) for pattern in RECEIPT_FIELDS]
    menu=sum(bool(re.search(pattern,text)) for pattern in UI_FIELDS)
    top=[l.text.casefold() for l in reading.lines if l.confidence>=.80 and l.box[1]<.15*height]
    nav=set(NAVIGATION.findall(' '.join(top)))
    browser=flat>.44 and len(nav)>=2 and any(ADDRESS.search(t) for t in top)
    status=any(TIME.search(t) for t in top)
    rgb=np.asarray(img.resize((128,128)).convert('RGB'))
    white=float((rgb.min(axis=2)>207).mean());aspect=width/height
    # Read a receipt-specific heading and several across-row amounts. Menus and
    # general financial reports have prices but no corroborating receipt fields.
    if stronger_receipt(reading,img) or (not EDUCATION.search(text) and aspect<.86 and flat>.44 and prices>=3 and receipts[0] and
            (receipts[1] or receipts[3]) and (receipts[2] or receipts[3] or column>=3)):
        return 'Receipts'
    if browser or (status and menu>=4 and rows>=4 and short>=len(credible)*.65 and flat>=.45 and sat>.016):
        return 'Screenshots'
    paras=[l for l in credible if (len(l.words)>=5 or l.letters>=29) and l.box[2]-l.box[0]>.20*width]
    span=(max([l.box[3] for l in paras],default=0)-min([l.box[1] for l in paras],default=height))/height
    alignment=0
    if paras:
        alignment=max(sum(abs(l.box[edge]-np.median([m.box[edge] for m in paras]))<.075*width for l in paras)/len(paras) for edge in (0,2))
    if white>.72 and flat>.44 and sat<.07 and len(paras)>=5 and span>.40 and alignment>=.75:
        return 'Documents'
    return ''

def camera_candidate(record):
    # Only optional reading; a narrow, fairly flat photograph may be paper.
    return record.width/max(1,record.height)<.84 and candidate(record)

def camera_needs_review(reading,img):
    # Never label a camera image as a receipt merely from its shape or a
    # single keyword. Repeated amounts, fiscal language and several
    # reliably read lines are enough to withhold the automatic Photos label.
    width,height=reading.size
    flat,_=image_layout(img)
    if width/max(1,height)>=.84 or flat<.34:return False
    trustworthy=reading.credible_lines
    if len(trustworthy)<6 or row_count([line.box for line in trustworthy])<5:return False
    if not any(re.search(pattern,reading.text) for pattern in RECEIPT_FIELDS):return False
    amounts=[line.box for line in reading.lines if line.confidence>=.75 and len(line.text)<120 and AMOUNT.search(normal_text(line.text))]
    return row_count(amounts)>=3

def exact_reading_keys(selected,control,progress,counts):
    """Shortlist only equal-sized OCR candidates; verify their full bytes.
    Keep camera/context decisions separate. A thumbnail, same size or partial
    hash alone never authorises reusing a category decision.
    """
    from .matching import stable_hash,SAMPLE_LIMIT
    sizes=defaultdict(list)
    for r,camera in selected:
        sizes[(r.size,camera)].append(r)
    possible=sum(len(rows) for rows in sizes.values() if len(rows)>1)
    if not possible:return {}
    progress('Checking identical text images',0,possible,'')
    result={};done=0
    for (size,camera),rows in sizes.items():
        if len(rows)<2:continue
        samples=defaultdict(list)
        for r in rows:
            control.check();done+=1
            try:
                value=stable_hash(r,control,sample=True,force=True)
                counts['ocr_duplicate_sample_checks']+=1
                if value:samples[value].append(r)
            except OSError:
                # A changing/unreadable file must not learn from another one.
                pass
            if done%64==0:progress('Checking identical text images',done,possible,'')
        for sample,matched in samples.items():
            if len(matched)<2:continue
            verified=defaultdict(list)
            for r in matched:
                control.check()
                try:
                    # For small files stable_hash already read the entire file,
                    # not just a sample. Larger matches require a complete hash.
                    dg=sample if size<=SAMPLE_LIMIT else stable_hash(r,control,force=True)
                    if size>SAMPLE_LIMIT:counts['ocr_duplicate_full_checks']+=1
                    if r.current():verified[dg].append(r)
                except OSError:pass
            for digest,twins in verified.items():
                if len(twins)>1:
                    for r in twins:result[r]=(size,digest,camera)
    progress('Checking identical text images',possible,possible,'')
    return result

def read_unknowns(records,models,control,progress,counts,workers):
    # Only the optional model-free/organise mode calls this; existing full
    # vision classifier, duplicate search and manual labels are untouched.
    if not available(models):
        counts['ocr_unavailable']+=1;return
    selected=[]
    def old_receipt(r):
        return r.text_sort_stamp==READING_OLD and r.text_sort_category=='Receipts' and r.reason==REASONS['Receipts']
    def eligible(r):
        return (not r.error and not r.override and not r.is_ref and r.analysed and
                r.suffix in IMAGE_EXTS and (r.kind in ('Needs review','Documents') or old_receipt(r)) and
                r.reason not in ('Copies have different manual labels','Matches a copy you categorised',
                                 'Same image pixels as a labelled copy','Images with identical pixels have conflicting labels'))
    def apply(r,value,*,camera=False):
        if camera and value=='Needs review':
            r.category=value;r.reason=CAMERA_REVIEW;counts['ocr_camera_review']+=1
        elif value in REASONS:
            r.category=value;r.reason=REASONS[value];counts['ocr_labels']+=1
    def camera_record(r):
        return (not r.error and not r.override and not r.is_ref and r.analysed and
                r.suffix in IMAGE_EXTS and r.kind=='Photos' and r.reason in CAMERA_REASONS)
    def propagate_camera_review():
        # An exact verified pixel-copy may have inherited an automatic Photos
        # suggestion before OCR ran. Withhold it too, unless someone assigned
        # a manual category to those same verified pixels. Do not infer a new
        # label for merely similar images.
        evidence={r.label_pixel_hash for r in records if r.label_pixel_hash and
                  r.reason in (CAMERA_REVIEW,REASONS['Receipts']) and not r.override and not r.error and r.current()}
        manual={r.label_pixel_hash for r in records if r.label_pixel_hash and r.override and not r.error and r.current()}
        if not evidence:return
        for r in records:
            control.check()
            if (not r.override and not r.is_ref and not r.error and r.kind=='Photos' and
                r.reason=='Same image pixels as a labelled copy' and r.label_pixel_hash in evidence-manual and r.current()):
                r.category='Needs review';r.reason=CAMERA_REVIEW
                r.text_sort_stamp=CAMERA_VERSION;r.text_sort_category='Needs review'
                counts['ocr_camera_pixel_review']+=1
    for i,r in enumerate(records):
        control.check()
        camera=camera_record(r)
        if not r.override and not r.error and not r.is_ref and (
            (r.text_sort_stamp in (VERSION,READING_OLD,READING_PREVIOUS,CAMERA_PREVIOUS,CAMERA_VERSION) and not old_receipt(r)
             and r.text_sort_category in REASONS and r.reason==REASONS[r.text_sort_category]) or
            (r.text_sort_stamp==CAMERA_VERSION and r.reason==CAMERA_REVIEW)):
            counts['ocr_cached']+=1;counts['ocr_retained']+=1;continue
        if not (camera or eligible(r)):continue
        stamp=CAMERA_VERSION if camera else VERSION
        # The additional proof is intentionally restricted to narrow receipt-
        # shaped images. Do not re-read wide images or established documents on
        # every upgrade merely to refresh a classifier version.
        if (r.text_sort_stamp in (READING_PREVIOUS,CAMERA_PREVIOUS)
                and (r.width/max(1,r.height)>.88 or r.kind=='Documents')
                and not old_receipt(r)):
            r.text_sort_stamp=stamp
            counts['ocr_cached']+=1
            continue
        if r.text_sort_stamp==stamp:
            counts['ocr_cached']+=1;apply(r,r.text_sort_category,camera=camera);continue
        if i%64==0:progress('Checking which images contain text',i,len(records),'')
        if (camera_candidate(r) if camera else candidate(r)):
            selected.append((r,camera))
            if camera:counts['ocr_camera_candidates']+=1
        else:
            r.text_sort_stamp=stamp;r.text_sort_category='';counts['ocr_skipped_layout']+=1
    counts['ocr_candidates']+=len(selected)
    if not selected:
        propagate_camera_review()
        return
    # Setup is isolated in the worker. If the optional runtime fails to load,
    # preserve the already finished basic scan; the next attempt can retry.
    progress('Starting text recognition',0,0,'Reading stays on this computer')
    try:reader=TextReader(models,threads=max(1,min(4,workers)),device='cpu')
    except Exception:
        counts['ocr_unavailable']+=1;return
    shared_keys=exact_reading_keys(selected,control,progress,counts)
    decisions={}
    progress('Reading text in uncertain images',0,len(selected),'Estimating time after the first images')
    consecutive_failures=0
    for i,(r,camera) in enumerate(selected):
        control.check()
        try:
            if not r.current():continue
            key=shared_keys.get(r)
            reused=key is not None and key in decisions
            if reused:
                value=decisions[key]
                counts['ocr_exact_reused']+=1
            else:
                # Never ask Pillow to decode a huge source for this optional pass.
                max_pixels=min(28_000_000,max(0,(available_memory()-384*MIB)//12))
                if r.width*r.height>max_pixels:
                    counts['ocr_skipped_large']+=1;continue
                from .orientation import read_image
                im=rgb_preview(read_image(r.path,preview_side=1200),1200)
                if min(im.size)<64:continue
                reading=reader.read(im,limit=32)
                control.check()
                if not r.current():continue
                if camera:
                    value='Receipts' if stronger_receipt(reading,im) else 'Needs review' if camera_needs_review(reading,im) else ''
                    counts['ocr_camera_checked']+=1
                else:
                    value=decide(reading,im)
                if key is not None:decisions[key]=value
                counts['ocr_checked']+=1
            if not r.current():continue
            if camera and value=='Receipts':counts['ocr_camera_receipts']+=1
            # Re-evaluate older automatic receipt labels once. This avoids
            # carrying a previously mistaken worksheet label forward forever.
            # Manual labels and unavailable/failed readings remain untouched.
            if old_receipt(r) and not value:
                r.category='Needs review';r.reason='Not enough evidence to suggest a type'
                counts['ocr_receipt_rechecked']+=1
            r.text_sort_stamp=CAMERA_VERSION if camera else VERSION;r.text_sort_category=value
            consecutive_failures=0; apply(r,value,camera=camera)
        except Cancelled:raise
        except Exception:
            counts['ocr_failures']+=1;consecutive_failures+=1
            # A broken native runtime/model must not delay thousands of files.
            if consecutive_failures>=3:
                counts['ocr_unavailable']+=1;break
        finally:
            progress('Reading text in uncertain images',i+1,len(selected),'Only category decisions are retained')
    propagate_camera_review()
