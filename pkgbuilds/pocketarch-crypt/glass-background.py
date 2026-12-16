#!/usr/bin/env python3
# Background for the themes of unl0kr and plinius-progress, as an LVGL binary image
# (lv_image_header_t + XRGB8888 pixels) that the programs scale to the screen once at start.
#  - --solid: one colour, stored as a single pixel. The packages' default is black, as the
#    phone's own wallpaper is until the user picks one (background-sync then brings that one).
#  - a wallpaper (SVG): cut to a portrait phone screen like Phosh's "zoom", blurred and darkened
#    for readable text, stored small.
# Usage: glass-background.py --solid '#rrggbb' OUT.bin
#        glass-background.py WALLPAPER.svg OUT.bin [PREVIEW.png]   (needs rsvg-convert and Pillow)

import io
import re
import struct
import subprocess
import sys

RENDER = 1024            # SVG rendered at this size (square wallpaper)
ASPECT = 9 / 20          # portrait phone screen (Volla: 1080x2400)
OUT_W, OUT_H = 216, 480  # stored size; blurred, so upscaling loses nothing visible
BLUR = 8                 # Gaussian radius in rendered pixels
BRIGHTNESS = 0.85        # darken a little so white text stays readable
SATURATION = 1.2         # keep the colours vivid behind the glass

LV_IMAGE_HEADER_MAGIC = 0x19
LV_COLOR_FORMAT_XRGB8888 = 0x11


def header(width, height):
    """lv_image_header_t: magic, cf, flags (8/8/16 bit), w, h (16/16), stride, reserved (16/16)."""
    return struct.pack("<BBHHHHH", LV_IMAGE_HEADER_MAGIC, LV_COLOR_FORMAT_XRGB8888, 0,
                       width, height, width * 4, 0)


def solid(color, out):
    """A single pixel of #rrggbb."""
    if not re.fullmatch("#[0-9a-fA-F]{6}", color):
        sys.exit(f"glass-background: not a colour #rrggbb: {color}")
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    # XRGB8888 in memory order B, G, R, X (little endian)
    with open(out, "wb") as f:
        f.write(header(1, 1) + bytes((b, g, r, 0xFF)))


def wallpaper(svg, out, preview=None):
    """The wallpaper SVG, cropped, blurred and darkened."""
    from PIL import Image, ImageEnhance, ImageFilter

    png = subprocess.run(["rsvg-convert", "-w", str(RENDER), "-h", str(RENDER), svg],
                         check=True, capture_output=True).stdout
    image = Image.open(io.BytesIO(png)).convert("RGB")
    # Centre crop to the screen's aspect ratio, as Phosh does
    crop_w = round(RENDER * ASPECT)
    left = (RENDER - crop_w) // 2
    image = image.crop((left, 0, left + crop_w, RENDER))
    image = image.filter(ImageFilter.GaussianBlur(BLUR))
    image = ImageEnhance.Brightness(image).enhance(BRIGHTNESS)
    image = ImageEnhance.Color(image).enhance(SATURATION)
    image = image.resize((OUT_W, OUT_H), Image.LANCZOS)
    pixels = image.convert("RGBX").tobytes("raw", "BGRX")
    with open(out, "wb") as f:
        f.write(header(OUT_W, OUT_H) + pixels)
    if preview:
        image.save(preview)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--solid"] and len(sys.argv) == 4:
        solid(sys.argv[2], sys.argv[3])
    elif len(sys.argv) in (3, 4) and sys.argv[1] != "--solid":
        wallpaper(*sys.argv[1:])
    else:
        sys.exit("usage: glass-background.py --solid '#rrggbb' OUT.bin | WALLPAPER.svg OUT.bin [PREVIEW.png]")
