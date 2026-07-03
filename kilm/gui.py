"""Library Explorer GUI (PySide6). Run with: python -m kilm gui"""

import datetime
import os
import subprocess
import sys
import threading
import traceback

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QToolBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
    QWidget,
)

from . import __version__
from .collect import apply, plan, plan_refs
from .config import safe_is_file, to_windows, to_local
from .scanner import scan_footprints
from .symbols import read_symbols

SEVERITY = {"missing": 3, "copy": 2, "fix": 1, "ok": 0}
STATUS_TEXT = {
    "ok": "OK",
    "fix": "bad reference",
    "copy": "outside library",
    "missing": "missing",
    "": "",
}
STATUS_COLOR = {
    "ok": QColor("#d9f2d9"),
    "fix": QColor("#fff3cd"),
    "copy": QColor("#fff3cd"),
    "missing": QColor("#f8d0d0"),
}


def _fmt_mtime(path):
    try:
        t = datetime.datetime.fromtimestamp(path.stat().st_mtime)
        return t.strftime("%Y-%m-%d %H:%M")
    except OSError:
        return ""


def _fmt_size(nbytes):
    for unit in ("B", "KB", "MB", "GB"):
        if nbytes < 1024 or unit == "GB":
            return "%.0f %s" % (nbytes, unit) if unit == "B" else "%.1f %s" % (nbytes, unit)
        nbytes /= 1024.0


def open_in_explorer(path):
    """Open a folder in Windows Explorer / the system file manager."""
    p = str(path)
    if os.name == "nt":
        os.startfile(p)  # noqa: attribute exists on Windows only
        return
    for cmd in (["explorer.exe", to_windows(p).replace("/", "\\")],
                ["xdg-open", p]):
        try:
            subprocess.Popen(cmd)
            return
        except OSError:
            continue


class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn())
        except Exception:
            self.failed.emit(traceback.format_exc())


