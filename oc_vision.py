"""Screen capture and image search (OpenCV template matching).

Heavy libraries are imported lazily so the app starts fast and still works
(without image features) if they are missing.
"""

import os
import threading

from oc_util import virtual_screen

_cache = {}
_lock = threading.Lock()


def _libs():
    try:
        import cv2
        import numpy as np
        from PIL import ImageGrab
    except Exception as e:  # pragma: no cover
        raise RuntimeError("Image search is unavailable (%s). Install with:  "
                           "pip install opencv-python-headless numpy pillow" % e)
    return np, cv2, ImageGrab


def available():
    try:
        _libs()
        return True
    except RuntimeError:
        return False


def grab(region=None):
    """Screenshot of region (x1, y1, x2, y2) in screen coords; None = all monitors."""
    _, _, ImageGrab = _libs()
    if region is None:
        vx, vy, vw, vh = virtual_screen()
        region = (vx, vy, vx + vw, vy + vh)
    x1, y1, x2, y2 = (int(v) for v in region)
    x1, x2 = sorted((x1, x2))
    y1, y2 = sorted((y1, y2))
    img = ImageGrab.grab(bbox=(x1, y1, max(x2, x1 + 1), max(y2, y1 + 1)), all_screens=True)
    return img.convert("RGB"), (x1, y1)


def _template(path):
    np, cv2, _ = _libs()
    mtime = os.path.getmtime(path)
    with _lock:
        hit = _cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
    tpl = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if tpl is None:
        raise ValueError("Cannot read image file: %s" % path)
    with _lock:
        _cache[path] = (mtime, tpl)
    return tpl


def find_image(path, confidence=0.85, region=None):
    """Return (center_x, center_y, score) of the best match, or None."""
    np, cv2, _ = _libs()
    if not path or not os.path.exists(path):
        raise FileNotFoundError("Image not found: %s" % path)
    tpl = _template(path)
    img, (ox, oy) = grab(region)
    hay = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    th, tw = tpl.shape[:2]
    if hay.shape[0] < th or hay.shape[1] < tw:
        return None
    res = cv2.matchTemplate(hay, tpl, cv2.TM_CCOEFF_NORMED)
    res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    _, score, _, loc = cv2.minMaxLoc(res)
    if score >= confidence:
        return ox + loc[0] + tw // 2, oy + loc[1] + th // 2, float(score)
    return None


def capture_region(region, path):
    img, _ = grab(region)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path)
    return path
