"""English a page would show whatever its language.

    python -m tests.tools.hardcoded_text            # a count per page
    python -m tests.tools.hardcoded_text fleet      # every one of them, with its line

Reads the page sources as text. Two things are looked for: words between two
tags of the markup whose element names no catalogue key (`data-i18n`), and a
string of the script that holds a sentence, or a tag with words in it, outside a
call to `t()`. A word that is the same in every language (a name, a unit, a
command) carries `translate="no"` in markup, or is listed in `SAME` below.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys
from html.parser import HTMLParser

ROOT = pathlib.Path(__file__).resolve().parents[2]
# The console is one page in several files: its parts are whatever is there.
PAGES = ("ui", "channel",
         *sorted(path.stem for path in (ROOT / "src" / "webassets").glob("console*.py")),
         "nodeview", "chat", "contacts", "fleet", "terminal", "packages")
SAME = frozenset({
    "nmesh", "mcp", "api", "ssh", "docker", "portainer", "github", "udp", "tcp",
    "ipv4", "ipv6", "nat", "mlo", "mrlo", "hmlo", "json", "url", "uri", "stun", "dht",
    "ttl", "rtt", "ms", "kb", "mb", "gb", "kib", "mib", "gib", "nmeshctl", "veil",
    "compose", "yaml", "tls", "https", "http", "lan", "qr", "id", "ed25519", "rsa"})

_WORD = re.compile(r"[A-Za-z][A-Za-z'’]+")
_CODE = re.compile(r"[{}=;]|^/\S*$|^[.#\[(:]|--|::|\w_\w|\w\.\w|^[a-z][\w-]*(?: [a-z][\w-]*)*-[\w -]*$"
                   r"|^/?[a-z][\w.-]*(?:/[a-z][\w.-]*)+$")
_REGEX_AFTER = set("(,=:[!&|?{};+\n")
_SILENT = ("script", "style", "code", "pre", "kbd", "samp")


def _words(text: str) -> list[str]:
    text = re.sub(r"&\w+;|\{\w+\}", " ", text)
    return [w for w in _WORD.findall(text) if w.lower() not in SAME]


def js_strings(source: str):
    """``(offset, text, before)`` of each string literal: comments and regular
    expressions stepped over, a template cut at its ``${}``."""
    i, last, size = 0, "\n", len(source)
    while i < size:
        c = source[i]
        if source.startswith("//", i):
            i = source.find("\n", i) if "\n" in source[i:] else size
        elif source.startswith("/*", i):
            i = source.find("*/", i) + 2 if "*/" in source[i:] else size
        elif c in "\"'`":
            start, i, out = i, i + 1, []
            while i < size and source[i] != c:
                if source[i] == "\\":
                    out.append(" " if source[i + 1:i + 2] in "ntr" else source[i + 1:i + 2])
                    i += 2
                elif c == "`" and source.startswith("${", i):
                    end, depth = i + 2, 1
                    while end < size and depth:
                        depth += {"{": 1, "}": -1}.get(source[end], 0)
                        end += 1
                    out.append(" ")
                    i = end
                else:
                    out.append(source[i])
                    i += 1
            i += 1
            last = c
            yield start, "".join(out), source[max(0, start - 40):start]
        elif c == "/" and (last in _REGEX_AFTER or source[max(0, i - 7):i].endswith("return ")):
            i, bracket = i + 1, False
            while i < size and (source[i] != "/" or bracket) and source[i] != "\n":
                bracket = (source[i] == "[" or bracket) and source[i] != "]"
                i += 2 if source[i] == "\\" else 1
            i, last = i + 1, "/"
        else:
            if not c.isspace() or c == "\n":
                last = c if not c.isspace() else last if last != "\n" else c
            i += 1


class _Markup(HTMLParser):
    """Text nodes under no ``data-i18n``."""

    def __init__(self, whole: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[int, str]] = []
        self._open: list[tuple[str, bool]] = []
        self._least = 1 if whole else 2

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "hr", "img", "input", "meta", "link", "path", "rect", "circle", "use"):
            return
        names = dict(attrs)
        self._open.append((tag, "data-i18n" in names or names.get("translate") == "no"
                           or tag in _SILENT))

    def handle_endtag(self, tag):
        for at in range(len(self._open) - 1, -1, -1):
            if self._open[at][0] == tag:
                del self._open[at:]
                break

    def handle_data(self, data):
        if any(said for _tag, said in self._open):
            return
        words = _words(data)
        if words and (len(words) >= self._least or self._open) and max(map(len, words)) > 2:
            lead = len(data) - len(data.lstrip())
            self.found.append((self.getpos()[0] + data.count("\n", 0, lead),
                               " ".join(data.split())))


def _in_markup(text: str, whole: bool) -> list[tuple[int, str]]:
    parser = _Markup(whole)
    parser.feed(text)
    parser.close()
    return parser.found


def in_script(source: str) -> list[tuple[int, str]]:
    found = []
    for start, said, before in js_strings(source):
        line = source.count("\n", 0, start) + 1
        if re.search(r"(?:\$\$?|querySelector(?:All)?|addEventListener|closest|matches|new Error|"
                     r"\bt|setAttribute|getAttribute|console\.\w+)\($", before):
            continue
        if "<" in said or ">" in said:
            # A string can start or end inside a tag another string opened.
            text = re.sub(r"^[^<>]*>", "", re.sub(r"<[^>]*$", "", said))
            found += [(line, words) for _line, words in _in_markup(text, False)]
        elif len(_words(said)) >= 3 and not _CODE.search(said.strip()):
            found.append((line, " ".join(said.split())))
    return found


def in_file(page: str) -> list[tuple[int, str]]:
    """``(line, text)`` of every fixed English text in one page's source."""
    source = (ROOT / "src" / "webassets" / f"{page}.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    prose = ast.get_docstring(tree, clean=False)
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        text = node.value
        if text == prose or "\n" not in text:
            continue
        if re.search(r"^\s*(?:const|let|function|async function) ", text, re.M):
            rows = in_script(text)
        elif re.search(r"</\w+>", text):
            rows = _in_markup(text, True)
        else:
            continue                                 # a style sheet
        found.update((node.lineno + line - 1, said) for line, said in rows)
    return sorted(found)


def main(argv: list[str]) -> int:
    for page in argv or PAGES:
        rows = in_file(page)
        print(f"{page}: {len(rows)}")
        if argv:
            for line, said in rows:
                print(f"  {line}: {said[:140]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
