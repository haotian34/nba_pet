"""零依赖球队 Logo 下载与平滑缩放模块（纯标准库实现，内存占用极低）"""

import struct
import urllib.request
import zlib
from typing import Dict, Optional, Tuple

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    )
}


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_rgba(raw: bytes) -> Optional[Tuple[int, int, bytearray]]:
    """解码标准非交错 8-bit PNG（支持灰度/RGB/RGBA/调色板+tRNS）为 RGBA 像素数组。"""
    if len(raw) < 33 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None

    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    palette: Optional[bytes] = None
    trns: Optional[bytes] = None
    idat_parts = []

    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        pos += 8
        cdata = raw[pos : pos + length]
        pos += length + 4  # 跳过 CRC
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", cdata
            )
            if bit_depth != 8 or interlace != 0:
                return None
        elif ctype == b"PLTE":
            palette = cdata
        elif ctype == b"tRNS":
            trns = cdata
        elif ctype == b"IDAT":
            idat_parts.append(cdata)
        elif ctype == b"IEND":
            break

    if not width or not height or not idat_parts:
        return None

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map.get(color_type)
    if bpp is None:
        return None

    try:
        decompressed = zlib.decompress(b"".join(idat_parts))
    except Exception:
        return None

    stride = width * bpp
    expected = (stride + 1) * height
    if len(decompressed) < expected:
        return None

    # 逐行反滤波
    unfiltered = bytearray(height * stride)
    prev_row = bytes(stride)
    in_pos = 0

    for y in range(height):
        ftype = decompressed[in_pos]
        in_pos += 1
        row = bytearray(decompressed[in_pos : in_pos + stride])
        in_pos += stride

        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF

        unfiltered[y * stride : (y + 1) * stride] = row
        prev_row = row

    # 转为统一 RGBA
    rgba = bytearray(width * height * 4)
    if color_type == 6:
        rgba[:] = unfiltered
    elif color_type == 2:
        j = 0
        for i in range(0, len(unfiltered), 3):
            rgba[j] = unfiltered[i]
            rgba[j + 1] = unfiltered[i + 1]
            rgba[j + 2] = unfiltered[i + 2]
            rgba[j + 3] = 255
            j += 4
    elif color_type == 3:
        if not palette:
            return None
        num_pal = len(palette) // 3
        pal_rgba = []
        for idx in range(num_pal):
            r = palette[idx * 3]
            g = palette[idx * 3 + 1]
            b = palette[idx * 3 + 2]
            a = trns[idx] if (trns and idx < len(trns)) else 255
            pal_rgba.append((r, g, b, a))
        j = 0
        for px in unfiltered:
            if px < num_pal:
                r, g, b, a = pal_rgba[px]
            else:
                r = g = b = a = 0
            rgba[j] = r
            rgba[j + 1] = g
            rgba[j + 2] = b
            rgba[j + 3] = a
            j += 4
    elif color_type == 0:
        j = 0
        for g in unfiltered:
            rgba[j] = rgba[j + 1] = rgba[j + 2] = g
            rgba[j + 3] = 255
            j += 4
    elif color_type == 4:
        j = 0
        for i in range(0, len(unfiltered), 2):
            g = unfiltered[i]
            rgba[j] = rgba[j + 1] = rgba[j + 2] = g
            rgba[j + 3] = unfiltered[i + 1]
            j += 4

    return width, height, rgba


def _downscale_rgba(
    w: int, h: int, rgba: bytearray, target: int
) -> Tuple[int, int, bytearray]:
    """区域平均抗锯齿缩放，并保持宽高比居中填充到 target x target。"""
    scale = min(target / w, target / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    ox = (target - nw) // 2
    oy = (target - nh) // 2

    out = bytearray(target * target * 4)
    sx_ratio = w / nw
    sy_ratio = h / nh

    for dy in range(nh):
        y0 = int(dy * sy_ratio)
        y1 = max(y0 + 1, min(h, int((dy + 1) * sy_ratio)))
        for dx in range(nw):
            x0 = int(dx * sx_ratio)
            x1 = max(x0 + 1, min(w, int((dx + 1) * sx_ratio)))

            r_acc = g_acc = b_acc = a_acc = 0
            cnt = 0
            for sy in range(y0, y1):
                row_off = sy * w * 4
                for sx in range(x0, x1):
                    idx = row_off + sx * 4
                    a = rgba[idx + 3]
                    # 预乘 alpha 求平均，避免透明边缘出现黑边/白边
                    r_acc += rgba[idx] * a
                    g_acc += rgba[idx + 1] * a
                    b_acc += rgba[idx + 2] * a
                    a_acc += a
                    cnt += 1

            out_idx = ((dy + oy) * target + (dx + ox)) * 4
            if a_acc > 0:
                out[out_idx] = min(255, r_acc // a_acc)
                out[out_idx + 1] = min(255, g_acc // a_acc)
                out[out_idx + 2] = min(255, b_acc // a_acc)
                out[out_idx + 3] = min(255, a_acc // cnt)

    return target, target, out


def _encode_png_rgba(w: int, h: int, rgba: bytearray) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    rows = []
    stride = w * 4
    for y in range(h):
        rows.append(b"\x00" + bytes(rgba[y * stride : (y + 1) * stride]))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"".join(rows), 6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


class LogoCache:
    """带上限的内存 Logo 缓存（最多缓存 40 个队徽，总内存 < 150 KB）。"""

    def __init__(self, size: int = 34, max_items: int = 40):
        self.size = size
        self._max_items = max_items
        self._cache: Dict[str, Optional[bytes]] = {}

    def get_cached(self, url: str) -> Optional[bytes]:
        return self._cache.get(url)

    def has_key(self, url: str) -> bool:
        return url in self._cache

    def fetch(self, url: str) -> Optional[bytes]:
        if not url:
            return None
        if url in self._cache:
            return self._cache[url]

        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=6) as resp:
                raw = resp.read()
            decoded = _decode_png_rgba(raw)
            if decoded is not None:
                w, h, rgba = decoded
                tw, th, small = _downscale_rgba(w, h, rgba, self.size)
                png_bytes = _encode_png_rgba(tw, th, small)
            else:
                png_bytes = None
        except Exception:
            png_bytes = None

        if len(self._cache) >= self._max_items:
            # 移除最早的一条，防止无限增长
            oldest = next(iter(self._cache))
            del self._cache[oldest]
        self._cache[url] = png_bytes
        return png_bytes
