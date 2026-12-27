"""Reads names, version, provides and sources of a PKGBUILD without running it.

makepkg --printsrcinfo sources a PKGBUILD as bash, so whoever can change it runs code where it is
read. The project watch reads the repository as it is on GitHub, on the server that hands out our
packages: there a PKGBUILD is only text. This understands the part of bash our PKGBUILDs are
declared with: assignments of words and arrays at the top level (and provides= in the package
functions), quotes, comments, and ${name} with the usual endings (# ## % %% / // :offset:length,
[@], [n]) and lists in braces. It runs nothing and looks nothing up; loops, conditions and functions are passed over.
Something it cannot read is a ValueError only where it is asked for (srcinfo), never a guess.
"""
import fnmatch
import re

# Our largest PKGBUILD has a few hundred lines
LIMIT = 1 << 20
ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=")
FUNCTION = re.compile(r"([A-Za-z_][A-Za-z0-9_@.+-]*)\s*\(\)")
BLOCKS = {"for": "done", "while": "done", "until": "done", "if": "fi", "case": "esac"}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Unreadable(ValueError):
    pass


def _cut(value, op, pattern):
    """${value#pattern} and its kin: the shortest (# %) or longest (## %%) match cut off."""
    lengths = range(len(value) + 1)
    if op in ("#", "##"):
        hits = [n for n in lengths if fnmatch.fnmatchcase(value[:n], pattern)]
        return value[(hits[0] if op == "#" else hits[-1]):] if hits else value
    hits = [n for n in lengths if fnmatch.fnmatchcase(value[len(value) - n:], pattern)]
    return value[:len(value) - (hits[0] if op == "%" else hits[-1])] if hits else value


def _replace(value, pattern, new, everywhere):
    if pattern[:1] in ("#", "%"):  # anchored: ${x/#/prefix}, ${x/%/suffix}
        rest = pattern[1:]
        if rest:
            raise Unreadable("anchored replacement")
        return new + value if pattern[0] == "#" else value + new
    if not pattern:
        return value
    out, i = "", 0
    while i < len(value):
        end = next((n for n in range(len(value), i, -1) if fnmatch.fnmatchcase(value[i:n], pattern)), None)
        if end is None:
            out, i = out + value[i], i + 1
            continue
        out, i = out + new.replace("&", value[i:end]), end
        if not everywhere:
            break
    return out + value[i:]


