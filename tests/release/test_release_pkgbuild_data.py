# tools/pkgbuild_data.py reads names, version, provides and sources of a PKGBUILD without running
# it (the project watch does so on the server that hands out our packages). It must say what bash
# says for every PKGBUILD of the tree, and refuse what it would have to run or guess.

import os
import subprocess

import pytest

from conftest import PKG, TOOLS, git_files, load_script


@pytest.fixture(scope="module")
def data():
    return load_script(TOOLS / "pkgbuild_data.py")


def by_bash(directory):
    """The same fields as bash has them after sourcing (the tree's own PKGBUILDs are ours to run)."""
    out = subprocess.run(["bash", "-c", """
        source ./PKGBUILD > /dev/null
        printf '%s\\0' "${pkgbase:-$pkgname}" "$pkgver" "${#pkgname[@]}" "${pkgname[@]}"
        printf '%s\\0' "${source[@]}" "${source_aarch64[@]}" --- "${provides[@]}" "${provides_aarch64[@]}"
        """], cwd=directory, env={"PATH": os.environ["PATH"], "CARCH": "aarch64", "SHLVL": "1"},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True).stdout.split("\0")[:-1]
    n = int(out[2])
    rest = out[3 + n:]
    cut = rest.index("---")
    return {"pkgbase": out[0], "pkgver": out[1], "pkgname": out[3:3 + n],
            "source": [s for s in rest[:cut] if s], "provides": [p for p in rest[cut + 1:] if p]}


def test_reads_every_pkgbuild_of_the_tree_as_bash_does(data):
    files = [f for f in git_files("pkgbuilds") if f.name == "PKGBUILD" and f.parent.parent == PKG]
    assert len(files) > 150
    for f in files:
        ours, real = data.srcinfo(f), by_bash(f.parent)
        for key in ("pkgbase", "pkgver", "pkgname"):
            assert ours[key] == real[key], f
        # Sources a loop adds are left out: file lists, never the project a package is built from
        assert set(ours["source"]) <= set(real["source"]), f
        missing = [s for s in real["source"] if s not in ours["source"]]
        assert not missing or "for _l in" in f.read_text() and not any("git+" in s for s in missing), f
        # Those of the packages of a split one come from their functions
        assert set(real["provides"]) <= set(ours["provides"]), f


def read(data, tmp_path, text):
    f = tmp_path / "PKGBUILD"
    f.write_text("pkgname=foo\npkgver=1.2.3\n" + text)
    return data.srcinfo(f)


@pytest.mark.parametrize("text, want", [
    ("source=(a 'b $x' \"c d\" e\\ f) # g\n", ["a", "b $x", "c d", "e f"]),
    ("_l=(de en)\nsource=(\"${_l[@]/%/.po}\" # all\n  \"x-${_l[@]}-y\")\n", ["de.po", "en.po", "x-de", "en-y"]),
    ("_l=(de en)\nsource=(\"${_l[@]/#/po/}\" \"${_l[1]}${_l[7]}\")\n", ["po/de", "po/en", "en"]),
    ("source=(${pkgver%.*} ${pkgver%%.*} ${pkgver#*.} ${pkgver##*.} ${pkgver//./_} ${pkgver/./-} ${pkgver:2:3})\n",
     ["1.2", "1", "2.3", "3", "1_2_3", "1-2.3"]),
    ("source=(lib{,-ui}.so{x,y})\n", None),
    ("source=(lib{,-ui}-3.so)\nsource+=(z)\n", ["lib-3.so", "lib-ui-3.so", "z"]),
    ("source=(a)\nsource_aarch64=(b)\nsource_x86_64=(c)\n", ["a", "b"]),
    ("for x in 1 2; do\n\tsource+=($x)\ndone\nif true; then\n  source=(no)\nfi\nsource+=(yes)\n", ["yes"]),
    ("for x in 1; do source=(no); done\nsource+=(yes)\n", ["yes"]),
    ("build() {\n\tsource=(no)\n\tcat <<-EOF\n\t}\n\tEOF\n}\nf() { source=(no); }\nsource+=(yes)\n", ["yes"]),
    ("source=($(ls))\n", None), ("source=(`ls`)\n", None), ("source=(<(ls))\n", None), ("source=(\"open\n", None),
    ("source=(a\n", None), ("source=(a; ls)\n", None), ("source=(${x:-$(ls)})\n", None), ("source=($((1+1)))\n", None),
    ("_x=$(ls)\nsource=(${_x})\n", None), ("source=(${!x})\n", None),
])
def test_what_it_understands_and_what_it_refuses(data, tmp_path, text, want):
    if want is None:
        with pytest.raises(ValueError):
            read(data, tmp_path, text)
    else:
        assert read(data, tmp_path, text)["source"] == want


def test_provides_of_split_packages_and_what_nobody_asked_for(data, tmp_path):
    info = read(data, tmp_path, "pkgbase=base\npkgname=(foo foo-x)\n_unused=$(ls)\npackage_foo-x() {\n"
                "\tprovides=(\"x=$pkgver\")\n\tcd \"$srcdir\"\n}\npackage_other() {\n\tprovides=(no)\n}\n")
    assert info == {"pkgbase": "base", "pkgname": ["foo", "foo-x"], "pkgver": "1.2.3", "provides": ["x=1.2.3"], "source": []}


@pytest.mark.parametrize("text", ["pkgver=1\n", "pkgname=foo\n", "pkgname=foo\npkgver=1\nbuild() {\n",
                                  "pkgname=foo\npkgver=1\nfor x in 1; do\n", "#" * ((1 << 20) + 1)])
def test_a_file_that_is_no_pkgbuild(data, tmp_path, text):
    (tmp_path / "PKGBUILD").write_text(text)
    with pytest.raises(ValueError):
        data.srcinfo(tmp_path / "PKGBUILD")
