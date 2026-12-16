"""Validation shared by fresh and cached image metadata."""
from datetime import datetime
import math
import re
from xml.etree import ElementTree


EDIT_SOFTWARE = re.compile(
    r'photoshop|lightroom|snapseed|gimp|canva|picsart|pixelmator|affinity|luminar|darktable|paint[ .]net'
    r'|facetune|faceapp|airbrush|beautyplus|youcam|meitu|remini|polarr|afterlight|beautycam|vsco'
    r'|\b(?:b612|snow|soda|ulike)\b',
    re.I,
)
NO_EDIT_METADATA = 'checked'
EDIT_METADATA_VERSION = 'edit-metadata-2'
_EDITING_SOFTWARE = 0xA43B
_SOURCE_TYPE = '{http://iptc.org/std/Iptc4xmpExt/2008-02-29/}DigitalSourceType'
_CREATOR_TOOL = '{http://ns.adobe.com/xap/1.0/}CreatorTool'
_SOFTWARE_AGENT = '{http://ns.adobe.com/xap/1.0/sType/ResourceEvent#}softwareAgent'
_IMAGE_EDITOR = '{http://cipa.jp/exif/1.0/}ImageEditingSoftware'
_RDF_RESOURCE = '{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource'
_CAMERA_RAW = '{http://ns.adobe.com/camera-raw-settings/1.0/}'
_RAW_ADJUSTMENTS = ('Saturation', 'Vibrance', 'Exposure2012', 'Contrast2012', 'Highlights2012',
                    'Shadows2012', 'Whites2012', 'Blacks2012', 'Clarity2012', 'Dehaze')
_EDITED_SOURCES = {
    'minorHumanEdits', 'humanEdits', 'algorithmicallyEnhanced', 'compositeWithTrainedAlgorithmicMedia',
}


def capture_time(value) -> str:
    if isinstance(value, bytes):
        value = value.decode('ascii', errors='replace')
    if not isinstance(value, str):
        return ''
    value = value.strip(' \t\r\n\x00')
    if not re.fullmatch(r'[0-9]{4}:[0-9]{2}:[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}', value):
        return ''
    try:
        datetime.strptime(value, '%Y:%m:%d %H:%M:%S')
    except ValueError:
        return ''
    return value


def camera_ifd(exif):
    try:
        return exif.get_ifd(34665)
    except (OSError, KeyError, TypeError, ValueError, SyntaxError, OverflowError):
        return {}


def editing_metadata(image, exif, camera_tags):
    """Keep a short edit clue from EXIF or XMP, without saving the packet."""
    editor = camera_tags.get(_EDITING_SOFTWARE) or exif.get(_EDITING_SOFTWARE)
    if isinstance(editor, bytes):
        editor = editor.decode('utf8', 'replace')
    if isinstance(editor, str) and editor.strip(' \r\n\t\x00'):
        return 'Image editing software in EXIF'

    packet = (image.info.get('xmp') or image.info.get('XML:com.adobe.xmp')
              or getattr(image, 'tag_v2', {}).get(700))
    if not isinstance(packet, (str, bytes)) or not 0 < len(packet) <= 256 * 1024:
        return NO_EDIT_METADATA
    if isinstance(packet, bytes):
        packet = packet.decode('utf-8-sig', 'replace')
    if '<!DOCTYPE' in packet or '<!ENTITY' in packet:
        return NO_EDIT_METADATA
    try:
        root = ElementTree.fromstring(packet.strip(' \r\n\t\x00\ufeff'))
    except (ElementTree.ParseError, ValueError):
        return NO_EDIT_METADATA
    for node in root.iter():
        for setting in ('HasSettings', 'HasCrop', 'ConvertToGrayscale'):
            tag = _CAMERA_RAW+setting
            value = node.text if node.tag == tag else node.get(tag, '')
            if isinstance(value, str) and value.strip().casefold() in {'true', '1'}:
                return 'Image adjustments in XMP'
        for setting in _RAW_ADJUSTMENTS:
            tag = _CAMERA_RAW+setting
            value = node.text if node.tag == tag else node.get(tag)
            try:
                adjustment = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(adjustment) and abs(adjustment) > .000001:
                return 'Image adjustments in XMP'
        if node.tag == _SOURCE_TYPE:
            source = node.get(_RDF_RESOURCE) or node.text or ''
        else:
            source = node.get(_SOURCE_TYPE, '')
        if source.strip().rsplit('/', 1)[-1] in _EDITED_SOURCES:
            return 'Edited image source in XMP'
        if node.get(_IMAGE_EDITOR) or node.tag == _IMAGE_EDITOR and ''.join(node.itertext()).strip():
            return 'Image editing software in XMP'
        for tag in (_CREATOR_TOOL, _SOFTWARE_AGENT):
            value = (node.text or '') if node.tag == tag else node.get(tag, '')
            if EDIT_SOFTWARE.search(value):
                return 'Editing app in XMP'
    return NO_EDIT_METADATA
