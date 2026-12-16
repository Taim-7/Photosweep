"""Use readable text and its layout to resolve close photo-type matches."""
import re

import numpy as np
from PIL import Image

from .text_reading import normal_text, row_count

RECEIPT_FIELDS = (
    r'\breceipt\b|\binvoice\b|فاتور[ةه]|إيصال|ايصال',
    r'\bsubtotal\b|\btotal\b|\bamount\b|إجمال[يى]|اجمال[يى]|المجموع|المبلغ',
    r'\bvat\b|\btax\b|\bgst\b|الضريبة|الضربية|ضريبة',
    r'\bcash\b|\bpaid\b|\bchange due\b|مدفوع|نقد[اً]*|البطاقة',
)
COMPOSER = r'type (?:a |your )?message|send a message|write a message|اكتب رسالة|كتابة رسالة|إرسال رسالة|ارسل رسالة'
CHAT = r'\bchat with\b|\bwhatsapp\b|\bonline\b|last seen|محادثة|متصل الآن|آخر ظهور'
UI_FIELDS = (
    r'\bsettings\b|إعدادات|اعدادات|الإعدادات', r'\baccount\b|الحساب',
    r'\bnetwork\b|الشبكة', r'\bnotifications\b|التنبيهات|الإشعارات',
    r'\bappearance\b|المظهر', r'\bsave changes\b|حفظ التغييرات',
    r'\bupdates?\b|تحديث', r'\bdownload\b|\bupload\b|تنزيل',
    r'\bsign in\b|\blog in\b|تسجيل الدخول', r'\bdisplay\b|العرض',
    r'\bsearch\b|\bhome\b|\bback to\b|بحث|الرئيسية', r'\bprivacy\b|\bpermissions?\b|الخصوصية',
    r'\bstorage\b|\bmanage\b|التخزين|إدارة',
)
ADDRESS = re.compile(r'https?\s*[:/]|\bwww\s*\.|\b\w+\.(?:com|org|net|gov|uk)\b')
NAVIGATION = re.compile(r'\b(?:home|search|back|help|resources|menu|settings)\b|الرئيسية|بحث|القائمة|الإعدادات')
AMOUNT = re.compile(r'(?<!\d)(?:\d{1,3}(?:[,.٬ ]\d{3})+|\d{1,8})[.,٫]\d{2}(?!\d|[.,٫]\d)')
TIME = re.compile(r'(?<!\d)\d{1,2}:\d{2}(?!\d)')


def image_layout(image):
    rgb = np.asarray(image.resize((96, 96), Image.Resampling.BILINEAR), dtype=np.int16)
    dx = np.max(np.abs(rgb[1:, 1:] - rgb[1:, :-1]), axis=2)
    dy = np.max(np.abs(rgb[1:, 1:] - rgb[:-1, 1:]), axis=2)
    flat = float(np.mean((dx <= 2) & (dy <= 2)))
    saturated = float(np.mean(np.ptp(rgb, axis=2) > 35))
    return flat, saturated


def evidence(category, reason):
    return {'category': category, 'reason': reason}


def near(visual, category, distance):
    return visual[category] >= max(visual.values()) - distance


def billing_layout(reading):
    """Count short prices on separate rows, including a detached price column."""
    prices = []
    left, right = [], []
    width, _ = reading.size
    for line in reading.lines:
        if line.confidence < .72:
            continue
        text = normal_text(line.text)
        if len(text) > 46 or not AMOUNT.search(text):
            continue
        words = len(line.words)
        if words > 5:
            continue
        box = line.box
        prices.append(box)
        if not words:
            if box[2] < .29*width:
                left.append(box)
            elif box[0] > .71*width:
                right.append(box)
    return row_count(prices), max(row_count(left), row_count(right))


