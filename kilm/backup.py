"""Backups: files before modification and the whole library."""

import datetime
import zipfile


def backup_files(files, backup_root, base_dir, label="footprints"):
    """Zip the given files before modifying them. Returns the zip path."""
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    zpath = backup_root / ("%s_%s.zip" % (label, stamp))
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(set(files)):
            try:
                arc = f.relative_to(base_dir)
            except ValueError:
                arc = f.name
            z.write(f, str(arc))
    return zpath


def backup_library(cfg, progress=None):
    """Zip the whole user library + KiCad tables + tool config.

    progress: optional callback(file_count, current_path).
    Returns (zip path, file count).
    """
    from .config import CONFIG_FILE, to_local

    user_root = to_local(cfg.kicad_user)
    out_dir = cfg.backups_root()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    zpath = out_dir / ("KiCadLib_%s.zip" % stamp)

    extras = [to_local(p) for p in
              (cfg.kicad_common, cfg.sym_lib_table, cfg.fp_lib_table) if p]
    count = 0
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(user_root.rglob("*")):
            if not f.is_file():
                continue
            arc = "kicad_user/%s" % f.relative_to(user_root)
            z.write(f, arc)
            count += 1
            if progress and count % 100 == 0:
                progress(count, f)
        for f in extras:
            if f.is_file():
                z.write(f, "kicad_config/%s" % f.name)
                count += 1
        if CONFIG_FILE.is_file():
            z.write(CONFIG_FILE, "kicad_tools/config.json")
            count += 1
    return zpath, count
