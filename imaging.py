
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps


def image(raw):
    original = Image.open(BytesIO(raw))
    if original.mode in ('I', 'F') or original.mode.startswith('I;16'):
        pixels = np.asarray(original, dtype=np.float32)
        valid = pixels[np.isfinite(pixels)]
        if valid.size:
            low, high = np.percentile(valid, [0.5, 99.5])
            if high > low:
                pixels = np.clip((pixels - low) * 255 / (high - low), 0, 255)
        return Image.fromarray(np.nan_to_num(pixels).astype('uint8')).convert('RGB')
    return original.convert('RGB')


def pixel_size(raw):
    source = Image.open(BytesIO(raw))
    tags = getattr(source, 'tag_v2', {})
    description = str(tags.get(270, ''))
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(description)
    except ET.ParseError:
        units = dict(line.split('=',1) for line in description.splitlines() if '=' in line)
        factor = {'nm':1, 'um':1000, 'µm':1000, 'μm':1000}.get(units.get('unit'))
        if factor and 'ImageJ' in units:
            x, y = float(tags.get(282, 0)), float(tags.get(283, 0))
            if min(x, y) > 0 and np.isfinite([x, y]).all():
                return [factor/x, factor/y]
        return None
    pixels = root.find('.//{*}Pixels')
    if pixels is None:
        return None
    factors = {'nm': 1, 'µm': 1000, 'μm': 1000, 'um': 1000, 'mm': 1e6, 'm': 1e9}
    try:
        x = float(pixels.get('PhysicalSizeX')) * factors[pixels.get('PhysicalSizeXUnit', 'µm')]
        y = float(pixels.get('PhysicalSizeY')) * factors[pixels.get('PhysicalSizeYUnit', 'µm')]
    except (KeyError, TypeError, ValueError):
        return None
    return [x, y] if min(x, y) > 0 and np.isfinite([x, y]).all() else None


def register(reference, moving):
    def features(frame):
        factor = min(1, 1400 / max(frame.size))
        resized = frame.resize(tuple(max(1, round(n * factor)) for n in frame.size))
        gray = np.asarray(ImageOps.autocontrast(resized.convert('L')))
        detector = cv2.SIFT_create(nfeatures=3500)
        return factor, *detector.detectAndCompute(gray, None)

    ref_factor, ref_keys, ref_desc = features(reference)
    mov_factor, mov_keys, mov_desc = features(moving)
    if ref_desc is None or mov_desc is None:
        raise ValueError('图像中没有足够的可匹配特征')
    pairs = cv2.BFMatcher().knnMatch(mov_desc, ref_desc, k=2)
    good = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < 0.77 * pair[1].distance]
    if len(good) < 8:
        raise ValueError('匹配特征不足，请手动调整图层')
    source = np.array([mov_keys[m.queryIdx].pt for m in good]) / mov_factor
    target = np.array([ref_keys[m.trainIdx].pt for m in good]) / ref_factor
    matrix, mask = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=4 / ref_factor)
    if matrix is None or int(mask.sum()) < max(8, len(good) * 0.25):
        raise ValueError('自动配准未得到稳定结果，请手动调整图层')
    return matrix.reshape(-1).tolist(), int(mask.sum())


def preview(frame, matrix, dimensions, scale):
    a, b, x, c, d, y = matrix
    forward = np.array([[a * scale, b * scale, x * scale],
                        [c * scale, d * scale, y * scale], [0, 0, 1]])
    inverse = np.linalg.inv(forward)[:2].reshape(-1)
    return frame.transform(dimensions, Image.Transform.AFFINE, inverse, Image.Resampling.BILINEAR)



