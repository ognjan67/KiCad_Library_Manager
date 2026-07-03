"""Scanning footprint libraries for 3D model references."""

import re
from dataclasses import dataclass
from pathlib import Path

MODEL_RE = re.compile(r'\(model\s+"([^"]+)"')
VAR_RE = re.compile(r"\$\{([^}]+)\}")


@dataclass
class ModelRef:
    fp_file: Path  # full path to the .kicad_mod file
    lib: str       # library name (without .pretty)
    raw: str       # model path exactly as written in the file

    @property
    def fp_name(self):
        return self.fp_file.stem

    @property
    def filename(self):
        return re.split(r"[\\/]", self.raw)[-1]


def scan_footprints(root):
    """Return (footprint count, list of ModelRef) for all *.kicad_mod under root."""
    fp_count = 0
    refs = []
    for fp in sorted(root.rglob("*.kicad_mod")):
        fp_count += 1
        lib = fp.parent.name
        if lib.lower().endswith(".pretty"):
            lib = lib[: -len(".pretty")]
        text = fp.read_text(encoding="utf-8", errors="replace")
        for m in MODEL_RE.finditer(text):
            refs.append(ModelRef(fp, lib, m.group(1)))
    return fp_count, refs


def expand(raw, env, aliases):
    """Substitute ${VAR}s. Returns (path or None, [unknown variables])."""
    unknown = []

    def sub(m):
        name = aliases.get(m.group(1), m.group(1))
        val = env.get(name)
        if val is None:
            unknown.append(m.group(1))
            return m.group(0)
        return val.rstrip("\\/")

    out = VAR_RE.sub(sub, raw)
    return (None if unknown else out), unknown
