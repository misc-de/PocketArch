# The light pocketarch-phosh draws around the front camera (src/camera-glow.c, also the voice
# assistant's and the stem of the notch search) takes its middle and size from the camera cutout in
# each phone's display-panel.json, in whole logical pixels (get_top_bar_notch). The hole itself is
# dark, so a cutout that is off shows as a ring that is thicker on one side, and one that is no larger
# than the hole as a ring that hardly shows. The holes: the circle of Motorola's SystemUI
# (config_frontBuiltInDisplayCutoutProtection), its size and the Plinius's hole measured on photos.

import configparser
import json
import math
import re
import struct

import pytest

from conftest import PKG

# Panel pixels: the hole's middle and radius
HOLES = {"plinius-device": (540, 57, 35), "vienna-device": (600, 72, 35), "ctwo-device": (610, 59, 34)}
GLOW_SPREAD = 5  # logical px, how far the light fades beyond the cutout (camera-glow.c)


def ring(device):
    """Middle and radius of the full light in panel pixels, and the scale"""
    (cutout,) = json.loads((PKG / device / "display-panel.json").read_text())["cutouts"]
    x0, y0, x1, y1, x2 = map(int, re.fullmatch(r"M (\d+) (\d+) H (\d+) V (\d+) H (\d+) Z",
                                                cutout["path"]).groups())
    assert x0 == x2
    phoc = configparser.ConfigParser(interpolation=None)
    phoc.read_string((PKG / device / "phoc.ini").read_text())
    # Phosh has the scale as a float: a cutout that divides evenly can land one pixel lower
    scale, = struct.unpack("f", struct.pack("f", float(phoc["output:DSI-1"]["scale"])))
    x, y = math.floor(x0 / scale), math.floor(y0 / scale)
    w, h = math.ceil((x1 - x0) / scale), math.ceil((y1 - y0) / scale)
    assert w == h
    return (x + w / 2) * scale, (y + h / 2) * scale, w / 2 * scale, scale


@pytest.mark.parametrize("device", HOLES)
def test_the_ring_sits_on_the_hole(device):
    x, y, _, _ = ring(device)
    cx, cy, _ = HOLES[device]
    assert abs(x - cx) < 1.1 and abs(y - cy) < 1.1


@pytest.mark.parametrize("device", HOLES)
def test_the_ring_shows_beside_the_hole_and_fits_on_the_screen(device):
    _, y, radius, scale = ring(device)
    # 8 px on the Plinius, 10 on the Neo, 14 on the Ultra: about the same to the eye
    assert 7 <= radius - HOLES[device][2] <= 15
    assert y - radius - GLOW_SPREAD * scale >= -0.5
