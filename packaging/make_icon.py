#!/usr/bin/env python3
"""生成 LanChat 的 Windows 图标 packaging/lanchat.ico（纯标准库，无 Pillow 依赖）。

图形与 static/favicon.svg 保持一致：青绿渐变圆角方块 + 白色纸飞机。
每个尺寸用超采样抗锯齿绘制，ICO 内使用 32 位 BGRA BMP 条目（兼容性最好）。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
VIEW = 40.0  # 与 favicon.svg 的 viewBox 一致
CORNER_R = 13.0
PLANE = [(10.5, 20.6), (29.0, 10.5), (23.6, 29.2), (19.5, 22.7), (14.6, 20.6)]
CREASE_START = (19.5, 22.7)
CREASE_END = (28.9, 10.6)
CREASE_WIDTH = 1.8
BG_START = (0x14, 0x94, 0x86)
BG_END = (0x0A, 0x5F, 0x57)
PLANE_RGB = (255, 255, 255)
CREASE_RGB = (0x0C, 0x6D, 0x63)


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def _in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _dist_to_segment(x: float, y: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    t = 0.0 if length_sq == 0 else _clamp(((x - ax) * dx + (y - ay) * dy) / length_sq, 0.0, 1.0)
    px, py = ax + dx * t, ay + dy * t
    return ((x - px) ** 2 + (y - py) ** 2) ** 0.5


def _inside_rounded_square(u: float, v: float) -> bool:
    cx = _clamp(u, CORNER_R, VIEW - CORNER_R)
    cy = _clamp(v, CORNER_R, VIEW - CORNER_R)
    dx, dy = u - cx, v - cy
    return dx * dx + dy * dy <= CORNER_R * CORNER_R


def _shade(u: float, v: float) -> tuple[int, int, int] | None:
    """返回 viewBox 坐标处的颜色；圆角方块外返回 None（透明）。"""
    if not _inside_rounded_square(u, v):
        return None
    t = _clamp((u + v) / (2.0 * VIEW), 0.0, 1.0)
    r = BG_START[0] + (BG_END[0] - BG_START[0]) * t
    g = BG_START[1] + (BG_END[1] - BG_START[1]) * t
    b = BG_START[2] + (BG_END[2] - BG_START[2]) * t
    if _in_polygon(u, v, PLANE):
        if _dist_to_segment(u, v, CREASE_START, CREASE_END) <= CREASE_WIDTH / 2.0:
            return CREASE_RGB
        return PLANE_RGB
    return (round(r), round(g), round(b))


def render_rgba(size: int) -> bytes:
    """绘制 size×size 的 RGBA 图像，返回自上而下的字节串。"""
    supersample = 4 if size <= 64 else 3
    ss = supersample
    total = ss * ss
    scale = VIEW / size
    out = bytearray(size * size * 4)
    offset = 0
    for py in range(size):
        base_v = py * scale
        for px in range(size):
            base_u = px * scale
            hits = 0
            sum_r = sum_g = sum_b = 0.0
            for sy in range(ss):
                v = base_v + (sy + 0.5) * scale / ss
                for sx in range(ss):
                    u = base_u + (sx + 0.5) * scale / ss
                    color = _shade(u, v)
                    if color is None:
                        continue
                    hits += 1
                    sum_r += color[0]
                    sum_g += color[1]
                    sum_b += color[2]
            if hits:
                out[offset] = round(sum_r / hits)
                out[offset + 1] = round(sum_g / hits)
                out[offset + 2] = round(sum_b / hits)
                out[offset + 3] = round(255 * hits / total)
            offset += 4
    return bytes(out)


def _bmp_entry(size: int, rgba: bytes) -> bytes:
    """把 RGBA 图像封装成 ICO 内的 32 位 BMP（BITMAPINFOHEADER + 自下而上 BGRA + 空 AND 掩码）。"""
    mask_row = ((size + 31) // 32) * 4
    mask = bytes(mask_row * size)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        size,  # biWidth
        size * 2,  # biHeight：XOR + AND 总高度
        1,  # biPlanes
        32,  # biBitCount
        0,  # BI_RGB
        size * size * 4,  # biSizeImage
        0,
        0,
        0,
        0,
    )
    pixels = bytearray(size * size * 4)
    out = 0
    for y in range(size - 1, -1, -1):
        row = rgba[y * size * 4 : (y + 1) * size * 4]
        for x in range(size):
            r, g, b, a = row[x * 4 : x * 4 + 4]
            pixels[out] = b
            pixels[out + 1] = g
            pixels[out + 2] = r
            pixels[out + 3] = a
            out += 4
    return header + bytes(pixels) + mask


def build_ico() -> bytes:
    entries: list[tuple[int, bytes]] = []
    for size in SIZES:
        entries.append((size, _bmp_entry(size, render_rgba(size))))

    header_size = 6 + 16 * len(entries)
    offset = header_size
    chunks = [struct.pack("<HHH", 0, 1, len(entries))]
    for size, data in entries:
        dim = 0 if size >= 256 else size
        chunks.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    chunks.extend(data for _, data in entries)
    return b"".join(chunks)


def main() -> None:
    target = Path(__file__).resolve().with_name("lanchat.ico")
    data = build_ico()
    target.write_bytes(data)
    print(f"已生成图标：{target}（{len(data) / 1024:.1f} KB，尺寸 {', '.join(map(str, SIZES))}）")


if __name__ == "__main__":
    sys.exit(main())
