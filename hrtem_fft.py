"""Raw HRTEM image calibration, FFT calculation and display mapping."""
import asyncio
import io
import math
import re
from xml.etree import ElementTree

import numpy as np
from PIL import Image
from scipy.fft import fft2, fftshift

from engine import _ocr

MAX_ROI = 2048
PREVIEW_SIZE = 512
UNITS = {'m': 1e9, 'mm': 1e6, 'µm': 1e3, 'μm': 1e3, 'um': 1e3,
         'nm': 1, 'pm': .001, 'å': .1, 'Å': .1, 'a': .1}


def calibrated_value(value, unit):
    try:
        number = float(value) * UNITS.get(unit.strip().lower(), math.nan)
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, TypeError, AttributeError):
        return None


def xml_scale(text):
    if isinstance(text, bytes):
        text = text.decode('utf-8', 'replace')
    if not isinstance(text, str) or len(text) > 2_000_000:
        return None
    try:
        root = ElementTree.fromstring(text.strip('\x00 \n\t\r'))
    except (ElementTree.ParseError, ValueError):
        return None
    if root.tag.split('}')[-1] == 'OME':
        images = root.findall('{*}Image')
        nodes = images[0].findall('{*}Pixels') if len(images) == 1 else []
        if len(nodes) != 1:
            return None
        node = nodes[0]
        size = [calibrated_value(node.get('PhysicalSize' + axis),
                                 node.get('PhysicalSize' + axis + 'Unit', 'µm')) for axis in 'XY']
        label = 'OME-TIFF'
    else:
        vendor = root.findtext('.//{*}ApplicationSoftware') or ''
        node = root.find('.//{*}PixelSize')
        if 'velox' not in vendor.lower() or node is None:
            return None
        size = []
        for axis in 'XY':
            coord = node.find('{*}' + axis)
            if coord is None:
                return None
            size.append(calibrated_value(coord.findtext('{*}Value') or coord.text,
                                         coord.findtext('{*}Unit') or coord.get('unit') or node.findtext('{*}Unit')))
        label = 'Velox'
    if all(size) and math.isclose(*size, rel_tol=1e-5):
        return size[0], label
    return None


def load_frame(data, page):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 32_000_000 or max(image.size) > 8192:
            raise ValueError('原图超过 3200 万像素或单边超过 8192 px。')
        count = getattr(image, 'n_frames', 1)
        first_ome = getattr(image, 'tag_v2', {}).get(270)
        image.seek(page)
        if image.width * image.height > 32_000_000 or max(image.size) > 8192:
            raise ValueError('该页超过 3200 万像素或单边超过 8192 px。')
        tags = getattr(image, 'tag_v2', {})
        metadata = xml_scale(tags.get(270)) or xml_scale(tags.get(34683))
        if not metadata and page and isinstance(first_ome, str) and 'OME' in first_ome[:512]:
            metadata = xml_scale(first_ome)
        high_depth = image.mode in ('I', 'F') or image.mode.startswith('I;16')
        if high_depth:
            raw = np.asarray(image).copy()
            finite = raw[np.isfinite(raw)]
            if not len(finite):
                raise ValueError('图像没有有效像素。')
            low, high = np.percentile(finite, (1, 99.9))
            if high <= low:
                low, high = finite.min(), finite.max()
            mapped = np.nan_to_num(np.clip((raw.astype(np.float32) - low) * (255 / max(high-low, 1e-12)), 0, 255))
            preview = Image.fromarray(mapped.astype(np.uint8))
        else:
            preview = image.convert('L')
            raw = np.asarray(preview).copy()
    return raw, preview, count, metadata


