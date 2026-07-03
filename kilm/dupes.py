"""Find Duplicate Models: duplicate 3D models in the user library.

- "exact" groups: identical content (hash) -> can be merged automatically:
  footprint references get redirected to the canonical file, the extras
  are moved to kicad_tools/attic/dupes/.
- "name" groups: similar name, different content -> report only (manual call).
"""

import hashlib
import re
import shutil
from dataclasses import dataclass, field

from .backup import backup_files
from .collect import MODEL_EXTS
from .config import TOOL_ROOT, to_local
from .scanner import expand, scan_footprints

# suffixes that usually come from copying/versioning: X(1), X_v2, X_copy, X_2
_NOISE_RE = re.compile(r"(\(\d+\)|[_\- ](v?\d+|copy|new|old|final))+$", re.I)


@dataclass
class DupeGroup:
    kind: str              # "exact" | "name"
    files: list            # [Path]
    size: int = 0
    canonical: object = None
    refs: dict = field(default_factory=dict)  # str(path).lower() -> [ModelRef]


def _md5(path):
    h = hashlib.md5()
    with open(str(path), "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm_stem(path):
    stem = path.stem.lower()
    stem = _NOISE_RE.sub("", stem)
    return re.sub(r"[^a-z0-9]", "", stem)


def _ref_index(cfg):
    """Mapping: resolved model path (lowercase) -> [ModelRef]."""
    _, refs = scan_footprints(cfg.footprints_root())
    index = {}
    for ref in refs:
        expanded, unknown = expand(ref.raw, cfg.env(), cfg.var_aliases)
        if unknown:
            continue
        key = str(to_local(expanded)).replace("\\", "/").lower()
        index.setdefault(key, []).append(ref)
    return index


def plan_dupes(cfg, with_refs=True):
    """Return (exact groups, name groups). Slower with_refs (full fp scan)."""
    root = cfg.models_root()
    files = sorted(f for f in root.rglob("*")
                   if f.is_file() and f.suffix.lower() in MODEL_EXTS)

    by_size = {}
    for f in files:
        try:
            by_size.setdefault(f.stat().st_size, []).append(f)
        except OSError:
            continue

    exact = []
    in_exact = set()
    for size, group in sorted(by_size.items()):
        if len(group) < 2:
            continue
        by_hash = {}
        for f in group:
            by_hash.setdefault(_md5(f), []).append(f)
        for g in by_hash.values():
            if len(g) > 1:
                exact.append(DupeGroup("exact", sorted(g), size))
                in_exact.update(g)

    by_name = {}
    for f in files:
        by_name.setdefault((_norm_stem(f), f.suffix.lower()), []).append(f)
    name_groups = []
    for g in by_name.values():
        if len(g) < 2:
            continue
        # skip when the whole group already forms a single exact group
        if any(set(g) <= set(e.files) for e in exact):
            continue
        name_groups.append(DupeGroup("name", sorted(g)))

    if with_refs and (exact or name_groups):
        index = _ref_index(cfg)
        for grp in exact + name_groups:
            for f in grp.files:
                key = str(f).replace("\\", "/").lower()
                grp.refs[key] = index.get(key, [])

    # canonical file: most references, then the shorter name
    for grp in exact:
        grp.canonical = max(
            grp.files,
            key=lambda f: (len(grp.refs.get(str(f).replace("\\", "/").lower(), [])),
                           -len(f.name), str(f).lower()))
    return exact, name_groups


def apply_dupes(cfg, exact_groups):
    """Merge exact groups: redirect references, move extras to the attic."""
    root = cfg.models_root()
    attic = TOOL_ROOT / "attic" / "dupes"
    result = {"backup": None, "moved": 0, "edited_files": 0,
              "replaced": 0, "warnings": []}

    edits = {}  # fp_file -> [(old_raw, new_raw)]
    moves = []
    for grp in exact_groups:
        try:
            rel = grp.canonical.relative_to(root)
        except ValueError:
            result["warnings"].append(
                "canonical file outside the library, skipping: %s" % grp.canonical)
            continue
        new_raw = "${%s}/%s" % (cfg.model_var, str(rel).replace("\\", "/"))
        for f in grp.files:
            if f == grp.canonical:
                continue
            for ref in grp.refs.get(str(f).replace("\\", "/").lower(), []):
                edits.setdefault(ref.fp_file, []).append((ref.raw, new_raw))
            moves.append(f)

    if edits:
        result["backup"] = backup_files(
            sorted(edits), cfg.backups_root(), cfg.footprints_root())
        for fp, pairs in sorted(edits.items()):
            try:
                with open(str(fp), "r", encoding="utf-8", newline="") as h:
                    text = h.read()
            except UnicodeDecodeError:
                result["warnings"].append("%s: not UTF-8, skipped" % fp)
                continue
            orig = text
            for raw, new_raw in dict.fromkeys(pairs):
                old = '"%s"' % raw
                if old in text:
                    result["replaced"] += text.count(old)
                    text = text.replace(old, '"%s"' % new_raw)
                else:
                    result["warnings"].append(
                        "%s: reference not found: %s" % (fp.name, raw))
            if text != orig:
                with open(str(fp), "w", encoding="utf-8", newline="") as h:
                    h.write(text)
                result["edited_files"] += 1

    for f in moves:
        try:
            rel = f.relative_to(root)
        except ValueError:
            rel = f.name
        dst = attic / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            result["warnings"].append("already in the attic, skipping: %s" % f)
            continue
        shutil.move(str(f), str(dst))
        result["moved"] += 1
    return result
