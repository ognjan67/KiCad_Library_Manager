"""Dependency Viewer: symbol -> footprint -> 3D models -> datasheet.

deps_for_symbol() builds a dependency tree for a symbol ("Lib:Name" or
"path.kicad_sym:Name"), deps_for_footprint() for a .kicad_mod file
(including which user symbol libraries use it).
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import safe_is_file, to_local
from .importer import _URL_RE, _find_fp_dir, _find_sym_lib
from .libtables import resolve_entries
from .scanner import MODEL_RE, expand
from .sexpr import children, find_blocks, parse
from .symbols import read_symbols

_EXTENDS_RE = re.compile(r'\(extends\s+"([^"]+)"')

STATUS_TEXT = {"ok": "OK", "missing": "MISSING", "url": "URL", "none": "-"}


@dataclass
class DepNode:
    kind: str            # Symbol / Footprint / 3D model / Datasheet / Used by
    name: str
    ref: str = ""
    path: Path = None
    status: str = "ok"   # ok | missing | url | none
    note: str = ""
    children: list = field(default_factory=list)


def _chain_props(text, name):
    """Return (extends name chain, properties with inheritance)."""
    bmap = {n: (s, e) for n, s, e in find_blocks(text, "symbol")}
    chain, props = [], {}
    queue = [name]
    while queue:
        nm = queue.pop(0)
        if nm in chain or nm not in bmap:
            continue
        chain.append(nm)
        s, e = bmap[nm]
        block = text[s:e]
        for p in children(parse(block), "property"):
            if (len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str)
                    and p[2] and not props.get(p[1])):
                props[p[1]] = p[2]
        m = _EXTENDS_RE.search(block)
        if m:
            queue.append(m.group(1))
    return chain, props


def _model_nodes(cfg, fp_file):
    out = []
    text = fp_file.read_text(encoding="utf-8", errors="replace")
    for raw in MODEL_RE.findall(text):
        filename = re.split(r"[\\/]", raw)[-1]
        expanded, unknown = expand(raw, cfg.env(), cfg.var_aliases)
        p = to_local(expanded) if expanded else None
        if p is not None and p.is_file():
            out.append(DepNode("3D model", filename, raw, p, "ok"))
        else:
            note = ("undefined variables: " + ", ".join(sorted(set(unknown)))
                    if unknown else "file does not exist")
            out.append(DepNode("3D model", filename, raw, p, "missing", note))
    if not out:
        out.append(DepNode("3D model", "-", "", None, "none"))
    return out


def _footprint_node(cfg, fp_ref):
    if not fp_ref:
        return DepNode("Footprint", "-", "", None, "none",
                       "the symbol has no footprint defined")
    if ":" not in fp_ref:
        return DepNode("Footprint", fp_ref, fp_ref, None, "missing",
                       "reference without a library")
    nick, fpname = fp_ref.split(":", 1)
    entry = None
    table = to_local(cfg.fp_lib_table)
    if safe_is_file(table):
        for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
            if e.name == nick:
                entry = e
                break
    if entry is not None and entry.type == "Legacy":
        expanded, unknown = expand(entry.uri, cfg.env(), cfg.var_aliases)
        f = to_local(expanded) if not unknown else None
        if f is not None and safe_is_file(f):
            text = f.read_text(encoding="utf-8", errors="replace")
            if re.search(r"^\$MODULE +%s *$" % re.escape(fpname),
                         text, re.M | re.I):
                return DepNode("Footprint", fp_ref, fp_ref, f, "ok",
                               "legacy .mod library (read-only)")
        return DepNode("Footprint", fp_ref, fp_ref, f, "missing",
                       "not found in the legacy .mod library")
    fp_dir, err = _find_fp_dir(cfg, nick)
    if err:
        return DepNode("Footprint", fp_ref, fp_ref, None, "missing", err)
    f = fp_dir / (fpname + ".kicad_mod")
    if not f.is_file():
        return DepNode("Footprint", fp_ref, fp_ref, f, "missing",
                       "file does not exist")
    node = DepNode("Footprint", fp_ref, fp_ref, f, "ok")
    node.children = _model_nodes(cfg, f)
    return node


def _datasheet_node(cfg, ds):
    if not ds or ds == "~":
        return DepNode("Datasheet", "-", "", None, "none")
    if _URL_RE.match(ds):
        return DepNode("Datasheet", ds, ds, None, "url")
    expanded, unknown = expand(ds, cfg.env(), cfg.var_aliases)
    p = to_local(expanded) if expanded else None
    if p is not None and p.is_file():
        return DepNode("Datasheet", p.name, ds, p, "ok")
    return DepNode("Datasheet", ds, ds, p, "missing", "file does not exist")


def deps_for_symbol(cfg, spec):
    """Dependency tree for "Lib:Symbol" (Lib may also be a path)."""
    if ":" not in spec:
        return DepNode("Symbol", spec, spec, None, "missing",
                       'expected "Library:Symbol"')
    lib_part, name = spec.rsplit(":", 1)
    src, err = _find_sym_lib(cfg, lib_part)
    if err:
        return DepNode("Symbol", spec, spec, None, "missing", err)
    if not safe_is_file(src):
        return DepNode("Symbol", spec, spec, src, "missing",
                       "file does not exist")
    text = src.read_text(encoding="utf-8", errors="replace")
    chain, props = _chain_props(text, name)
    if not chain:
        return DepNode("Symbol", spec, spec, src, "missing",
                       "symbol not found in the library")
    note = "extends: " + " -> ".join(chain) if len(chain) > 1 else ""
    root = DepNode("Symbol", spec, spec, src, "ok", note)
    root.children.append(_footprint_node(cfg, props.get("Footprint", "")))
    root.children.append(_datasheet_node(cfg, props.get("Datasheet", "")))
    return root


def _nick_for_path(cfg, target_path, table_attr):
    """Nickname of the library whose uri points to the given path."""
    table = to_local(getattr(cfg, table_attr))
    if not safe_is_file(table):
        return None
    target = str(target_path).replace("\\", "/").rstrip("/").lower()
    for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
        expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
        if unknown:
            continue
        p = str(to_local(expanded)).replace("\\", "/").rstrip("/").lower()
        if p == target:
            return e.name
    return None


def _nick_for_dir(cfg, d):
    """Nickname of the footprint library whose uri points to the folder."""
    return _nick_for_path(cfg, d, "fp_lib_table")


def nick_for_sym_file(cfg, f):
    """Nickname of the symbol library for the given .kicad_sym file."""
    return _nick_for_path(cfg, f, "sym_lib_table")


def symbols_using_footprint(cfg, fp_ref):
    """User symbols (kicad_user/symbols) whose Footprint == fp_ref."""
    hits = []
    root = to_local(cfg.kicad_user) / "symbols"
    if not root.is_dir():
        return hits
    for f in sorted(root.rglob("*.kicad_sym")):
        try:
            for s in read_symbols(f):
                if s.footprint == fp_ref:
                    hits.append((f, s.name))
        except OSError:
            continue
    return hits


def deps_for_footprint(cfg, fp_file):
    """Tree for a .kicad_mod: 3D models + user symbols that use it."""
    fp_file = to_local(fp_file)
    if not fp_file.is_file():
        return DepNode("Footprint", str(fp_file), "", fp_file, "missing",
                       "file does not exist")
    nick = _nick_for_dir(cfg, fp_file.parent)
    ref = "%s:%s" % (nick, fp_file.stem) if nick else fp_file.stem
    note = "" if nick else "library is not in fp-lib-table"
    root = DepNode("Footprint", ref, ref, fp_file, "ok", note)
    root.children = _model_nodes(cfg, fp_file)
    if nick:
        users = symbols_using_footprint(cfg, ref)
        if users:
            for f, name in users:
                root.children.append(DepNode(
                    "Used by", "%s (%s)" % (name, f.name), name, f, "ok"))
        else:
            root.children.append(DepNode(
                "Used by", "no user symbol", "", None, "none"))
    return root
