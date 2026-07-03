"""Usage / Dead Components: which components projects use, and which none do.

Parses both modern (.kicad_sch/.kicad_pcb) and legacy (.sch/.brd) formats.
Legacy formats often lack the "Lib:" prefix, so bare names are matched by
component name (a weaker but useful signal).
"""

import re
from dataclasses import dataclass, field

from .config import safe_is_file, to_local
from .libtables import resolve_entries
from .scanner import expand
from .symbols import read_symbols

_LIB_ID_RE = re.compile(r'\(lib_id\s+"([^"]+)"')
_PCB_FP_RE = re.compile(r'\(footprint\s+"([^"]+)"')
_LEGACY_L_RE = re.compile(r"^L (\S+)", re.M)
_LEGACY_MOD_RE = re.compile(r"^\$MODULE (\S+)", re.M | re.I)
_LEGACY_DEF_RE = re.compile(r"^DEF (\S+)", re.M)


@dataclass
class UsageData:
    stats: dict = field(default_factory=dict)
    syms: dict = field(default_factory=dict)  # "Lib:Name" or bare name -> set(projects)
    fps: dict = field(default_factory=dict)
    projects: set = field(default_factory=set)


def scan_projects(cfg):
    data = UsageData(stats={"kicad_sch": 0, "sch": 0, "kicad_pcb": 0, "brd": 0})

    def add(d, key, proj):
        d.setdefault(key, set()).add(proj)

    for dir_s in cfg.projects_dirs:
        root = to_local(dir_s)
        if not root.is_dir():
            continue
        _scan_dir(root, data, add)
    return data


def _scan_dir(root, data, add):
    def project_of(f):
        rel = f.relative_to(root)
        return rel.parts[0] if len(rel.parts) > 1 else root.name

    for f in sorted(root.rglob("*")):
        suf = f.suffix.lower()
        if suf not in (".kicad_sch", ".sch", ".kicad_pcb", ".brd"):
            continue
        if not f.is_file():
            continue
        proj = project_of(f)
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        data.stats[suf[1:]] += 1
        data.projects.add(proj)
        if suf == ".kicad_sch":
            for lib_id in _LIB_ID_RE.findall(text):
                add(data.syms, lib_id, proj)
        elif suf == ".sch":
            for name in _LEGACY_L_RE.findall(text):
                add(data.syms, name, proj)
        elif suf == ".kicad_pcb":
            for lib_id in _PCB_FP_RE.findall(text):
                if ":" in lib_id:
                    add(data.fps, lib_id, proj)
        elif suf == ".brd":
            for name in _LEGACY_MOD_RE.findall(text):
                add(data.fps, name, proj)


def _projects_for(d, nick, name):
    """Projects using a component: full lib_id + bare name (legacy)."""
    out = set(d.get("%s:%s" % (nick, name), set()))
    out |= d.get(name, set())
    return out


def _user_entries(cfg, table_attr):
    """Table entries whose path lies inside the user's library tree."""
    table = to_local(getattr(cfg, table_attr))
    lib_root = str(to_local(cfg.kicad_user).parent).replace("\\", "/").lower()
    out = []
    if not safe_is_file(table):
        return out
    for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
        expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
        if unknown:
            continue
        p = to_local(expanded)
        if str(p).replace("\\", "/").lower().startswith(lib_root):
            out.append((e, p))
    return out


def _symbol_names(entry, path):
    if entry.type == "Legacy" or path.suffix.lower() == ".lib":
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return _LEGACY_DEF_RE.findall(text)
    if path.is_file():
        return [s.name for s in read_symbols(path)]
    return []


def usage_report(cfg):
    """Return (UsageData, list of sections) for printing/GUI.

    Section: (title, [rows]) - used and dead entries per user library.
    """
    data = scan_projects(cfg)
    sections = []

    used_lines, dead_lines = [], []
    for entry, path in _user_entries(cfg, "sym_lib_table"):
        names = _symbol_names(entry, path)
        if not names:
            continue
        dead = []
        for n in sorted(names):
            projs = _projects_for(data.syms, entry.name, n)
            if projs:
                used_lines.append("%-40s %d projects: %s"
                                  % ("%s:%s" % (entry.name, n), len(projs),
                                     ", ".join(sorted(projs))))
            else:
                dead.append(n)
        if dead:
            dead_lines.append("[%s]  (%d/%d dead): %s"
                              % (entry.name, len(dead), len(names),
                                 ", ".join(dead)))
    sections.append(("Used user symbols", used_lines))
    sections.append(("Dead symbols (no project uses them)", dead_lines))

    used_lines, dead_lines = [], []
    for entry, path in _user_entries(cfg, "fp_lib_table"):
        if not path.is_dir():
            continue
        stems = sorted(f.stem for f in path.glob("*.kicad_mod"))
        dead = []
        for n in stems:
            projs = _projects_for(data.fps, entry.name, n)
            if projs:
                used_lines.append("%-40s %d projects: %s"
                                  % ("%s:%s" % (entry.name, n), len(projs),
                                     ", ".join(sorted(projs))))
            else:
                dead.append(n)
        if dead:
            dead_lines.append("[%s]  (%d/%d dead): %s"
                              % (entry.name, len(dead), len(stems),
                                 ", ".join(dead)))
    sections.append(("Used user footprints", used_lines))
    sections.append(("Dead footprints (no board uses them)", dead_lines))
    return data, sections


def usage_of(cfg, spec):
    """Projects using the given "Lib:Name" (symbol or footprint)."""
    data = scan_projects(cfg)
    name = spec.rsplit(":", 1)[-1]
    sym_p = set(data.syms.get(spec, set())) | data.syms.get(name, set())
    fp_p = set(data.fps.get(spec, set())) | data.fps.get(name, set())
    return data, sym_p, fp_p
