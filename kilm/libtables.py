"""Reading and updating KiCad library tables (sym-lib-table / fp-lib-table)."""

import re
from dataclasses import dataclass
from pathlib import Path

from .sexpr import children, match_paren, parse

_OLD_VAR_RE = re.compile(r"\$\((\w+)\)")


def normalize_uri(uri):
    """KiCad accepts both $(VAR) and ${VAR}; normalize to ${VAR}."""
    return _OLD_VAR_RE.sub(r"${\1}", uri)


@dataclass
class LibEntry:
    name: str
    type: str
    uri: str
    descr: str = ""
    disabled: bool = False


def read_table(path):
    """Return a list of LibEntry from a sym-lib-table or fp-lib-table file."""
    tree = parse(path.read_text(encoding="utf-8", errors="replace"))
    out = []
    for node in children(tree, "lib"):
        fields = {}
        disabled = False
        for x in node:
            if isinstance(x, list) and x:
                if x[0] == "disabled":
                    disabled = True
                elif len(x) >= 2 and isinstance(x[1], str):
                    fields[x[0]] = x[1]
        out.append(LibEntry(
            name=fields.get("name", ""),
            type=fields.get("type", ""),
            uri=normalize_uri(fields.get("uri", "")),
            descr=fields.get("descr", ""),
            disabled=disabled,
        ))
    return out


def resolve_entries(path, env, aliases, _seen=None):
    """Flat list of LibEntry; follows nested 'Table' entries (KiCad 10).

    KiCad 10 keeps a single Table-type entry in the user table that points
    to the template table with all system libraries - merge them here.
    """
    from .config import safe_is_file, to_local
    from .scanner import expand
    if _seen is None:
        _seen = set()
    key = str(path).lower()
    if key in _seen or not safe_is_file(path):
        return []
    _seen.add(key)
    out = []
    for e in read_table(path):
        if e.type == "Table":
            expanded, unknown = expand(e.uri, env, aliases)
            if not unknown:
                out.extend(resolve_entries(
                    to_local(expanded), env, aliases, _seen))
        else:
            out.append(e)
    return out


def add_entry(path, name, uri, descr="", type_="KiCad"):
    """Append a (lib ...) entry to the table. The file must already exist."""
    line = ('  (lib (name "%s")(type "%s")(uri "%s")(options "")'
            '(descr "%s"))\n' % (name, type_, uri, descr))
    with open(str(path), "r", encoding="utf-8", newline="") as f:
        text = f.read()
    idx = text.rfind(")")
    if idx < 0:
        raise ValueError("malformed table: %s" % path)
    if not text[:idx].endswith("\n"):
        line = "\n" + line
    with open(str(path), "w", encoding="utf-8", newline="") as f:
        f.write(text[:idx] + line + text[idx:])


def remove_entry(path, name):
    """Remove the (lib (name "X") ...) entry. Returns True if it was found."""
    with open(str(path), "r", encoding="utf-8", newline="") as f:
        text = f.read()
    pat = re.compile(r'\(lib\s+\(name\s+"%s"\)' % re.escape(name))
    m = pat.search(text)
    if not m:
        return False
    start = m.start()
    end = match_paren(text, start)
    # also eat the indentation before the block up to the start of the line
    line_start = text.rfind("\n", 0, start) + 1
    if text[line_start:start].strip() == "":
        start = line_start
    if end < len(text) and text[end] == "\n":
        end += 1
    with open(str(path), "w", encoding="utf-8", newline="") as f:
        f.write(text[:start] + text[end:])
    return True
