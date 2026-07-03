# kilm — KiCad Library Manager

A tool for maintaining a personal KiCad library: collecting 3D models,
importing components from any library into your own, dependency inspection,
duplicate detection, project usage analysis, backups and more.

Works with KiCad 9/10 tables and environment variables (including KiCad 10
nested variables and nested "Table" entries), and understands both modern
and legacy file formats.

## Requirements & setup

- Python 3.8+ (no external dependencies for the CLI; the GUI needs
  `pip install PySide6`)
- KiCad installed (its `kicad_common.json` and library tables are read;
  `kicad-cli` is used for legacy library conversion)

```bat
git clone https://github.com/ognjan67/KiCad_Library_Manager.git
cd KiCad_Library_Manager
pip install PySide6
python -m kilm gui
```

On first run a `config.json` is created with auto-detected defaults.
Open **Settings** in the GUI (or edit `config.json`) and set:

- **User library folder** — the root of your personal library, expected
  layout: `symbols/`, `footprints/`, `3Dmodels/`, `datasheets/`...
- **Project folders** — one or more folders containing your KiCad projects
  (used by the Usage feature and the "Used in" column)
- **Import target** — the library that `import` writes into (nickname,
  symbol file, footprint folder, 3D subfolder, datasheets folder)

Paths can be written in Windows form (`G:/...`) — the tool converts them
automatically when running under WSL.

## Library Explorer GUI

```bat
pip install PySide6
python -m kilm gui
```

A Windows-Explorer-style window:

- **Left**: tree — Footprints (by library), Symbols, 3D Models,
  Design Blocks, Templates, Datasheets, Scripting
- **Right**: contents of the selected library
  - footprint library → Footprint | 3D model | Status (green = OK,
    yellow = bad reference / outside library, red = missing) |
    Used in | Modified
  - symbol library → Symbol | Footprint | Datasheet | Used in | Description
  - the "Used in" column counts projects from the configured project
    folders (e.g. `3: BoardA, BoardB, ...`); the scan is cached, the
    Refresh button re-runs it
- **Filter** box above the table — search by name
- **Right-click** — Show dependencies (symbols and footprints),
  Open location in Explorer, Copy path
- **Toolbar** — Refresh, Collect 3D Models (plan → Apply with backup),
  Missing, Import to User, Duplicates, Usage, Backup, Settings

## CLI commands

| Command | What it does |
|---|---|
| `python -m kilm scan` | Overview: footprint count, 3D reference status (OK / to fix / to copy / missing) |
| `python -m kilm vars` | Show KiCad variables (from `kicad_common.json`) and aliases |
| `python -m kilm missing` | List references whose 3D model was not found, grouped by library |
| `python -m kilm collect` | Show the plan: what would be copied and which references fixed (dry run) |
| `python -m kilm collect --apply` | Execute: backup → copy models → edit footprints |
| `python -m kilm search MAX485` | Search symbols across all libraries in sym-lib-table |
| `python -m kilm import "Interface_UART:MAX485E"` | Show the import plan (dry run) |
| `python -m kilm import "Interface_UART:MAX485E" --apply` | Import symbol + footprint + 3D + datasheet into the user library |
| `python -m kilm deps "user:MAX485E"` | Symbol dependencies: footprint → 3D model → datasheet, with statuses |
| `python -m kilm deps "path/to/X.kicad_mod"` | Footprint dependencies: 3D models + which user symbols use it |
| `python -m kilm usage` | Component usage across projects + dead components |
| `python -m kilm usage "Lib:Name"` | Which projects use a component (as a symbol and/or footprint) |
| `python -m kilm dupes` | Find duplicate 3D models: identical content (hash) + similar names |
| `python -m kilm dupes --apply` | Merge exact duplicates: references → canonical file, extras → `attic/dupes/` |
| `python -m kilm backup` | Zip backup of the whole library into `backups/KiCadLib_<date>.zip` (includes the KiCad tables + config) |
| `python -m kilm convert SomeLegacyLib` | Convert a legacy `.lib` to `.kicad_sym` (via kicad-cli) |

## What `collect` does

For every `(model "...")` reference in `footprints/**/*.kicad_mod`:

1. **OK** — already points into the user 3D folder and the file exists → untouched.
2. **FIX** — the file is already in the user library but the reference uses a
   wrong/undefined variable → only the reference is rewritten.
3. **COPY** — the file exists elsewhere (system KiCad library, absolute
   path...) → it is copied into `3Dmodels/<LibraryName>/` and the reference
   rewritten to the configured variable. Sibling files with the same stem
   (`.wrl` next to `.step`) are copied automatically.