def bar_candidates(image):
    sample = image.copy()
    sample.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    pixels = np.asarray(sample)
    h, w = pixels.shape
    candidates = {}
    for start, stop in ((int(h*.74), h), (0, int(h*.22))):
        for y in range(start, stop):
            row = pixels[y]
            for light in (True, False):
                mask = row >= 218 if light else row <= 38
                edges = np.diff(np.r_[False, mask, False].astype(np.int8))
                for left, right in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                    length = right-left
                    if not w*.045 <= length <= w*.50 or left == 0 or right == w:
                        continue
                    key = (round(left/4), round(right/4), light, start)
                    candidates.setdefault(key, []).append((length, y, left, right))
    ranked = []
    for (_, _, light, _), rows in candidates.items():
        if len(rows) < 2:
            continue
        positions = np.array(rows)
        best = max(rows)
        if not any(abs(row[1]-best[1]) <= 3 and row is not best for row in rows):
            continue
        _, y, left, right = best
        height = max(1, min(int(h*.012), int(np.sum(np.abs(positions[:,1]-y) < h*.017))))
        top, bottom = max(0, y-height-3), min(h, y+height+4)
        around = np.r_[pixels[top:y-height, left:right].ravel(), pixels[y+height+1:bottom,left:right].ravel()]
        if around.size and (255-np.median(around) if light else np.median(around)) < 60:
            continue
        ranked.append((len(rows)*min(best[0],w*.22), y, left, right, height))
    ranked.sort(reverse=True)
    picked = []
    for _, y, left, right, height in ranked:
        if any(abs(y-old[0]) < h*.018 and abs(left-old[1]) < w*.02 and abs(right-old[2]) < w*.02 for old in picked):
            continue
        picked.append((y, left, right, height))
        if len(picked) == 5:
            break
    return sample, picked


def detect_real_bar(image):
    sample, candidates = bar_candidates(image)
    w, h = sample.size
    fallback = None
    for y, left, right, thick in candidates:
        endpoints = [float(left*image.width/w), float(y*image.height/h),
                     float(right*image.width/w), float(y*image.height/h)]
        if fallback is None:
            fallback = endpoints
        margin = max(12, int((right-left)*.23))
        for top, bottom in ((max(0, y-int(h*.08)), max(0, y-thick)),
                            (min(h, y+thick+1), min(h, y+int(h*.08)))):
            if bottom-top < 8:
                continue
            crop = sample.crop((max(0,left-margin), top, min(w,right+margin), bottom))
            crop = crop.resize((crop.width*2,crop.height*2), Image.Resampling.BICUBIC)
            try:
                text = asyncio.run(_ocr(crop)).strip()
            except Exception:
                return fallback, None
            match = re.fullmatch(r'(\d+(?:[.,]\d+)?)(nm|[µμu]m|pm|[ÅÅA])', re.sub(r'\s+', '', text), re.I)
            if match:
                value = calibrated_value(match[1].replace(',', '.'),match[2])
                if value:
                    return endpoints, value
    return fallback, None


def compute_spectrum(raw, roi, hann=True, preview=False):
    x, y, width, height = roi
    if min(width,height) < 4 or max(width,height) > MAX_ROI:
        raise ValueError('FFT 选区每边须在 4–2048 px 之间。')
    data = raw[y:y+height,x:x+width].astype(np.float64)
    if data.shape != (height, width) or not np.isfinite(data).all():
        raise ValueError('选区超出原图，或含有无效像素。')
    step = min(min(width,height)//4, math.ceil(max(width,height)/PREVIEW_SIZE)) if preview else 1
    if step > 1:
        rows,cols = height//step,width//step
        data = data[:rows*step,:cols*step].reshape(rows,step,cols,step).mean(axis=(1,3))
    data -= data.mean()
    if hann:
        data *= np.hanning(data.shape[0])[:,None] * np.hanning(data.shape[1])[None,:]
    size = 1 << (max(data.shape)-1).bit_length()
    power = np.abs(fftshift(fft2(data,s=(size,size))))**2
    maximum = power.max()
    if not maximum:
        raise ValueError('选区没有灰度变化。')
    levels = np.rint(np.log1p(power*(1e6/maximum))*(255/np.log1p(1e6))).astype(np.uint8)
    return power, levels


def show_levels(levels, background):
    histogram = np.bincount(levels.ravel(), minlength=256)
    black = min(254, int(np.searchsorted(histogram.cumsum(), levels.size*background/100))) if background else 0
    lut = np.rint(np.clip((np.arange(256)-black)*255/(255-black),0,255)).astype(np.uint8)
    return Image.fromarray(lut[levels])


def display_bar(pixel_nm, image_size):
    if not pixel_nm or not math.isfinite(pixel_nm) or pixel_nm <= 0:
        return None
    target = .28/pixel_nm
    if not math.isfinite(target) or target <= 0:
        return None
    decade = 10**math.floor(math.log10(target))
    value = max(v for v in (decade,2*decade,5*decade) if v <= target)
    length = value * pixel_nm * image_size
    padding = image_size*.04
    return [image_size-padding-length,image_size-padding,image_size-padding,image_size-padding,value]

