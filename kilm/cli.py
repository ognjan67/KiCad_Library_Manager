"""Command line interface: python -m kilm <command>."""

import argparse
import sys
from collections import Counter

from . import __version__
from .config import Config
from .collect import apply, plan
from .scanner import VAR_RE

STATUS_LABELS = [
    ("ok", "OK (already in user library)"),
    ("fix", "References to fix"),
    ("copy", "Models to copy"),
    ("missing", "Missing"),
]


def _ref_label(a):
    return "%s / %s" % (a.ref.lib, a.ref.fp_name)


def cmd_scan(cfg, args):
    fp_count, actions = plan(cfg)
    counts = Counter(a.status for a in actions)
    print("Footprint library:    %s" % cfg.footprints_root())
    print("3D models (target):   %s" % cfg.models_root())
    print()
    print("Footprints:           %d" % fp_count)
    print("3D model references:  %d" % len(actions))
    for status, label in STATUS_LABELS:
        print("  %-28s %d" % (label + ":", counts.get(status, 0)))
    missing_vars = Counter()
    for a in actions:
        if a.status == "missing":
            m = VAR_RE.match(a.ref.raw)
            missing_vars[m.group(1) if m else "(no variable)"] += 1
    if missing_vars:
        print()
        print("Missing references by variable:")
        for var, n in missing_vars.most_common():
            print("  %-28s %d" % (var + ":", n))
    return 0


def cmd_vars(cfg, args):
    env = cfg.env()
    print("KiCad variables (%s):" % (cfg.kicad_common or "extra_vars"))
    for name in sorted(env):
        print("  %-26s = %s" % (name, env[name]))
    if cfg.var_aliases:
        print()
        print("Aliases (config.json):")
        for name in sorted(cfg.var_aliases):
            print("  %-26s -> %s" % (name, cfg.var_aliases[name]))
    print()
    print("Target variable: %s" % cfg.model_var)
    return 0


def cmd_missing(cfg, args):
    _, actions = plan(cfg)
    missing = [a for a in actions if a.status == "missing"]
    if not missing:
        print("All 3D models were found.")
        return 0
    by_lib = {}
    for a in missing:
        by_lib.setdefault(a.ref.lib, []).append(a)
    for lib in sorted(by_lib):
        print("[%s]  (%d)" % (lib, len(by_lib[lib])))
        for a in by_lib[lib]:
            print("  %-40s %s" % (a.ref.fp_name, a.ref.raw))
        print()
    print("Total missing: %d references" % len(missing))
    print("Tip: add folders containing models to \"search_dirs\" in config.json")
    print("and 'collect' will find them by file name.")
    return 0


def cmd_collect(cfg, args):
    fp_count, actions = plan(cfg)
    counts = Counter(a.status for a in actions)
    todo = [a for a in actions if a.status in ("fix", "copy")]

    print("Plan (footprints: %d, references: %d):" % (fp_count, len(actions)))
    for status, label in STATUS_LABELS:
        print("  %-28s %d" % (label + ":", counts.get(status, 0)))
    print()

    shown = todo if args.all else todo[: args.limit]
    for a in shown:
        line = "[%-4s] %s: %s -> %s" % (
            a.status.upper(), _ref_label(a), a.ref.raw, a.new_raw)
        if a.note:
            line += "   (%s)" % a.note
        print(line)
    if len(todo) > len(shown):
        print("... and %d more actions (--all to show them)"
              % (len(todo) - len(shown)))
    print()

    if not todo:
        print("Nothing to do.")
        return 0

    if not args.apply:
        print("This was a dry run. Run with --apply to execute")
        print("(footprints are backed up automatically before changes).")
        return 0

    result = apply(actions, cfg)
    print("Backup:            %s" % result["backup"])
    print("Files copied:      %d" % result["copied"])
    print("Edited .kicad_mod files: %d (replaced references: %d)"
          % (result["edited_files"], result["replaced"]))
    for w in result["warnings"]:
        print("WARNING: %s" % w)
    return 0


def cmd_search(cfg, args):
    from .importer import search_symbols
    hits = search_symbols(cfg, args.text)
    for lib, name, disabled in hits:
        flag = "  (disabled in KiCad)" if disabled else ""
        print("%s:%s%s" % (lib, name, flag))
    print()
    print("Found: %d" % len(hits))
    if hits:
        print('Import with: python -m kilm import "%s:%s"'
              % (hits[0][0], hits[0][1]))
    return 0