4. **MISSING** — the file was not found → shows up in the `missing` report.

Name collisions (same name, different content) get a `_2`, `_3`... suffix.

**Backup:** before any change, the affected footprints are zipped into
`backups/` (paths relative to `footprints/`, so restoring means unzipping
over the existing tree).

## Import to User

Imports a component from any library (system KiCad, downloaded vendor
libraries...) into your own, via the **Import to User** GUI button or the
`import` CLI command:

1. the symbol (and its `extends` parents) → your symbol library
2. the footprint → your `.pretty` folder; the symbol reference is rewritten
3. the footprint's 3D models → your 3D folder; references rewritten
4. datasheet: URLs are kept; local files are copied into `datasheets/`
5. your target libraries are registered in the KiCad sym/fp-lib-table
   automatically if missing

The source can also be a **schematic** (`.kicad_sch`) — the symbol is
extracted from its embedded `lib_symbols` section (rescue a symbol whose
original library no longer exists):
`python -m kilm import "path/to/project.kicad_sch:SymbolName" --apply`

Name collisions get a `_2` suffix; importing a symbol that already exists
in the target is refused. A backup is made before every change.
**Close KiCad before importing** (library tables get updated).

## Legacy libraries strategy

Vendor tools like SamacSys Library Loader write to legacy `.lib` files and
know nothing about `.kicad_sym`. Recommended workflow:

1. keep the vendor `.lib` as a read-only "inbox" (KiCad reads legacy
   libraries fine)
2. when you want a component permanently in your library:
   `python -m kilm convert VendorLib` → snapshot `.kicad_sym`, then
   `python -m kilm import "path/to/VendorLib.kicad_sym:Name" --apply`
3. `convert` never touches sym-lib-table — KiCad keeps using the old `.lib`

Legacy footprint `.mod` files can be registered in fp-lib-table with type
`Legacy` — KiCad reads them read-only, and `deps` can check them too.

## config.json

```jsonc
{
  "kicad_user": "G:/electro/KiCadLib/kicad_user",   // user library root
  "kicad_common": "C:/Users/you/AppData/Roaming/kicad/10.0/kicad_common.json",
  "sym_lib_table": "C:/Users/you/AppData/Roaming/kicad/10.0/sym-lib-table",
  "fp_lib_table": "C:/Users/you/AppData/Roaming/kicad/10.0/fp-lib-table",
  "projects_dirs": ["G:/Projects"],                  // scanned by usage
  "kicad_cli": "C:/Program Files/KiCad/10.0/bin/kicad-cli.exe",
  "model_var": "KICAD_USER_3DMODELS",                // variable used in new 3D references
  "var_aliases": {                                   // legacy/wrong variables -> real ones
    "KICAD9_USER_3DMODELS": "KICAD_USER_3DMODELS"
  },
  "extra_vars": {},                                  // extra variables, e.g. old KiCad install dirs
  "search_dirs": [],                                 // folders searched for missing models by file name
  "import_target": {
    "symbol_lib": "user",                            // nickname used in rewritten references
    "symbol_file": "G:/.../symbols/user.kicad_sym",
    "footprint_lib": "user",
    "footprint_dir": "G:/.../footprints/user.pretty",
    "models_subdir": "user",                         // under the 3D models root
    "datasheets_dir": "G:/.../datasheets"
  }
}
```

All of this is editable from the GUI **Settings** dialog.

## Code layout

```
kilm/
  config.py    configuration, KiCad variables, Windows/WSL paths
  sexpr.py     minimal S-expression parser (blocks, matching parens)
  scanner.py   (model "...") reference extraction from .kicad_mod
  symbols.py   reading .kicad_sym symbols
  libtables.py sym/fp-lib-table reading + add/remove entries
  collect.py   collect plan + apply (collect / fix / missing logic)
  importer.py  Import to User (symbols, footprints, 3D, datasheets, tables)
  deps.py      dependency trees (symbol/footprint)
  dupes.py     duplicate 3D model detection and merging
  usage.py     project usage scanning (modern + legacy formats)
  backup.py    zip backups (changed files + whole library)
  convert.py   legacy .lib -> .kicad_sym via kicad-cli
  cli.py       command line interface
  gui.py       Library Explorer GUI (PySide6)
```

Core logic is separate from the UI — every GUI feature is also available
from the CLI.

## Safety principles

- every command that modifies files is a **dry run by default**; changes
  require `--apply` (CLI) or an explicit confirmation (GUI)
- affected files are **backed up** into `backups/` before every change
- nothing is ever deleted — removed files are moved to the `attic/` folder

## License

MIT — see [LICENSE](LICENSE).

