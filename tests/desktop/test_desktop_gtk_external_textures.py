# pocketarch-gtk4 0002: Adreno's GLSL compiler fails on a function that takes a samplerExternalOES,
# so GTK compiled no shader for an external texture there and videos stayed black. The patch
# writes the one such function out in its callers; what they compute must stay the same.

import re

from conftest import PKG

GTK4 = PKG / "pocketarch-gtk4"
PATCH = next(GTK4.glob("0002-gsk-*.patch"))


def lines(sign):
    return [l[1:] for l in PATCH.read_text().splitlines()
            if l.startswith(sign) and not l.startswith(sign * 3)]


def body_of(text, sampler):
    """The statements from the size of the texture to the result, without indentation."""
    m = re.search(r"vec2 size = vec2 \(textureSize \(" + sampler + r", 0\)\);.*?return mix [^\n]+", text, re.S)
    assert m, sampler
    return [l.strip().replace(sampler, "tex") for l in m.group(0).splitlines()]


def test_no_function_takes_an_external_texture():
    assert any("samplerExternalOES" in l for l in lines("-"))
    assert not any("samplerExternalOES" in l for l in lines("+"))


def test_both_textures_are_drawn_as_before():
    before = body_of("\n".join(lines("-")), "tex")
    after = "\n".join(lines("+"))
    for sampler in ("GSK_TEXTURE0", "GSK_TEXTURE1"):
        assert body_of(after, sampler) == before
        assert f"#ifdef {sampler}_IS_EXTERNAL" in after


def test_the_package_applies_it():
    pkgbuild = (GTK4 / "PKGBUILD").read_text()
    assert pkgbuild.count(PATCH.name) == 2
