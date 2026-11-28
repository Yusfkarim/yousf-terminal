#!/usr/bin/env python3
"""Generate the yusf PWA icon set: 5 server bars on a dark rounded tile."""
from PIL import Image, ImageDraw

BG      = (11, 11, 13, 255)     # #0b0b0d
PANEL   = (19, 19, 22, 255)     # #131316
EDGE    = (38, 38, 43, 255)     # #26262b
ACCENT  = (52, 211, 153, 255)   # #34d399
ACCENT2 = (110, 231, 183, 255)  # lighter teal
FG      = (230, 230, 230, 255)  # #e6e6e6

def bar_icon(size, maskable=False):
    S = size * 4  # supersample
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # tile
    if maskable:
        d.rectangle([0, 0, S, S], fill=BG)
        pad = S * 0.20          # safe zone: keep glyph inside central 60%
    else:
        radius = int(S * 0.235)
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=radius, fill=BG)
        d.rounded_rectangle([0, 0, S - 1, S - 1], radius=radius,
                            outline=EDGE, width=int(S * 0.008))
        pad = S * 0.155
    # five vertical "server" bars, symmetric heights
    heights = [0.34, 0.50, 0.66, 0.50, 0.34]
    n, bw = 5, S * 0.088
    gap = (S - 2 * pad - n * bw) / (n - 1)
    cy = S / 2
    for i in range(n):
        h = S * heights[i] * (1 if not maskable else 0.92)
        x0 = pad + i * (bw + gap)
        col = ACCENT if i != 2 else ACCENT2
        d.rounded_rectangle([x0, cy - h / 2, x0 + bw, cy + h / 2],
                            radius=bw * 0.42, fill=col)
        # little "light" dot on each bar, like a server LED
        led_r = bw * 0.16
        lx = x0 + bw / 2
        ly = cy + h / 2 - bw * 0.45
        d.ellipse([lx - led_r, ly - led_r, lx + led_r, ly + led_r], fill=BG)
    img = img.resize((size, size), Image.LANCZOS)
    return img

def apple_icon(size):
    S = size * 4
    img = Image.new("RGBA", (S, S), BG)
    d = ImageDraw.Draw(img)
    heights = [0.34, 0.50, 0.66, 0.50, 0.34]
    pad = S * 0.155
    n, bw = 5, S * 0.088
    gap = (S - 2 * pad - n * bw) / (n - 1)
    cy = S / 2
    for i in range(n):
        h = S * heights[i]
        x0 = pad + i * (bw + gap)
        col = ACCENT if i != 2 else ACCENT2
        d.rounded_rectangle([x0, cy - h / 2, x0 + bw, cy + h / 2],
                            radius=bw * 0.42, fill=col)
        led_r = bw * 0.16
        lx = x0 + bw / 2
        ly = cy + h / 2 - bw * 0.45
        d.ellipse([lx - led_r, ly - led_r, lx + led_r, ly + led_r], fill=BG)
    img = img.resize((size, size), Image.LANCZOS).convert("RGB")
    return img

bar_icon(192).save("static/icons/icon-192.png")
bar_icon(512).save("static/icons/icon-512.png")
bar_icon(512, maskable=True).save("static/icons/icon-maskable-512.png")
apple_icon(180).save("static/icons/apple-touch-icon.png")
bar_icon(64).save("static/icons/favicon-64.png")
bar_icon(32).save("static/icons/favicon-32.png")
print("icons written")