class ReportDialog(QDialog):
    """Dialog for Collect 3D Models (with Apply) and the Missing report."""

    def __init__(self, parent, cfg, mode):
        super().__init__(parent)
        self.cfg = cfg
        self.mode = mode  # "collect" or "missing"
        self.actions = None
        self.worker = None
        self.setWindowTitle("Collect 3D Models" if mode == "collect"
                            else "Missing 3D models")
        self.resize(900, 550)

        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setPlainText("Scanning library...")
        layout.addWidget(self.text)

        row = QHBoxLayout()
        row.addStretch()
        if mode == "collect":
            self.apply_btn = QPushButton("Apply (with backup)")
            self.apply_btn.setEnabled(False)
            self.apply_btn.clicked.connect(self._on_apply)
            row.addWidget(self.apply_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

        self._start(lambda: plan(self.cfg), self._on_plan_done)

    def _start(self, fn, on_done):
        self.worker = Worker(fn, self)
        self.worker.done.connect(on_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_failed(self, tb):
        self.text.setPlainText("ERROR:\n" + tb)

    def _on_plan_done(self, result):
        fp_count, actions = result
        self.actions = actions
        counts = {}
        for a in actions:
            counts[a.status] = counts.get(a.status, 0) + 1
        lines = ["Footprints: %d   References: %d" % (fp_count, len(actions)),
                 "OK: %d   To fix: %d   To copy: %d   Missing: %d"
                 % (counts.get("ok", 0), counts.get("fix", 0),
                    counts.get("copy", 0), counts.get("missing", 0)), ""]
        if self.mode == "collect":
            todo = [a for a in actions if a.status in ("fix", "copy")]
            for a in todo:
                lines.append("[%s] %s / %s:\n    %s -> %s"
                             % (a.status.upper(), a.ref.lib, a.ref.fp_name,
                                a.ref.raw, a.new_raw))
            if todo:
                lines.append("")
                lines.append("Click 'Apply' to back up, copy models and fix references.")
                self.apply_btn.setEnabled(True)
            else:
                lines.append("Nothing to do.")
        else:
            missing = [a for a in actions if a.status == "missing"]
            by_lib = {}
            for a in missing:
                by_lib.setdefault(a.ref.lib, []).append(a)
            for lib in sorted(by_lib):
                lines.append("[%s]  (%d)" % (lib, len(by_lib[lib])))
                for a in by_lib[lib]:
                    lines.append("  %-40s %s" % (a.ref.fp_name, a.ref.raw))
                lines.append("")
        self.text.setPlainText("\n".join(lines))

    def _on_apply(self):
        todo = [a for a in self.actions if a.status in ("fix", "copy")]
        ok = QMessageBox.question(
            self, "Confirm",
            "Apply %d actions?\nFootprints are backed up before changes." % len(todo))
        if ok != QMessageBox.StandardButton.Yes:
            return
        self.apply_btn.setEnabled(False)
        actions = self.actions
        self._start(lambda: apply(actions, self.cfg), self._on_apply_done)

    def _on_apply_done(self, result):
        lines = [self.text.toPlainText(), "", "=== DONE ===",
                 "Backup:            %s" % result["backup"],
                 "Files copied:      %d" % result["copied"],
                 "Edited .kicad_mod: %d (references: %d)"
                 % (result["edited_files"], result["replaced"])]
        lines += ["WARNING: %s" % w for w in result["warnings"]]
        self.text.setPlainText("\n".join(lines))
        self.text.verticalScrollBar().setValue(
            self.text.verticalScrollBar().maximum())


class DupesDialog(QDialog):
    """Duplicate 3D models: show groups + merge exact duplicates."""

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        self.exact = None
        self.worker = None
        self.setWindowTitle("Duplicate 3D models")
        self.resize(950, 550)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setPlainText("Looking for duplicates (hashing + reference scan)...")
        layout.addWidget(self.text)
        row = QHBoxLayout()
        row.addStretch()
        self.apply_btn = QPushButton("Merge exact duplicates (with backup)")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._on_apply)
        row.addWidget(self.apply_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

        from .dupes import plan_dupes
        cfg_ = cfg
        self._start(lambda: plan_dupes(cfg_), self._on_plan)

    def _start(self, fn, on_done):
        self.worker = Worker(fn, self)
        self.worker.done.connect(on_done)
        self.worker.failed.connect(
            lambda tb: self.text.setPlainText("ERROR:\n" + tb))
        self.worker.start()

    def _on_plan(self, result):
        exact, name_groups = result
        self.exact = exact
        lines = []
        if exact:
            lines.append("=== Exact duplicates (identical content) ===")
            for i, grp in enumerate(exact, 1):
                lines.append("[%d]  %.1f MB" % (i, grp.size / 1048576.0))
                for f in grp.files:
                    nref = len(grp.refs.get(
                        str(f).replace("\\", "/").lower(), []))
                    tag = "CANONICAL" if f == grp.canonical else "-> attic"
                    lines.append("   %-60s (%d ref)  %s" % (f, nref, tag))
            lines.append("")
        if name_groups:
            lines.append("=== Similar names, different content (review manually) ===")
            for grp in name_groups:
                lines.append("   " + "  |  ".join(f.name for f in grp.files))
            lines.append("")
        if not lines:
            lines = ["No duplicate 3D models found."]
        self.text.setPlainText("\n".join(lines))
        self.apply_btn.setEnabled(bool(exact))

    def _on_apply(self):
        n = sum(len(g.files) - 1 for g in self.exact)
        ok = QMessageBox.question(
            self, "Confirm",
            "Merge %d groups (move %d files to the attic\n"
            "and redirect references)?" % (len(self.exact), n))
        if ok != QMessageBox.StandardButton.Yes:
            return
        self.apply_btn.setEnabled(False)
        from .dupes import apply_dupes
        cfg, exact = self.cfg, self.exact
        self._start(lambda: apply_dupes(cfg, exact), self._on_applied)

    def _on_applied(self, result):
        lines = [self.text.toPlainText(), "", "=== DONE ===",
                 "Moved to attic: %d" % result["moved"],
                 "Edited footprints: %d (references: %d)"
                 % (result["edited_files"], result["replaced"])]
        if result["backup"]:
            lines.append("Backup: %s" % result["backup"])
        lines += ["WARNING: %s" % w for w in result["warnings"]]
        self.text.setPlainText("\n".join(lines))


class UsageDialog(QDialog):
    """Component usage across projects + dead components report."""

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        self.worker = None
        dirs = " + ".join(cfg.projects_dirs)
        self.setWindowTitle("Usage — %s" % dirs)
        self.resize(1000, 600)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setPlainText("Scanning projects in %s ..." % dirs)
        layout.addWidget(self.text)
        row = QHBoxLayout()
        row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

        from .usage import usage_report
        cfg_ = cfg
        self.worker = Worker(lambda: usage_report(cfg_), self)
        self.worker.done.connect(self._fill)
        self.worker.failed.connect(
            lambda tb: self.text.setPlainText("ERROR:\n" + tb))
        self.worker.start()

    def _fill(self, result):
        data, sections = result
        lines = ["Projects: %d   (%d .kicad_sch, %d legacy .sch, "
                 "%d .kicad_pcb, %d legacy .brd)"
                 % (len(data.projects), data.stats["kicad_sch"],
                    data.stats["sch"], data.stats["kicad_pcb"],
                    data.stats["brd"])]
        for title, rows in sections:
            lines.append("")
            lines.append("=== %s ===" % title)
            if rows:
                lines.extend("  " + r for r in rows)
            else:
                lines.append("  (none)")
        self.text.setPlainText("\n".join(lines))


DEP_COLOR = {"ok": QColor("#d9f2d9"), "missing": QColor("#f8d0d0")}


class DepsDialog(QDialog):
    """Dependency tree: Symbol -> Footprint -> 3D model / Datasheet."""

    def __init__(self, parent, cfg, mode, arg):
        super().__init__(parent)
        self.cfg = cfg
        self.worker = None
        self.setWindowTitle("Dependencies — %s" % arg)
        self.resize(950, 420)
        layout = QVBoxLayout(self)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Element", "Name / reference", "Status",
                                   "Path / note"])
        self.tree.setColumnWidth(0, 110)
        self.tree.setColumnWidth(1, 330)
        self.tree.setColumnWidth(2, 90)
        layout.addWidget(self.tree)
        row = QHBoxLayout()
        row.addStretch()
        open_btn = QPushButton("Open location")
        open_btn.clicked.connect(self._open_selected)
        row.addWidget(open_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

        from .deps import deps_for_footprint, deps_for_symbol
        fn = (lambda: deps_for_symbol(cfg, arg)) if mode == "symbol" \
            else (lambda: deps_for_footprint(cfg, arg))
        self.worker = Worker(fn, self)
        self.worker.done.connect(self._fill)
        self.worker.failed.connect(
            lambda tb: QMessageBox.critical(self, "Error", tb))
        self.worker.start()

    def _fill(self, root):
        from .deps import STATUS_TEXT

        def add(node, parent_item):
            extra = str(node.path) if node.path is not None else ""
            if node.note:
                extra = ("%s   (%s)" % (extra, node.note)).strip()
            it = QTreeWidgetItem([node.kind, node.name,
                                  STATUS_TEXT[node.status], extra])
            color = DEP_COLOR.get(node.status)
            if color is not None:
                for c in range(4):
                    it.setBackground(c, color)
            if node.path is not None:
                it.setData(0, Qt.ItemDataRole.UserRole, str(node.path))
            if parent_item is None:
                self.tree.addTopLevelItem(it)
            else:
                parent_item.addChild(it)
            for ch in node.children:
                add(ch, it)

        self.tree.clear()
        add(root, None)
        self.tree.expandAll()

    def _open_selected(self):
        it = self.tree.currentItem()
        if it is None:
            return
        path_s = it.data(0, Qt.ItemDataRole.UserRole)
        if path_s:
            p = to_local(path_s)
            open_in_explorer(p if p.is_dir() else p.parent)


class ImportDialog(QDialog):
    """Browse all KiCad libraries and import a component into the user library."""

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        self.workers = []
        self.symbols = []
        self.plan = None
        self.setWindowTitle("Import to User (%s)" % cfg.import_symbol_lib)
        self.resize(1000, 620)

        main = QHBoxLayout(self)

        left = QVBoxLayout()
        left.addWidget(QLabel("Library:"))
        self.combo = QComboBox()
        left.addWidget(self.combo)
        self.sym_filter = QLineEdit()
        self.sym_filter.setPlaceholderText("filter symbols...")
        self.sym_filter.textChanged.connect(self._filter_list)
        left.addWidget(self.sym_filter)
        self.listw = QListWidget()
        self.listw.currentTextChanged.connect(self._on_symbol_pick)
        left.addWidget(self.listw)
        main.addLayout(left, 1)

        right = QVBoxLayout()
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setPlainText(
            "Pick a library and a symbol, then click 'Import'.\n"
            "Import copies the symbol + footprint + 3D model + datasheet\n"
            "into %s and rewrites references. A backup is made first.\n"
            "IMPORTANT: close KiCad before importing." % cfg.import_symbol_lib)
        right.addWidget(self.log)
        brow = QHBoxLayout()
        brow.addStretch()
        self.import_btn = QPushButton("Import")
        self.import_btn.setEnabled(False)
        self.import_btn.clicked.connect(self._on_import)
        brow.addWidget(self.import_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        brow.addWidget(close_btn)
        right.addLayout(brow)
        main.addLayout(right, 2)

        self._load_libs()
        self.combo.currentIndexChanged.connect(self._load_symbols)

    def _run(self, fn, on_done):
        w = Worker(fn, self)
        self.workers.append(w)

        def done(result):
            self.workers.remove(w)
            on_done(result)

        def failed(tb):
            self.workers.remove(w)
            self.log.setPlainText("ERROR:\n" + tb)

        w.done.connect(done)
        w.failed.connect(failed)
        w.start()

    def _load_libs(self):
        from .config import to_local
        from .libtables import resolve_entries
        table = to_local(self.cfg.sym_lib_table)
        entries = [e for e in resolve_entries(
            table, self.cfg.env(), self.cfg.var_aliases) if e.type == "KiCad"]
        entries.sort(key=lambda e: (e.disabled, e.name.lower()))
        self.combo.clear()
        for e in entries:
            label = e.name + ("  [disabled]" if e.disabled else "")
            self.combo.addItem(label, e.name)
        if entries:
            self._load_symbols()

    def _load_symbols(self):
        lib = self.combo.currentData()
        if not lib:
            return
        cfg = self.cfg

        def job():
            from .importer import _find_sym_lib
            from .sexpr import find_blocks
            src, err = _find_sym_lib(cfg, lib)
            if err or not safe_is_file(src):
                return []
            text = src.read_text(encoding="utf-8", errors="replace")
            return sorted(n for n, _, _ in find_blocks(text, "symbol") if n)

        def done(names):
            self.symbols = names
            self._filter_list()

        self.listw.clear()
        self.listw.addItem("(loading...)")
        self._run(job, done)

    def _filter_list(self):
        text = self.sym_filter.text().lower()
        self.listw.clear()
        for n in self.symbols:
            if not text or text in n.lower():
                self.listw.addItem(n)

    def _on_symbol_pick(self, name):
        self.import_btn.setEnabled(bool(name) and name != "(loading...)")

    def _spec(self):
        return "%s:%s" % (self.combo.currentData(),
                          self.listw.currentItem().text())

    def _on_import(self):
        from .importer import plan_import
        spec = self._spec()
        self.import_btn.setEnabled(False)
        cfg = self.cfg
        self._run(lambda: plan_import(cfg, spec), self._on_plan)

    def _on_plan(self, plan):
        self.plan = plan
        lines = ["Plan for %s:" % plan.spec, ""]
        if plan.errors:
            lines += ["ERROR: %s" % e for e in plan.errors]
            self.log.setPlainText("\n".join(lines))
            self.import_btn.setEnabled(True)
            return
        lines.append("Symbols: %s" % ", ".join(plan.symbol_names))
        lines.append("  -> %s" % plan.target_sym_file)
        if plan.fp_final:
            lines.append("Footprint: %s" % plan.fp_final)
        for fc in plan.copies:
            lines.append("Copy (%s): %s" % (fc.note, fc.src))
        lines += ["WARNING: %s" % w for w in plan.warnings]
        self.log.setPlainText("\n".join(lines))
        ok = QMessageBox.question(
            self, "Confirm",
            "Import %s into library '%s'?\n(KiCad should be closed.)"
            % (plan.spec, self.cfg.import_symbol_lib))
        if ok != QMessageBox.StandardButton.Yes:
            self.import_btn.setEnabled(True)
            return
        from .importer import apply_import
        cfg = self.cfg
        self._run(lambda: apply_import(cfg, self.plan), self._on_applied)

    def _on_applied(self, result):
        lines = [self.log.toPlainText(), "", "=== IMPORTED ===",
                 "Symbols:  %s" % ", ".join(result["symbols"]),
                 "Copied:   %d files" % result["copied"]]
        if result["footprint"]:
            lines.insert(-1, "Footprint: %s" % result["footprint"])
        if result["backup"]:
            lines.append("Backup:   %s" % result["backup"])
        lines += ["Table:    %s" % m for m in result["table_changes"]]
        lines += ["WARNING: %s" % w for w in result["warnings"]]
        self.log.setPlainText("\n".join(lines))
        self.import_btn.setEnabled(True)


class SettingsDialog(QDialog):
    """Edit config.json: library, project and KiCad paths."""

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        self.ed = {}
        self.imp_ed = {}
        self.setWindowTitle("Settings — config.json")
        self.resize(780, 620)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        d = cfg._data

        form.addRow("User library folder:",
                    self._path_row("kicad_user", d.get("kicad_user"), True))
        form.addRow("kicad_common.json:",
                    self._path_row("kicad_common", d.get("kicad_common")))
        form.addRow("sym-lib-table:",
                    self._path_row("sym_lib_table", d.get("sym_lib_table")))
        form.addRow("fp-lib-table:",
                    self._path_row("fp_lib_table", d.get("fp_lib_table")))
        form.addRow("kicad-cli executable:",
                    self._path_row("kicad_cli", d.get("kicad_cli")))
        self.model_var_edit = QLineEdit(d.get("model_var", "KICAD_USER_3DMODELS"))
        form.addRow("3D models variable:", self.model_var_edit)

        self.projects_edit = QPlainTextEdit("\n".join(d.get("projects_dirs", [])))
        self.projects_edit.setMaximumHeight(70)
        form.addRow("Project folders\n(one per line):", self.projects_edit)
        self.search_edit = QPlainTextEdit("\n".join(d.get("search_dirs", [])))
        self.search_edit.setMaximumHeight(55)
        form.addRow("3D model search folders\n(one per line):", self.search_edit)

        imp = d.get("import_target", {})
        for key, label in [("symbol_lib", "Import target: symbol lib nickname"),
                           ("symbol_file", "Import target: symbol lib file"),
                           ("footprint_lib", "Import target: footprint nickname"),
                           ("footprint_dir", "Import target: footprint folder"),
                           ("models_subdir", "Import target: 3D subfolder"),
                           ("datasheets_dir", "Import target: datasheets folder")]:
            e = QLineEdit(str(imp.get(key, "")))
            self.imp_ed[key] = e
            form.addRow(label + ":", e)
        layout.addLayout(form)

        row = QHBoxLayout()
        detect_btn = QPushButton("Detect KiCad")
        detect_btn.clicked.connect(self._detect)
        row.addWidget(detect_btn)
        row.addStretch()
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self._on_save)
        row.addWidget(save_btn)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(cancel_btn)
        layout.addLayout(row)

    def _path_row(self, key, value, directory=False):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(str(value) if value else "")
        btn = QPushButton("...")
        btn.setMaximumWidth(32)

        def browse():
            if directory:
                p = QFileDialog.getExistingDirectory(self, key, edit.text())
            else:
                p, _ = QFileDialog.getOpenFileName(self, key, edit.text())
            if p:
                edit.setText(p)

        btn.clicked.connect(browse)
        h.addWidget(edit)
        h.addWidget(btn)
        self.ed[key] = edit
        return w

    def _detect(self):
        from .config import find_kicad_common, to_windows
        c = find_kicad_common()
        if c is None:
            QMessageBox.warning(self, "Detect KiCad",
                                "No KiCad configuration found.")
            return
        self.ed["kicad_common"].setText(to_windows(c))
        self.ed["sym_lib_table"].setText(to_windows(c.parent / "sym-lib-table"))
        self.ed["fp_lib_table"].setText(to_windows(c.parent / "fp-lib-table"))
        from .convert import find_kicad_cli
        cli = find_kicad_cli(self.cfg)
        if cli is not None:
            self.ed["kicad_cli"].setText(to_windows(cli))
        QMessageBox.information(
            self, "Detect KiCad",
            "Detected KiCad configuration:\n%s" % c.parent)

    @staticmethod
    def _lines(edit):
        return [ln.strip() for ln in edit.toPlainText().splitlines()
                if ln.strip()]

    def _on_save(self):
        if not self.ed["kicad_user"].text().strip():
            QMessageBox.warning(self, "Settings",
                                "The user library folder is required.")
            return
        updates = {k: (e.text().strip() or None) for k, e in self.ed.items()}
        updates["model_var"] = (self.model_var_edit.text().strip()
                                or "KICAD_USER_3DMODELS")
        updates["projects_dirs"] = self._lines(self.projects_edit)
        updates["search_dirs"] = self._lines(self.search_edit)
        imp = dict(self.cfg._data.get("import_target", {}))
        imp.update({k: e.text().strip() for k, e in self.imp_ed.items()})
        updates["import_target"] = imp
        self.cfg.save(updates)
        self.accept()


class MainWindow(QMainWindow):
    CATEGORIES = [
        ("Footprints", "footprints"),
        ("Symbols", "symbols"),
        ("3D Models", "3Dmodels"),
        ("Design Blocks", "blocks"),
        ("Templates", "template"),
        ("Datasheets", "datasheets"),
        ("Scripting", "scripting"),
    ]

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.user_root = to_local(cfg.kicad_user)
        self.workers = []
        self._usage = None
        self._usage_lock = threading.Lock()
        self.setWindowTitle("KiCad Library Manager %s — Library Explorer"
                            % __version__)
        self.resize(1250, 720)

        tb = QToolBar("Tools")
        tb.setMovable(False)
        self.addToolBar(tb)
        for label, slot in [("Refresh", self.reload_tree),
                            ("Collect 3D Models", self.show_collect),
                            ("Missing", self.show_missing),
                            ("Import to User", self.show_import),
                            ("Duplicates", self.show_dupes),
                            ("Usage", self.show_usage),
                            ("Backup", self.run_backup),
                            ("Settings", self.show_settings)]:
            act = QAction(label, self)
            act.triggered.connect(slot)
            tb.addAction(act)

        splitter = QSplitter(self)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self.on_tree_select)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)
        splitter.addWidget(self.tree)

        right = QWidget()
        rlayout = QVBoxLayout(right)
        rlayout.setContentsMargins(0, 0, 0, 0)
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Filter:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("part of a name...")
        self.filter_edit.textChanged.connect(self.apply_filter)
        frow.addWidget(self.filter_edit)
        rlayout.addLayout(frow)
        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.table_menu)
        rlayout.addWidget(self.table)
        splitter.addWidget(right)
        splitter.setSizes([320, 930])
        self.setCentralWidget(splitter)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # indeterminate busy indicator
        self.progress.setMaximumWidth(180)
        self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().showMessage("Ready")
        self.reload_tree()

    # ---------- left tree ----------

    def _find_dir(self, name):
        p = self.user_root / name
        if p.is_dir():
            return p
        try:
            for c in self.user_root.iterdir():
                if c.is_dir() and c.name.lower() == name.lower():
                    return c
        except OSError:
            pass
        return None

    def _get_usage(self):
        """Cached project usage scan (called from worker threads)."""
        with self._usage_lock:
            if self._usage is None:
                from .usage import scan_projects
                self._usage = scan_projects(self.cfg)
            return self._usage

    @staticmethod
    def _used_in(usage_map, nick, name):
        from .usage import _projects_for
        projs = _projects_for(usage_map, nick or "", name)
        if not projs:
            return ""
        return "%d: %s" % (len(projs), ", ".join(sorted(projs)))

    def reload_tree(self):
        self._usage = None
        self.tree.clear()
        for label, dirname in self.CATEGORIES:
            root_dir = self._find_dir(dirname)
            if root_dir is None:
                continue
            top = QTreeWidgetItem([label])
            top.setData(0, Qt.ItemDataRole.UserRole, ("dir", str(root_dir)))
            self.tree.addTopLevelItem(top)
            if dirname == "footprints":
                for d in sorted(root_dir.iterdir()):
                    if d.is_dir() and any(d.rglob("*.kicad_mod")):
                        name = d.name[:-7] if d.name.lower().endswith(".pretty") else d.name
                        it = QTreeWidgetItem([name])
                        it.setData(0, Qt.ItemDataRole.UserRole, ("fplib", str(d)))
                        top.addChild(it)
            elif dirname == "symbols":
                for f in sorted(root_dir.rglob("*.kicad_sym")):
                    rel = f.relative_to(root_dir)
                    it = QTreeWidgetItem([str(rel)[: -len(".kicad_sym")]])
                    it.setData(0, Qt.ItemDataRole.UserRole, ("symlib", str(f)))
                    top.addChild(it)
            else:
                for d in sorted(root_dir.iterdir()):
                    if d.is_dir():
                        it = QTreeWidgetItem([d.name])
                        it.setData(0, Qt.ItemDataRole.UserRole, ("dir", str(d)))
                        top.addChild(it)
            top.setExpanded(dirname in ("footprints", "symbols"))

    # ---------- right table ----------

    def _run(self, fn, on_done, msg="Loading..."):
        self.statusBar().showMessage(msg)
        self.progress.show()
        w = Worker(fn, self)
        self.workers.append(w)

        def _idle(status):
            if not self.workers:
                self.progress.hide()
            self.statusBar().showMessage(status)

        def done(result):
            self.workers.remove(w)
            _idle("Ready")
            on_done(result)

        def failed(tb):
            self.workers.remove(w)
            _idle("Error")
            QMessageBox.critical(self, "Error", tb)

        w.done.connect(done)
        w.failed.connect(failed)
        w.start()

    def _set_table(self, headers, rows):
        """rows: list of (cells, color or None, path for the context menu)."""
        self.table.setSortingEnabled(False)
        self.table.clear()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for r, (cells, color, path) in enumerate(rows):
            for c, val in enumerate(cells):
                item = QTableWidgetItem(str(val))
                if color is not None:
                    item.setBackground(color)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, path)
                self.table.setItem(r, c, item)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnsToContents()
        self.apply_filter()

    def on_tree_select(self, current, _previous=None):
        if current is None:
            return
        kind, path_s = current.data(0, Qt.ItemDataRole.UserRole)
        self.current_view = (kind, path_s)
        path = to_local(path_s)
        if kind == "fplib":
            self.load_fplib(path)
        elif kind == "symlib":
            self.load_symlib(path)
        else:
            self.load_dir(path)

    def load_fplib(self, path):
        cfg = self.cfg

        def job():
            from .deps import _nick_for_dir
            fps = sorted(path.rglob("*.kicad_mod"))
            _, refs = scan_footprints(path)
            actions = plan_refs(refs, cfg)
            usage = self._get_usage()
            nick = _nick_for_dir(cfg, path)
            by_fp = {}
            for a in actions:
                by_fp.setdefault(a.ref.fp_file, []).append(a)
            rows = []
            for fp in fps:
                acts = by_fp.get(fp, [])
                if acts:
                    worst = max(acts, key=lambda a: SEVERITY[a.status]).status
                    models = "; ".join(a.ref.filename for a in acts)
                else:
                    worst, models = "", "-"
                used = self._used_in(usage.fps, nick, fp.stem)
                rows.append(((fp.stem, models, STATUS_TEXT[worst], used,
                              _fmt_mtime(fp)),
                             STATUS_COLOR.get(worst), str(fp)))
            return rows

        msg = ("Loading library + first project scan (may take a while)..."
               if self._usage is None else "Loading footprint library...")
        self._run(job, lambda rows: self._set_table(
            ["Footprint", "3D model", "Status", "Used in", "Modified"],
            rows), msg)

    def load_symlib(self, path):
        cfg = self.cfg

        def job():
            from .deps import nick_for_sym_file
            usage = self._get_usage()
            nick = nick_for_sym_file(cfg, path)
            rows = []
            for s in read_symbols(path):
                used = self._used_in(usage.syms, nick, s.name)
                rows.append(((s.name, s.footprint, s.datasheet, used,
                              s.description),
                             None, str(path)))
            return rows

        msg = ("Loading library + first project scan (may take a while)..."
               if self._usage is None else "Loading symbol library...")
        self._run(job, lambda rows: self._set_table(
            ["Symbol", "Footprint", "Datasheet", "Used in", "Description"],
            rows), msg)

    def load_dir(self, path):
        def job():
            rows = []
            try:
                entries = sorted(path.iterdir(),
                                 key=lambda p: (p.is_file(), p.name.lower()))
            except OSError:
                return rows
            for e in entries:
                if e.is_dir():
                    rows.append(((e.name, "<folder>", "", _fmt_mtime(e)),
                                 None, str(e)))
                else:
                    try:
                        size = _fmt_size(e.stat().st_size)
                    except OSError:
                        size = ""
                    rows.append(((e.name, e.suffix.lstrip(".").lower(), size,
                                  _fmt_mtime(e)), None, str(e)))
            return rows

        self._run(job, lambda rows: self._set_table(
            ["Name", "Type", "Size", "Modified"], rows),
            "Loading folder...")

    # ---------- filter and menus ----------

    def apply_filter(self):
        text = self.filter_edit.text().lower()
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            visible = not text or (item and text in item.text().lower())
            self.table.setRowHidden(r, not visible)

    def _menu_for_path(self, path_s, pos_widget, pos):
        path = to_local(path_s)
        menu = QMenu(self)
        act_open = menu.addAction("Open location in Explorer")
        act_copy = menu.addAction("Copy path (Windows form)")
        chosen = menu.exec(pos_widget.mapToGlobal(pos))
        if chosen == act_open:
            open_in_explorer(path if path.is_dir() else path.parent)
        elif chosen == act_copy:
            QApplication.clipboard().setText(
                to_windows(path_s).replace("/", "\\"))

    def tree_menu(self, pos):
        item = self.tree.itemAt(pos)
        if item is None:
            return
        _, path_s = item.data(0, Qt.ItemDataRole.UserRole)
        self._menu_for_path(path_s, self.tree.viewport(), pos)

    def table_menu(self, pos):
        item = self.table.itemAt(pos)
        if item is None:
            return
        first = self.table.item(item.row(), 0)
        path_s = first.data(Qt.ItemDataRole.UserRole) if first else None
        if not path_s:
            return
        kind = getattr(self, "current_view", ("", ""))[0]
        menu = QMenu(self)
        act_deps = None
        if kind in ("symlib", "fplib"):
            act_deps = menu.addAction("Show dependencies")
        act_open = menu.addAction("Open location in Explorer")
        act_copy = menu.addAction("Copy path (Windows form)")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_deps:
            if kind == "symlib":
                spec = "%s:%s" % (self.current_view[1], first.text())
                DepsDialog(self, self.cfg, "symbol", spec).exec()
            else:
                DepsDialog(self, self.cfg, "footprint", path_s).exec()
        elif chosen == act_open:
            p = to_local(path_s)
            open_in_explorer(p if p.is_dir() else p.parent)
        elif chosen == act_copy:
            QApplication.clipboard().setText(
                to_windows(path_s).replace("/", "\\"))

    # ---------- tools ----------

    def show_collect(self):
        ReportDialog(self, self.cfg, "collect").exec()

    def show_missing(self):
        ReportDialog(self, self.cfg, "missing").exec()

    def show_import(self):
        ImportDialog(self, self.cfg).exec()

    def show_dupes(self):
        DupesDialog(self, self.cfg).exec()

    def show_usage(self):
        UsageDialog(self, self.cfg).exec()

    def show_settings(self):
        dlg = SettingsDialog(self, self.cfg)
        if dlg.exec():
            from .config import Config
            self.cfg = Config.load()
            self.user_root = to_local(self.cfg.kicad_user)
            self.reload_tree()
            self.statusBar().showMessage("Settings saved")

    def run_backup(self):
        ok = QMessageBox.question(
            self, "Backup",
            "Create a zip backup of the whole library?\n"
            "(This may take several minutes.)")
        if ok != QMessageBox.StandardButton.Yes:
            return
        from .backup import backup_library
        cfg = self.cfg

        def job():
            return backup_library(cfg)

        def done(result):
            zpath, count = result
            size_mb = zpath.stat().st_size / (1024.0 * 1024.0)
            QMessageBox.information(
                self, "Backup finished",
                "%s\nFiles: %d, size: %.1f MB" % (zpath, count, size_mb))

        self._run(job, done,
                  "Backing up the whole library (may take a while)...")


def run_gui(cfg):
    app = QApplication(sys.argv)
    win = MainWindow(cfg)
    win.show()
    return app.exec()
