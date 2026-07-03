"""Import to User: import a symbol + footprint + 3D models + datasheet.

plan_import() analyses what would be copied/changed (touches nothing),
apply_import() executes the plan with a backup. References are rewritten
to the user library (e.g. "Interface_UART:MAX485" -> "user:MAX485").
"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .backup import backup_files
from .collect import MODEL_EXTS, _copy, _same_file
from .config import safe_is_file, to_local
from .libtables import add_entry, read_table, resolve_entries
from .scanner import MODEL_RE, expand
from .sexpr import children, find_blocks, parse

_EXTENDS_RE = re.compile(r'\(extends\s+"([^"]+)"')
_URL_RE = re.compile(r"^(https?|ftp)://", re.I)


@dataclass
class FileCopy:
    src: Path
    dst: Path
    note: str = ""


@dataclass
class ImportPlan:
    spec: str
    symbol_names: list = field(default_factory=list)
    sym_blocks: list = field(default_factory=list)
    target_sym_file: Path = None
    fp_final: str = ""
    fp_text: str = None
    fp_dst: Path = None
    copies: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors


def _find_sym_lib(cfg, lib_part):
    """Return the source .kicad_sym path for the 'Lib' part of a spec."""
    if "/" in lib_part or "\\" in lib_part or lib_part.lower().endswith(".kicad_sym"):
        return to_local(lib_part), None
    table = to_local(cfg.sym_lib_table)
    if not safe_is_file(table):
        return None, "sym-lib-table not found: %s" % table
    for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
        if e.name == lib_part:
            if e.type != "KiCad":
                return None, ("library '%s' is of type %s - only KiCad "
                              "(.kicad_sym) is supported" % (lib_part, e.type))
            expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
            if unknown:
                return None, ("unknown variables in uri: %s" % ", ".join(unknown))
            return to_local(expanded), None
    return None, "library '%s' is not in sym-lib-table" % lib_part


def _find_fp_dir(cfg, nick):
    """Return the footprint library folder for a nickname from fp-lib-table."""
    table = to_local(cfg.fp_lib_table)
    if not safe_is_file(table):
        return None, "fp-lib-table not found: %s" % table
    for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
        if e.name == nick:
            if e.type != "KiCad":
                return None, "footprint library '%s' is of type %s" % (nick, e.type)
            expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
            if unknown:
                return None, "unknown variables in uri: %s" % ", ".join(unknown)
            return to_local(expanded), None
    return None, "footprint library '%s' is not in fp-lib-table" % nick


def _free_name(base, exists, same):
    """Find a free name: base, base_2, base_3... exists/same are callables."""
    n = 1
    while True:
        name = base if n == 1 else "%s_%d" % (base, n)
        if not exists(name) or same(name):
            return name, (n > 1)
        n += 1


def _replace_property(block, prop, new_value):
    pat = re.compile(r'(\(property\s+"%s"\s+)"[^"]*"' % re.escape(prop))
    return pat.sub(lambda m: m.group(1) + '"' + new_value + '"', block, count=1)


def _symbol_blocks(src_file, text):
    """Mapping of symbol name -> symbol block text.

    For .kicad_sym: symbols at the file root. For .kicad_sch: embedded
    symbols from the (lib_symbols ...) section - "Lib:Name" names are
    stripped to "Name" (rescuing a symbol from a project when its original
    library no longer exists).
    """
    if src_file.suffix.lower() == ".kicad_sch":
        out = {}
        for _, s, e in find_blocks(text, "lib_symbols"):
            sub = text[s:e]
            for name, s2, e2 in find_blocks(sub, "symbol"):
                if not name:
                    continue
                block = sub[s2:e2]
                plain = name.rsplit(":", 1)[-1]
                if ":" in name:
                    block = block.replace('"%s"' % name, '"%s"' % plain, 1)
                out.setdefault(plain, block)
                out.setdefault(name, block)
        return out
    return {n: text[s:e] for n, s, e in find_blocks(text, "symbol") if n}


def plan_import(cfg, spec):
    plan = ImportPlan(spec=spec)
    if ":" not in spec:
        plan.errors.append('expected "Library:Symbol" (e.g. Interface_UART:MAX485)')
        return plan
    lib_part, sym_name = spec.rsplit(":", 1)

    src_file, err = _find_sym_lib(cfg, lib_part)
    if err:
        plan.errors.append(err)
        return plan
    if not safe_is_file(src_file):
        plan.errors.append("source file does not exist: %s" % src_file)
        return plan

    text = src_file.read_text(encoding="utf-8", errors="replace")
    bmap = _symbol_blocks(src_file, text)
    if sym_name not in bmap:
        plan.errors.append("symbol '%s' not found in %s" % (sym_name, src_file.name))
        near = [n for n in bmap if sym_name.lower() in n.lower()]
        if near:
            plan.errors.append("similar names: " + ", ".join(sorted(near)[:8]))
        return plan

    # the main symbol + its chain of 'extends' parents
    queue = [sym_name]
    while queue:
        nm = queue.pop(0)
        if nm in plan.symbol_names:
            continue
        if nm not in bmap:
            plan.warnings.append("parent '%s' (extends) not found" % nm)
            continue
        block = bmap[nm]
        plan.symbol_names.append(nm)
        plan.sym_blocks.append(block)
        m = _EXTENDS_RE.search(block)
        if m:
            queue.append(m.group(1))

    # name collisions in the target symbol library
    plan.target_sym_file = to_local(cfg.import_symbol_file)
    if plan.target_sym_file.is_file():
        existing = {n for n, _, _ in find_blocks(
            plan.target_sym_file.read_text(encoding="utf-8", errors="replace"),
            "symbol")}
        clash = [n for n in plan.symbol_names if n in existing]
        if clash:
            plan.errors.append("symbol already exists in %s: %s"
                               % (plan.target_sym_file.name, ", ".join(clash)))
            return plan

    # properties: the main symbol, with empty ones inherited from extends parents
    props = {}
    for block in plan.sym_blocks:
        node = parse(block)
        for p in children(node, "property"):
            if (len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str)
                    and p[2] and not props.get(p[1])):
                props[p[1]] = p[2]

    # ---- footprint ----
    fp_prop = props.get("Footprint", "")
    if not fp_prop:
        plan.warnings.append("the symbol has no footprint defined")
    elif ":" not in fp_prop:
        plan.warnings.append("footprint reference without a library: %s" % fp_prop)
    else:
        nick, fpname = fp_prop.split(":", 1)
        fp_dir, err = _find_fp_dir(cfg, nick)
        src_fp = fp_dir / (fpname + ".kicad_mod") if fp_dir else None
        if err:
            plan.warnings.append("footprint: " + err)
        elif not src_fp.is_file():
            plan.warnings.append("footprint file does not exist: %s" % src_fp)
        else:
            fp_text = src_fp.read_text(encoding="utf-8", errors="replace")
            dst_dir = to_local(cfg.import_footprint_dir)

            def fp_exists(name):
                return (dst_dir / (name + ".kicad_mod")).is_file()

            def fp_same(name):
                return _same_file(src_fp, dst_dir / (name + ".kicad_mod"))

            final, renamed = _free_name(fpname, fp_exists, fp_same)
            plan.fp_final = final
            plan.fp_dst = dst_dir / (final + ".kicad_mod")
            if fp_exists(final) and fp_same(final):
                plan.warnings.append(
                    "footprint already in the target (same content) - skipping copy")
            else:
                if renamed:
                    plan.warnings.append(
                        "footprint renamed to '%s' (name collision)" % final)
                    fp_text = re.sub(r'\(footprint\s+"[^"]*"',
                                     '(footprint "%s"' % final, fp_text, count=1)
                # ---- 3D models referenced by the footprint ----
                models_root = cfg.models_root() / cfg.import_models_subdir
                for raw in MODEL_RE.findall(fp_text):
                    filename = re.split(r"[\\/]", raw)[-1]
                    expanded, unknown = expand(raw, cfg.env(), cfg.var_aliases)
                    src_m = to_local(expanded) if expanded else None
                    if src_m is None or not src_m.is_file():
                        plan.warnings.append(
                            "3D model not found, reference kept: %s" % raw)
                        continue

                    def m_exists(name):
                        return (models_root / name).is_file()

                    def m_same(name):
                        return _same_file(src_m, models_root / name)

                    stem, ext = os.path.splitext(filename)
                    mfinal, _ = _free_name(
                        stem, lambda nm: m_exists(nm + ext),
                        lambda nm: m_same(nm + ext))
                    dst_m = models_root / (mfinal + ext)
                    new_raw = "${%s}/%s/%s%s" % (cfg.model_var,
                                                 cfg.import_models_subdir,
                                                 mfinal, ext)
                    if not (m_exists(mfinal + ext) and m_same(mfinal + ext)):
                        plan.copies.append(FileCopy(src_m, dst_m, "3D model"))
                    fp_text = fp_text.replace('"%s"' % raw, '"%s"' % new_raw)
                plan.fp_text = fp_text
            new_ref = "%s:%s" % (cfg.import_footprint_lib, final)
            plan.sym_blocks[0] = _replace_property(
                plan.sym_blocks[0], "Footprint", new_ref)

    # ---- datasheet ----
    ds = props.get("Datasheet", "")
    if ds and ds != "~" and not _URL_RE.match(ds):
        expanded, unknown = expand(ds, cfg.env(), cfg.var_aliases)
        src_d = to_local(expanded) if expanded else None
        if src_d is not None and src_d.is_file():
            dst_d = to_local(cfg.import_datasheets_dir) / src_d.name
            new_ds = cfg.var_ref_for(dst_d)
            if not (dst_d.is_file() and _same_file(src_d, dst_d)):
                plan.copies.append(FileCopy(src_d, dst_d, "datasheet"))
            plan.sym_blocks[0] = _replace_property(
                plan.sym_blocks[0], "Datasheet", new_ds)
        else:
            plan.warnings.append("datasheet not found as a file: %s" % ds)

    return plan


def ensure_tables(cfg):
    """Register the target user libraries in the KiCad tables if missing.

    Returns a list of messages. KiCad must be closed for the changes to
    survive.
    """
    msgs = []
    jobs = [
        (to_local(cfg.sym_lib_table), cfg.import_symbol_lib,
         cfg.var_ref_for(cfg.import_symbol_file), "kilm user symbols"),
        (to_local(cfg.fp_lib_table), cfg.import_footprint_lib,
         cfg.var_ref_for(cfg.import_footprint_dir), "kilm user footprints"),
    ]
    for table, name, uri, descr in jobs:
        if not safe_is_file(table):
            msgs.append("table does not exist, skipping: %s" % table)
            continue
        if any(e.name == name for e in read_table(table)):
            continue
        backup_files([table], to_local(cfg.backups_root()), table.parent,
                     label="libtable")
        add_entry(table, name, uri, descr)
        msgs.append("added '%s' to %s" % (name, table.name))
    return msgs


_EMPTY_SYM_LIB = ('(kicad_symbol_lib\n'
                  '  (version 20241209)\n'
                  '  (generator "kilm")\n'
                  '  (generator_version "%s")\n'
                  ')\n' % __version__)


def apply_import(cfg, plan):
    """Execute the plan: backup, write symbols, footprint, file copies, tables."""
    if not plan.ok:
        raise ValueError("the plan has errors: %s" % "; ".join(plan.errors))
    result = {"backup": None, "symbols": list(plan.symbol_names),
              "footprint": plan.fp_final or None, "copied": 0,
              "table_changes": [], "warnings": list(plan.warnings)}

    target = plan.target_sym_file
    if target.is_file():
        result["backup"] = backup_files(
            [target], cfg.backups_root(), target.parent, label="symbols")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(str(target), "w", encoding="utf-8", newline="") as f:
            f.write(_EMPTY_SYM_LIB)

    # insert the symbols just before the final closing paren
    with open(str(target), "r", encoding="utf-8", newline="") as f:
        text = f.read()
    idx = text.rfind(")")
    if idx < 0:
        raise ValueError("malformed .kicad_sym: %s" % target)
    insert = "".join("  %s\n" % b for b in plan.sym_blocks)
    if not text[:idx].endswith("\n"):
        insert = "\n" + insert
    with open(str(target), "w", encoding="utf-8", newline="") as f:
        f.write(text[:idx] + insert + text[idx:])

    # footprint
    if plan.fp_text is not None and plan.fp_dst is not None:
        plan.fp_dst.parent.mkdir(parents=True, exist_ok=True)
        with open(str(plan.fp_dst), "w", encoding="utf-8", newline="") as f:
            f.write(plan.fp_text)

    # file copies (3D models + datasheets) and their sibling files
    for fc in plan.copies:
        fc.dst.parent.mkdir(parents=True, exist_ok=True)
        if not fc.dst.is_file():
            _copy(fc.src, fc.dst)
            result["copied"] += 1
        if fc.src.suffix.lower() in MODEL_EXTS:
            for ext in MODEL_EXTS:
                if ext == fc.src.suffix.lower():
                    continue
                side = fc.src.with_suffix(ext)
                if side.is_file() and not fc.dst.with_suffix(ext).exists():
                    _copy(side, fc.dst.with_suffix(ext))
                    result["copied"] += 1

    result["table_changes"] = ensure_tables(cfg)
    return result


def search_symbols(cfg, needle, include_disabled=True):
    """Search all .kicad_sym libraries from sym-lib-table by symbol name."""
    table = to_local(cfg.sym_lib_table)
    hits = []
    if not safe_is_file(table):
        return hits
    needle = needle.lower()
    for e in resolve_entries(table, cfg.env(), cfg.var_aliases):
        if e.type != "KiCad":
            continue
        if e.disabled and not include_disabled:
            continue
        expanded, unknown = expand(e.uri, cfg.env(), cfg.var_aliases)
        if unknown:
            continue
        f = to_local(expanded)
        if not safe_is_file(f):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        for name, _, _ in find_blocks(text, "symbol"):
            if name and needle in name.lower():
                hits.append((e.name, name, e.disabled))
    return hits
