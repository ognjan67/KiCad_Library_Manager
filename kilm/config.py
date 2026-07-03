"""Configuration: paths, KiCad environment variables, Windows/WSL handling."""

import json
import os
import re
from pathlib import Path

IS_WINDOWS = os.name == "nt"
TOOL_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = TOOL_ROOT / "config.json"

_WIN_PATH_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_MNT_PATH_RE = re.compile(r"^/mnt/([a-z])/(.*)$")
_VAR_RE = re.compile(r"\$\{([^}]+)\}")


def to_local(path_str):
    """Convert a path to the current OS form (on WSL: G:\\x -> /mnt/g/x)."""
    s = str(path_str).strip()
    m = _WIN_PATH_RE.match(s)
    if m and not IS_WINDOWS:
        return Path("/mnt/" + m.group(1).lower()) / m.group(2).replace("\\", "/")
    return Path(s)


def to_windows(path_str):
    """Convert a path to Windows form (on WSL: /mnt/g/x -> G:/x)."""
    s = str(path_str).replace("\\", "/")
    m = _MNT_PATH_RE.match(s)
    if m:
        return "%s:/%s" % (m.group(1).upper(), m.group(2))
    return s


def safe_is_file(path):
    """is_file() resilient to WinError 50 (Python 3.13 + locked files).

    Store Python 3.13 on Windows 10 raises OSError from os.stat when the
    file is held open by another program (e.g. KiCad holds its library
    tables) - in that case fall back to opening the file for reading.
    """
    path = Path(path)
    try:
        return path.is_file()
    except OSError:
        try:
            with open(str(path), "rb"):
                return True
        except OSError:
            return False


def find_kicad_common():
    """Find kicad_common.json of the newest installed KiCad version."""
    candidates = []
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates = list(Path(appdata).glob("kicad/*/kicad_common.json"))
    else:
        users = Path("/mnt/c/Users")
        if users.is_dir():
            candidates = list(users.glob("*/AppData/Roaming/kicad/*/kicad_common.json"))
    if not candidates:
        return None

    def version_key(p):
        try:
            return tuple(int(x) for x in p.parent.name.split("."))
        except ValueError:
            return (0,)

    return max(candidates, key=version_key)


class Config:
    def __init__(self, data):
        self._data = data
        self.kicad_user = data["kicad_user"]
        self.kicad_common = data.get("kicad_common")
        self.model_var = data.get("model_var", "KICAD_USER_3DMODELS")
        self.var_aliases = data.get("var_aliases", {})
        self.extra_vars = data.get("extra_vars", {})
        self.search_dirs = data.get("search_dirs", [])
        self.sym_lib_table = data.get("sym_lib_table")
        self.fp_lib_table = data.get("fp_lib_table")
        self.kicad_cli = data.get("kicad_cli")
        dirs = data.get("projects_dirs")
        if dirs is None:
            old = data.get("projects_dir")
            dirs = [old] if old else []
        self.projects_dirs = dirs
        imp = data.get("import_target", {})
        self.import_symbol_lib = imp.get("symbol_lib", "user")
        self.import_symbol_file = imp.get(
            "symbol_file", str(to_local(self.kicad_user) / "symbols" / "user.kicad_sym"))
        self.import_footprint_lib = imp.get("footprint_lib", "user")
        self.import_footprint_dir = imp.get(
            "footprint_dir", str(to_local(self.kicad_user) / "footprints" / "user.pretty"))
        self.import_models_subdir = imp.get("models_subdir", "user")
        self.import_datasheets_dir = imp.get(
            "datasheets_dir", str(to_local(self.kicad_user) / "datasheets"))
        self._env = None

    @classmethod
    def load(cls):
        if CONFIG_FILE.is_file():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        else:
            data = cls.default_data()
            CONFIG_FILE.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8")
            print("Created config.json with default settings: %s" % CONFIG_FILE)
        return cls(data)

    def save(self, updates=None):
        """Write (optionally updated) settings back to config.json."""
        if updates:
            self._data.update(updates)
        CONFIG_FILE.write_text(
            json.dumps(self._data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")

    def var_ref_for(self, path_str, fallback_windows=True):
        """Express a path via the longest KiCad variable: G:/x/y -> ${VAR}/y."""
        target = to_windows(path_str).replace("\\", "/")
        best = None
        for name, val in self.env().items():
            prefix = to_windows(val).replace("\\", "/").rstrip("/")
            if target.lower().startswith(prefix.lower() + "/"):
                if best is None or len(prefix) > best[1]:
                    best = (name, len(prefix))
        if best:
            return "${%s}%s" % (best[0], target[best[1]:])
        return target if fallback_windows else None

    @staticmethod
    def default_data():
        common = find_kicad_common()
        return {
            "kicad_user": to_windows(TOOL_ROOT.parent / "kicad_user"),
            "kicad_common": to_windows(common) if common else None,
            "sym_lib_table": (to_windows(common.parent / "sym-lib-table")
                              if common else None),
            "fp_lib_table": (to_windows(common.parent / "fp-lib-table")
                             if common else None),
            "projects_dirs": [],
            "kicad_cli": None,
            "model_var": "KICAD_USER_3DMODELS",
            "var_aliases": {},
            "extra_vars": {},
            "search_dirs": [],
            "import_target": {
                "symbol_lib": "user",
                "symbol_file": to_windows(
                    TOOL_ROOT.parent / "kicad_user" / "symbols" / "user.kicad_sym"),
                "footprint_lib": "user",
                "footprint_dir": to_windows(
                    TOOL_ROOT.parent / "kicad_user" / "footprints" / "user.pretty"),
                "models_subdir": "user",
                "datasheets_dir": to_windows(
                    TOOL_ROOT.parent / "kicad_user" / "datasheets"),
            },
        }

    def env(self):
        """KiCad variables: from kicad_common.json + extra_vars from config.json."""
        if self._env is None:
            e = {}
            if self.kicad_common:
                f = to_local(self.kicad_common)
                if safe_is_file(f):
                    data = json.loads(f.read_text(encoding="utf-8"))
                    e.update(data.get("environment", {}).get("vars", {}) or {})
            e.update(self.extra_vars)
            # KiCad 10 allows ${VAR} inside the values of other variables
            for _ in range(5):
                changed = False
                for k, v in e.items():
                    nv = _VAR_RE.sub(
                        lambda m: e.get(m.group(1), m.group(0)), v)
                    if nv != v:
                        e[k] = nv
                        changed = True
                if not changed:
                    break
            self._env = e
        return self._env

    def footprints_root(self):
        return to_local(self.kicad_user) / "footprints"

    def models_root(self):
        val = self.env().get(self.model_var)
        if val:
            return to_local(val)
        return to_local(self.kicad_user) / "3Dmodels"

    def backups_root(self):
        return TOOL_ROOT / "backups"