class Reader:
    def __init__(self, text, variables=None):
        self.text, self.at = text, 0
        self.variables = variables if variables is not None else {"CARCH": ["aarch64"]}

    def values(self, name):
        found = self.variables.get(name, [])
        if isinstance(found, Unreadable):
            raise found
        return found

    def expand(self):
        """What follows a "$" (self.at is behind it): the values it stands for."""
        text = self.text
        m = NAME.match(text, self.at)
        if m:
            self.at = m.end()
            return self.values(m[0])[:1] or [""]
        if text[self.at:self.at + 1] != "{":
            raise Unreadable("a command or arithmetic")
        self.at += 1
        m = NAME.match(text, self.at)
        if not m:
            raise Unreadable("an expansion")
        self.at, values = m.end(), self.values(m[0])
        if text.startswith("[@]", self.at) or text.startswith("[*]", self.at):
            self.at += 3
        elif m2 := re.compile(r"\[(\d+)\]").match(text, self.at):
            self.at, n = m2.end(), int(m2[1])
            values = values[n:n + 1] or [""]
        else:
            values = values[:1] or [""]
        op = re.compile(r"##|#|%%|%|//|/|:(?=\d)|(?=\})").match(text, self.at)
        if not op:
            raise Unreadable("an expansion")
        self.at, op = op.end(), op[0]
        if op == ":":
            m = re.compile(r"(\d+)(?::(\d+))?\}").match(text, self.at)
            if not m:
                raise Unreadable("an expansion")
            self.at, start = m.end(), int(m[1])
            return [v[start:start + int(m[2])] if m[2] else v[start:] for v in values]
        pattern = self.piece("/}" if op[:1] == "/" else "}")
        new = ""
        if op[:1] == "/" and text[self.at:self.at + 1] == "/":
            self.at += 1
            new = self.piece("}")
        if text[self.at:self.at + 1] != "}":
            raise Unreadable("an expansion")
        self.at += 1
        if op[:1] == "/":
            return [_replace(v, pattern, new, op == "//") for v in values]
        return [_cut(v, op, pattern) for v in values] if op else values

    def piece(self, end):
        """The text up to one of the characters end, expansions in it filled in."""
        out = ""
        while self.at < len(self.text) and self.text[self.at] not in end:
            c = self.text[self.at]
            self.at += 1
            if c == "$":
                out += " ".join(self.expand())
            elif c == "\\":
                out += self.text[self.at:self.at + 1]
                self.at += 1
            elif c in "\"'`\n":
                raise Unreadable("an expansion")
            else:
                out += c
        return out

    def word(self):
        """One word, as the list of words it becomes ("${x[@]}" can be several)."""
        text, words, ends = self.text, [""], 1  # ends: how many of the last words still grow

        def add(values):
            # "a${x[@]}b": the first joins what is before it, the last what comes after it
            if len(values) > 1 and ends > 1:
                raise Unreadable("a list in a list")
            if values:
                words[-ends:] = [w + values[0] for w in words[-ends:]]
                words.extend(values[1:])

        quoted = empty = False
        while self.at < len(text):
            c = text[self.at]
            if not quoted and c in " \t\n;)&|<>(":
                if c in "<>(":
                    raise Unreadable("a command")
                break
            self.at += 1
            if c == '"':
                quoted, empty = not quoted, True
            elif c == "'" and not quoted:
                end = text.find("'", self.at)
                if end < 0:
                    raise Unreadable("an open quote")
                add([text[self.at:end]])
                self.at, empty = end + 1, True
            elif c == "\\":
                following = text[self.at:self.at + 1]
                self.at += 1
                if following != "\n":
                    add([following if not quoted or following in '$`"\\' else "\\" + following])
            elif c == "$":
                add(self.expand())
            elif c == "{" and not quoted:
                # name{,-ui}.so: one word for each; nothing but plain text between the commas
                m = re.compile(r"([\w.+-]*(?:,[\w.+-]*)+)\}").match(text, self.at)
                if not m or ends > 1:
                    raise Unreadable("a list in braces")
                self.at, parts = m.end(), m[1].split(",")
                words[-1:], ends = [words[-1] + p for p in parts], len(parts)
            elif c == "`":
                raise Unreadable("a command")
            else:
                add([c])
        if quoted:
            raise Unreadable("an open quote")
        return words if any(words) or empty else []

    def space(self):
        """Over blanks, line ends and comments."""
        while self.at < len(self.text):
            if self.text[self.at] in " \t\n" or self.text.startswith("\\\n", self.at):
                self.at += 1
            elif self.text[self.at] == "#":
                self.line()
            else:
                return

    def line(self):
        end = self.text.find("\n", self.at)
        self.at = len(self.text) if end < 0 else end + 1

    def assignment(self, m):
        name, more = m[1], bool(m[2])
        self.at = m.end()
        try:
            if self.text[self.at:self.at + 1] == "(":
                self.at += 1
                values = []
                while True:
                    self.space()
                    if self.at >= len(self.text):
                        raise Unreadable("an open list")
                    if self.text[self.at] == ")":
                        self.at += 1
                        break
                    if self.text[self.at] in ";&|":
                        raise Unreadable("a list")
                    values += self.word()
                self.variables[name] = (self.values(name) if more else []) + values
            else:
                value = "".join(self.word())
                self.variables[name] = [(self.values(name)[:1] or [""])[0] + value if more else value]
        except Unreadable as e:
            self.variables[name] = Unreadable(f"{name}= holds {e}")
            self.line()

    def read(self):
        """All assignments at the top level into self.variables; returns {function: its text}."""
        functions = {}
        while True:
            self.space()
            if self.at >= len(self.text):
                return functions
            if m := ASSIGN.match(self.text, self.at):
                self.assignment(m)
                continue
            start = self.at
            if m := FUNCTION.match(self.text, self.at):
                # Up to the "}" that begins a line, or in one line
                self.line()
                if not self.text[start:self.at].rstrip().endswith("}"):
                    end = self.text.find("\n}", self.at - 1)
                    if end < 0:
                        raise Unreadable(f"{m[1]}() has no end")
                    self.at = end + 1
                    self.line()
                functions[m[1]] = self.text[start:self.at]
                continue
            word = re.compile(r"[a-z]*").match(self.text, self.at)[0]
            self.line()
            if word in BLOCKS and not re.search(rf"\b{BLOCKS[word]}\s*(#.*)?$", self.text[start:self.at].rstrip()):
                end = re.compile(rf"^{BLOCKS[word]}\b", re.M).search(self.text, self.at)
                if not end:
                    raise Unreadable(f"{word} has no end")
                self.at = end.start()
                self.line()


def srcinfo(path, arch="aarch64"):
    """pkgbase, pkgver, pkgname, provides and source of the PKGBUILD at path, as status.srcinfo
    gives them; ValueError if one of them is not plain data."""
    with open(path, encoding="utf-8") as f:
        text = f.read(LIMIT + 1)
    if len(text) > LIMIT:
        raise ValueError(f"{path}: larger than {LIMIT} bytes")
    reader = Reader(text, {"CARCH": [arch]})
    functions = reader.read()

    def both(name, variables=reader):
        return variables.values(name) + variables.values(f"{name}_{arch}")

    info = {"pkgname": reader.values("pkgname"), "source": both("source"), "provides": both("provides")}
    if not info["pkgname"] or not reader.values("pkgver"):
        raise ValueError(f"{path}: no pkgname or pkgver")
    info["pkgver"] = reader.values("pkgver")[0]
    info["pkgbase"] = (reader.values("pkgbase") or info["pkgname"])[0]
    for name in info["pkgname"]:
        body = functions.get(f"package_{name}", "")
        for m in re.finditer(rf"^[ \t]+(provides|provides_{re.escape(arch)})(\+?)=", body, re.M):
            inner = Reader(body, dict(reader.variables))
            inner.assignment(ASSIGN.match(body, m.start(1)))
            info["provides"] = info["provides"] + inner.values(m[1])
    for key in ("pkgname", "provides", "source"):
        info[key] = list(dict.fromkeys(info[key]))
    return info