def cmd_import(cfg, args):
    from .importer import apply_import, plan_import
    plan = plan_import(cfg, args.spec)
    if plan.errors:
        for e in plan.errors:
            print("ERROR: %s" % e)
        return 1
    print("Symbols to import:  %s -> %s"
          % (", ".join(plan.symbol_names), plan.target_sym_file))
    if plan.fp_final:
        print("Footprint:          %s -> %s" % (plan.fp_final, plan.fp_dst))
    for fc in plan.copies:
        print("Copy (%s): %s -> %s" % (fc.note, fc.src, fc.dst))
    for w in plan.warnings:
        print("WARNING: %s" % w)
    print()
    if not args.apply:
        print("This was a dry run. Run with --apply to execute.")
        print("IMPORTANT: keep KiCad closed (library tables get updated).")
        return 0
    result = apply_import(cfg, plan)
    print("Imported symbols:   %d (%s)"
          % (len(result["symbols"]), ", ".join(result["symbols"])))
    if result["footprint"]:
        print("Footprint:          %s" % result["footprint"])
    print("Files copied:       %d" % result["copied"])
    if result["backup"]:
        print("Backup:             %s" % result["backup"])
    for m in result["table_changes"]:
        print("Table:              %s" % m)
    return 0


def _print_dep(node, indent=0):
    from .deps import STATUS_TEXT
    line = "%s%-11s %-50s [%s]" % ("  " * indent, node.kind + ":",
                                   node.name, STATUS_TEXT[node.status])
    if node.path is not None and node.status in ("ok", "missing"):
        line += "  %s" % node.path
    if node.note:
        line += "   (%s)" % node.note
    print(line)
    for c in node.children:
        _print_dep(c, indent + 1)


def cmd_deps(cfg, args):
    from .deps import deps_for_footprint, deps_for_symbol
    if args.spec.lower().endswith(".kicad_mod"):
        root = deps_for_footprint(cfg, args.spec)
    else:
        root = deps_for_symbol(cfg, args.spec)
    _print_dep(root)
    return 0 if root.status == "ok" else 1


def cmd_convert(cfg, args):
    from .convert import convert_lib
    try:
        dst, msgs = convert_lib(cfg, args.spec, args.out)
    except ValueError as e:
        print("ERROR: %s" % e)
        return 1
    for m in msgs:
        print(m)
    print("Converted: %s" % dst)
    print()
    print("Note: the sym-lib-table entry was NOT changed (on purpose).")
    print("Import components from the converted library with:")
    print('  python -m kilm import "%s:SymbolName" --apply' % dst)
    return 0


def cmd_usage(cfg, args):
    from .usage import usage_of, usage_report
    if args.spec:
        data, sym_p, fp_p = usage_of(cfg, args.spec)
        if sym_p:
            print("As a symbol in %d projects: %s"
                  % (len(sym_p), ", ".join(sorted(sym_p))))
        if fp_p:
            print("As a footprint in %d projects: %s"
                  % (len(fp_p), ", ".join(sorted(fp_p))))
        if not sym_p and not fp_p:
            print("No project uses: %s" % args.spec)
        return 0
    data, sections = usage_report(cfg)
    print("Projects in %s: %d"
          % (" + ".join(cfg.projects_dirs), len(data.projects)))
    print("Files: %d .kicad_sch, %d legacy .sch, %d .kicad_pcb, %d legacy .brd"
          % (data.stats["kicad_sch"], data.stats["sch"],
             data.stats["kicad_pcb"], data.stats["brd"]))
    for title, lines in sections:
        print()
        print("=== %s ===" % title)
        if lines:
            for ln in lines:
                print("  " + ln)
        else:
            print("  (none)")
    return 0