def categorise(visual, reading, flat, saturated):
    text = reading.text
    lines = reading.credible_lines
    width, height = reading.size
    rows = row_count([line.box for line in lines])
    menu = sum(bool(re.search(pattern, text)) for pattern in UI_FIELDS)
    short = sum(len(line.words) <= 3 for line in lines)
    top = [line.text.casefold() for line in reading.lines if line.confidence >= .72 and line.box[1] < .23*height]
    navigation = set(NAVIGATION.findall(' '.join(top)))
    browser = flat >= .44 and len(navigation) >= 2 and any(ADDRESS.search(value) for value in top)
    times = set(TIME.findall(text))
    left = sum(line.box[0] <= .24*width for line in lines)
    right = sum(line.box[0] >= .28*width and line.box[2] >= .52*width for line in lines)
    # Right-to-left messages can both start near the middle. Their two
    # separate right edges still describe alternating message columns.
    inner_edge = sum(line.box[2] <= .68*width for line in lines)
    outer_edge = sum(line.box[0] >= .35*width and line.box[2] >= .82*width for line in lines)
    rtl_columns = height >= 1.25*width and inner_edge >= 2 and outer_edge >= 2 and len(times) >= 3
    chat_layout = rows >= 4 and flat >= .50 and len(times) >= 2 and (left >= 2 and right >= 2 or rtl_columns)
    if rows >= 2 and (re.search(COMPOSER, text) or
            not browser and (re.search(CHAT, text) and len(times) >= 2 or chat_layout)
            and near(visual, 'Chats', .050)):
        return evidence('Chats', 'Readable messages and chat controls')

    if browser:
        return evidence('Screenshots', 'Address bar at the top of a screen')

    prices, column = billing_layout(reading)
    receipts = [bool(re.search(pattern, text)) for pattern in RECEIPT_FIELDS]
    billing = sum(receipts[1:]) >= 2 and (receipts[2] or near(visual, 'Receipts', .040))
    receipt_layout = receipts[1] and flat >= .50 and (
        column >= 4 or width <= .72*height and prices >= 3 and near(visual, 'Receipts', .045))
    if prices >= 2 and (receipts[0] or billing or receipt_layout):
        return evidence('Receipts', 'Billing labels and prices on separate rows')

    if menu >= 3 and rows >= 3 and short >= len(lines)/2 and flat >= .44:
        return evidence('Screenshots', 'Readable app controls and screen layout')

    if 1 <= rows <= 5:
        big_caption = any((line.box[3]-line.box[1]) >= .035*height and
                          (line.box[2]-line.box[0]) >= .28*width for line in lines)
        caption_band = rows >= 2 and min(line.box[1] for line in lines) >= .65*height
        if big_caption and (saturated >= .44 and flat >= .62 or
                            near(visual, 'Memes & graphics', .026) and (flat >= .35 or caption_band and flat >= .28)):
            return evidence('Memes & graphics', 'Large captions on a graphic layout')
        if caption_band and flat >= .72 and near(visual, 'Memes & graphics', .014):
            return evidence('Memes & graphics', 'Short captions in a poster layout')
        caption_height = max(line.box[3] for line in lines)-min(line.box[1] for line in lines)
        if caption_band and caption_height <= .28*height and near(visual, 'Memes & graphics', .018):
            return evidence('Memes & graphics', 'Captions below a photograph')

    paragraphs = [line for line in lines if (len(line.words) >= 4 or line.letters >= 25)
                  and line.box[2]-line.box[0] >= .16*width]
    body_rows = row_count([line.box for line in paragraphs])
    body_top = min((line.box[1] for line in paragraphs), default=height)
    body_bottom = max((line.box[3] for line in paragraphs), default=0)
    page_text = body_bottom-body_top >= .28*height and body_top <= .55*height
    text_area = sum((x1-x0)*(y1-y0) for x0, y0, x1, y1 in reading.boxes) / (width*height)
    if reading.proof and page_text and body_rows >= 3 and sum(line.letters for line in paragraphs) >= 65:
        # Accept left-aligned English or right-aligned Arabic paragraphs.
        # A few words on separate objects in a photograph are not a page.
        def aligned(edge):
            distances = [line.box[edge]/width for line in paragraphs]
            middle = float(np.median(distances))
            return sum(abs(d-middle) <= .12 for d in distances) >= max(3, .65*len(distances))
        if (aligned(0) or aligned(2)) and near(visual, 'Documents', .020):
            if not (menu >= 2 and near(visual, 'Screenshots', .03)):
                return evidence('Documents', 'Readable, aligned paragraphs across a page')
    if text_area < .040 and flat < .62 and visual['Photos'] >= .112 and near(visual, 'Photos', .012):
        return evidence('Photos', 'Photo details with little document or screen text')
    if rows < 2 and flat < .22 and .006 <= text_area < .07 and visual['Photos'] >= .14 and near(visual, 'Photos', .030):
        return evidence('Photos', 'Small area of text in a textured photo')
    if flat >= .60 and rows >= 3 and near(visual, 'Screenshots', .012) and visual['Screenshots'] >= .145:
        return evidence('Screenshots', 'Screen layout supported by the image model')
    if (row_count(reading.boxes) >= 5 and text_area >= .025 and near(visual, 'Documents', .020)
            and not near(visual, 'Chats', .020) and not near(visual, 'Receipts', .017)):
        return {'unconfirmed_text': 'Documents'}
    return {}
