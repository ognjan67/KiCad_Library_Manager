"""Convert Libraries: legacy .lib -> .kicad_sym via kicad-cli.

Deliberately does NOT change sym-lib-table entries: e.g. a SamacSys
Library Loader inbox (.lib) must stay in the old format because the
Loader keeps adding new components to it. The conversion produces a
snapshot from which components are then imported into the user library
(kilm import "path.kicad_sym:Name").
"""

import subprocess
from pathlib import Path

from .config import safe_is_file, to_local
from .libtables import resolve_entries
from .scanner import expand


def find_kicad_cli(cfg):
    p = getattr(cfg, "kicad_cli", None)
    if p:
        p = to_local(p)
        if p.is_file():
            return p
    # derive from KICAD10_SYMBOL_DIR: <root>/share/kicad/symbols -> <root>/bin/
    val = cfg.env().get("KICAD10_SYMBOL_DIR")
    if val:
        root = to_local(val).parent.parent.parent
        for name in ("bin/kicad-cli.exe", "bin/kicad-cli"):
            c = root / name
            if c.is_file():
                return c
    return None


def _resolve_lib(cfg, spec):
    """Spec is a nickname from sym-lib-table or a direct path to a .lib."""
    if "/" in spec or "\\" in spec or spec.lower().endswith(".lib"):
        return to_local(spec), None
    table = to_local(cfg.sym_lib_table)
    if safe_is_file(table):
        for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
            if e.name == spec:
                expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
                if unknown:
                    return None, "unknown variables in uri: %s" % ", ".join(unknown)
                return to_local(expanded), None
    return None, "library '%s' is not in sym-lib-table" % spec


def convert_lib(cfg, spec, out=None):
    """Convert a .lib to .kicad_sym. Returns (output path, messages)."""
    src, err = _resolve_lib(cfg, spec)
    if err:
        raise ValueError(err)
    if not safe_is_file(src):
        raise ValueError("file does not exist: %s" % src)
    if src.suffix.lower() != ".lib":
        raise ValueError("not a legacy .lib library: %s" % src)
    dst = to_local(out) if out else src.with_suffix(".kicad_sym")
    cli = find_kicad_cli(cfg)
    if cli is None:
        raise ValueError('kicad-cli not found - set "kicad_cli" in config.json')

    cmd = [str(cli), "sym", "upgrade", str(src), "-o", str(dst)]
    try:
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except OSError as e:
        raise ValueError(
            "kicad-cli cannot be started from this environment (%s).\n"
            "Run on Windows:\n  %s" % (e, subprocess.list2cmdline(cmd)))
    msgs = [ln for ln in (run.stdout + run.stderr).splitlines() if ln.strip()]
    if run.returncode != 0 or not dst.is_file():
        raise ValueError("kicad-cli failed (code %d):\n%s\nCommand: %s"
                         % (run.returncode, "\n".join(msgs),
                            subprocess.list2cmdline(cmd)))
    return dst, msgs
