"""Collect 3D Models: copy models into the user library and fix references.

Action statuses:
  ok      - the reference already points into the user library, nothing to do
  fix     - the file is already in the user library, only the footprint
            reference gets rewritten
  copy    - the file gets copied into the user library and the reference fixed
  missing - the source file could not be found
"""

import filecmp
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .backup import backup_files
from .config import to_local
from .scanner import ModelRef, expand, scan_footprints

MODEL_EXTS = {".step", ".stp", ".wrl", ".wrz"}


@dataclass
class Action:
    ref: ModelRef
    status: str
    src: Path = None
    dst: Path = None
    new_raw: str = None
    note: str = ""
    unknown_vars: list = field(default_factory=list)


def _copy(src, dst):
    """Copy a file; metadata (timestamps) best-effort - WSL drvfs rejects it."""
    shutil.copyfile(str(src), str(dst))
    try:
        shutil.copystat(str(src), str(dst))
    except OSError:
        pass


def _same_file(a, b):
    try:
        return filecmp.cmp(str(a), str(b), shallow=False)
    except OSError:
        return False


def _rel_inside(child, root):
    """Relative path of child inside root, or None (case-insensitive)."""
    c = str(child).replace("\\", "/")
    r = str(root).replace("\\", "/").rstrip("/")
    if c.lower().startswith(r.lower() + "/"):
        return c[len(r) + 1:]
    return None


def build_search_index(dirs):
    """Index: file name (lowercase) -> list of found paths."""
    index = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for f in d.rglob("*"):
            if f.suffix.lower() in MODEL_EXTS and f.is_file():
                index.setdefault(f.name.lower(), []).append(f)
    return index


def _dest_for(src, lib, filename, models_root, tvar, planned):
    """Pick a destination path; resolve name collisions with _2, _3... suffixes."""
    stem, ext = os.path.splitext(filename)
    n = 1
    note = ""
    while True:
        name = filename if n == 1 else "%s_%d%s" % (stem, n, ext)
        dst = models_root / lib / name
        key = str(dst).lower()
        prior = planned.get(key)
        if prior is not None:
            if _same_file(prior, src):
                break  # the same file is already planned for this destination
            n += 1
            note = "renamed due to a name collision"
            continue
        if dst.is_file():
            if _same_file(src, dst):
                note = "already at the destination (same content)"
                break
            n += 1
            note = "renamed due to a name collision"
            continue
        break
    planned[key] = src
    new_raw = "${%s}/%s/%s" % (tvar, lib, name)
    return dst, new_raw, note


def plan(cfg):
    """Analyse all references; returns (footprint count, list of Action)."""
    fp_count, refs = scan_footprints(cfg.footprints_root())
    return fp_count, plan_refs(refs, cfg)


def plan_refs(refs, cfg):
    """Classify a list of ModelRef into Actions (used by both CLI and GUI)."""
    env = cfg.env()
    aliases = cfg.var_aliases
    tvar = cfg.model_var
    models_root = cfg.models_root()
    index = build_search_index([to_local(d) for d in cfg.search_dirs])
    planned = {}
    actions = []

    for ref in refs:
        expanded, unknown = expand(ref.raw, env, aliases)
        src = to_local(expanded) if expanded else None

        if src is not None and src.is_file():
            rel = _rel_inside(src, models_root)
            if rel is not None:
                desired = "${%s}/%s" % (tvar, rel)
                if ref.raw == desired:
                    actions.append(Action(ref, "ok", src=src))
                else:
                    actions.append(Action(ref, "fix", src=src, new_raw=desired))
                continue
            dst, new_raw, note = _dest_for(
                src, ref.lib, ref.filename, models_root, tvar, planned)
            actions.append(Action(ref, "copy", src=src, dst=dst,
                                  new_raw=new_raw, note=note))
            continue

        hits = index.get(ref.filename.lower())
        if hits:
            src2 = hits[0]
            dst, new_raw, note = _dest_for(
                src2, ref.lib, ref.filename, models_root, tvar, planned)
            note = ("found in search_dirs; " + note).rstrip("; ")
            actions.append(Action(ref, "copy", src=src2, dst=dst,
                                  new_raw=new_raw, note=note))
        else:
            note = ("undefined variables: " + ", ".join(sorted(set(unknown)))
                    if unknown else "file does not exist")
            actions.append(Action(ref, "missing", src=src, note=note,
                                  unknown_vars=unknown))
    return actions


def apply(actions, cfg):
    """Execute copy/fix actions: backup, copy models, edit footprints."""
    todo = [a for a in actions if a.status in ("copy", "fix")]
    result = {"backup": None, "copied": 0, "edited_files": 0,
              "replaced": 0, "warnings": []}
    if not todo:
        return result

    files = sorted({a.ref.fp_file for a in todo})
    result["backup"] = backup_files(files, cfg.backups_root(),
                                    cfg.footprints_root())

    # copy models (deduplicate identical src->dst pairs)
    done = set()
    for a in todo:
        if a.status != "copy":
            continue
        key = (str(a.src).lower(), str(a.dst).lower())
        if key in done:
            continue
        done.add(key)
        a.dst.parent.mkdir(parents=True, exist_ok=True)
        if not a.dst.is_file():
            _copy(a.src, a.dst)
            result["copied"] += 1
        # sibling files with the same stem (e.g. .wrl next to .step)
        for ext in MODEL_EXTS:
            if ext == a.src.suffix.lower():
                continue
            side = a.src.with_suffix(ext)
            if side.is_file():
                dside = a.dst.with_suffix(ext)
                if not dside.exists():
                    _copy(side, dside)
                    result["copied"] += 1

    # rewrite references in footprints
    by_file = {}
    for a in todo:
        by_file.setdefault(a.ref.fp_file, []).append((a.ref.raw, a.new_raw))

    for fp, pairs in sorted(by_file.items()):
        try:
            with open(str(fp), "r", encoding="utf-8", newline="") as f:
                text = f.read()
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
                    "%s: reference not found in file: %s" % (fp.name, raw))
        if text != orig:
            with open(str(fp), "w", encoding="utf-8", newline="") as f:
                f.write(text)
            result["edited_files"] += 1
    return result