def cmd_dupes(cfg, args):
    from .dupes import apply_dupes, plan_dupes
    exact, name_groups = plan_dupes(cfg)
    if not exact and not name_groups:
        print("No duplicate 3D models found.")
        return 0

    def _refcount(grp, f):
        return len(grp.refs.get(str(f).replace("\\", "/").lower(), []))

    if exact:
        print("=== Exact duplicates (identical content) ===")
        for i, grp in enumerate(exact, 1):
            print("[%d]  %.1f MB" % (i, grp.size / 1048576.0))
            for f in grp.files:
                mark = "* " if f == grp.canonical else "  "
                action = "canonical" if f == grp.canonical \
                    else "-> redirect references and move to attic"
                print("  %s%-70s (%d ref)  %s"
                      % (mark, f, _refcount(grp, f), action))
        print()
    if name_groups:
        print("=== Similar names, different content (review manually) ===")
        for grp in name_groups:
            print("  " + "  |  ".join(f.name for f in grp.files))
        print()

    if not exact:
        return 0
    if not args.apply:
        print("Run with --apply to merge the exact duplicates (with backup).")
        return 0
    result = apply_dupes(cfg, exact)
    print("Moved to attic:    %d files" % result["moved"])
    print("Edited footprints: %d (references: %d)"
          % (result["edited_files"], result["replaced"]))
    if result["backup"]:
        print("Backup:            %s" % result["backup"])
    for w in result["warnings"]:
        print("WARNING: %s" % w)
    return 0


def cmd_backup(cfg, args):
    from .backup import backup_library
    print("Backing up the whole library (this may take a while)...")

    def progress(n, f):
        print("  %d files... (%s)" % (n, f.name))

    zpath, count = backup_library(cfg, progress)
    size_mb = zpath.stat().st_size / (1024.0 * 1024.0)
    print()
    print("Backup finished: %s" % zpath)
    print("Files: %d, size: %.1f MB" % (count, size_mb))
    return 0


def cmd_gui(cfg, args):
    try:
        from .gui import run_gui
    except ImportError as e:
        print("The GUI requires PySide6. Install it with:")
        print("  pip install PySide6")
        print("(detail: %s)" % e)
        return 1
    return run_gui(cfg)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    p = argparse.ArgumentParser(
        prog="kilm",
        description="KiCad Library Manager v%s" % __version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="overview of 3D model references in the library")
    sub.add_parser("vars", help="show KiCad variables and aliases")
    sub.add_parser("missing", help="list missing 3D models")

    pc = sub.add_parser("collect",
                        help="collect 3D models into the user library and fix references")
    pc.add_argument("--apply", action="store_true",
                    help="execute (without this, only a dry-run plan is shown)")
    pc.add_argument("--limit", type=int, default=40,
                    help="how many actions to show in the plan (default 40)")
    pc.add_argument("--all", action="store_true", help="show all actions")

    ps = sub.add_parser("search", help="search symbols across all KiCad libraries")
    ps.add_argument("text", help="part of a symbol name (e.g. MAX485)")

    pi = sub.add_parser("import",
                        help="import symbol + footprint + 3D + datasheet into the user library")
    pi.add_argument("spec", help='"Library:Symbol" (e.g. Interface_UART:MAX485)')
    pi.add_argument("--apply", action="store_true",
                    help="execute (without this, only a dry-run plan is shown)")

    pd = sub.add_parser("deps", help="dependencies of a symbol or footprint")
    pd.add_argument("spec",
                    help='"Library:Symbol" or a path to a .kicad_mod file')

    pcv = sub.add_parser("convert",
                         help="convert a legacy .lib to .kicad_sym (via kicad-cli)")
    pcv.add_argument("spec", help="nickname from sym-lib-table or a path to a .lib")
    pcv.add_argument("-o", "--out", default=None,
                     help="output .kicad_sym (default: next to the source)")

    pu = sub.add_parser("usage",
                        help="component usage across projects + dead components")
    pu.add_argument("spec", nargs="?", default=None,
                    help='optional "Lib:Name" - list projects that use it')

    pdu = sub.add_parser("dupes", help="find duplicate 3D models")
    pdu.add_argument("--apply", action="store_true",
                     help="merge exact duplicates: redirect references, move extras to attic")

    sub.add_parser("backup", help="zip backup of the whole user library")

    sub.add_parser("gui", help="start the Library Explorer GUI (requires PySide6)")

    args = p.parse_args(argv)
    cfg = Config.load()
    handlers = {"scan": cmd_scan, "vars": cmd_vars,
                "missing": cmd_missing, "collect": cmd_collect,
                "search": cmd_search, "import": cmd_import,
                "deps": cmd_deps, "dupes": cmd_dupes,
                "usage": cmd_usage, "backup": cmd_backup,
                "convert": cmd_convert, "gui": cmd_gui}
    return handlers[args.cmd](cfg, args)
