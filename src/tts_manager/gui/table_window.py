"""Table editor window — a 2D top-down view of the game's local TTS save.

Drawing lives in ``table_items`` / ``table_view``, the properties panel in ``table_props``,
and every rule about the save (geometry, rotation snapping, write-back) in ``table.py``.
This module wires them together: image loading on a thread pool, selection, editing
shortcuts, dirty tracking, saving through ``AssetManager.save_table`` and reacting to
the save changing on disk.
"""

import contextlib

from PyQt6.QtCore import (
    QFileSystemWatcher,
    QObject,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QAction, QKeySequence, QPixmap
from PyQt6.QtWidgets import (
    QDockWidget,
    QGraphicsItem,
    QGraphicsScene,
    QLabel,
    QMainWindow,
    QMessageBox,
    QStatusBar,
    QToolBar,
    QWidget,
)

from ..manager import AssetManager
from ..table import (
    SCALE_STEP,
    ItemKind,
    TableConflictError,
    TableLayout,
    flip,
    resting_height,
    rotate_step,
    scale_by,
    set_rotation,
    set_scale,
)
from .table_items import PX, SnapPointItem, TableObjectItem
from .table_props import PropertiesPanel
from .table_view import TableView

PROPS_WIDTH = 300  # initial width of the properties panel (user-resizable)
PROPS_MIN_WIDTH = 220

_TTS_WARNING = (
    "Saved to your local TTS save (a backup of the previous version was kept).\n\n"
    "Tabletop Simulator doesn't reload saves by itself: if this game is open there, "
    "load it again to see the changes. If TTS saves this game first, it will overwrite them.\n\n"
    "Use Update in the main window to share the new layout."
)

_STYLESHEET = """
QMainWindow, QWidget { background: #1e1e2e; color: #cdd6f4; font-size: 13px; }
QToolBar { background: #181825; border-bottom: 1px solid #313244; spacing: 6px; padding: 4px; }
QToolButton { background: #313244; border: 1px solid #45475a; border-radius: 4px;
  padding: 4px 10px; }
QToolButton:hover { background: #45475a; }
QToolButton:checked { background: #1e66f5; border-color: #1e66f5; color: #ffffff; }
QToolButton:disabled { color: #585b70; }
QDockWidget::title { background: #181825; padding: 6px; }
QLabel#prop_value { color: #bac2de; }
QDoubleSpinBox { background: #313244; border: 1px solid #45475a; border-radius: 4px;
  padding: 2px 4px; }
QDoubleSpinBox:disabled, QCheckBox:disabled { color: #585b70; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid #585b70; border-radius: 3px;
  background: #313244; }
QCheckBox::indicator:checked { background: #1e66f5; border-color: #1e66f5; }
QCheckBox::indicator:disabled { background: #1e1e2e; border-color: #313244; }
QStatusBar { background: #181825; border-top: 1px solid #313244; color: #888; }
"""


# ----------------------------------------------------------------------
# Image loading (off the UI thread)
# ----------------------------------------------------------------------


class _ImageSignals(QObject):
    loaded = pyqtSignal(str, str)  # (url, local path or "" on failure)


class _ImageTask(QRunnable):
    def __init__(self, manager: AssetManager, url: str, signals: _ImageSignals) -> None:
        super().__init__()
        self._manager = manager
        self._url = url
        self._signals = signals

    def run(self) -> None:
        try:
            path = self._manager.fetch_image(self._url)
        except Exception:  # noqa: BLE001 — a broken image must never kill the pool
            path = None
        with contextlib.suppress(RuntimeError):  # the window was closed while downloading
            self._signals.loaded.emit(self._url, str(path) if path else "")


# ----------------------------------------------------------------------
# Window
# ----------------------------------------------------------------------


class TableWindow(QMainWindow):
    def __init__(
        self, manager: AssetManager, game_name: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._game_name = game_name
        self._layout: TableLayout | None = None
        self._objects: list[TableObjectItem] = []
        self._dirty: set[int] = set()  # ObjectStates indices with unsaved edits
        self._changed_on_disk = False
        self._tts_warning_shown = False
        self._pixmaps: dict[str, QPixmap] = {}
        self._pending: set[str] = set()
        self._items_by_url: dict[str, list[TableObjectItem]] = {}
        self._overlay_items: list[QGraphicsItem] = []
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._signals = _ImageSignals()
        self._signals.loaded.connect(self._on_image_loaded)

        self.resize(1200, 800)
        self.setStyleSheet(_STYLESHEET)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._scene = QGraphicsScene(self)
        self._scene.selectionChanged.connect(self._refresh_panel)
        self._view = TableView(self._scene)
        self._view.cursor_moved.connect(self._on_cursor_moved)
        self._view.items_changed.connect(self._on_items_changed)
        self._view.edit_finished.connect(self._on_edit_finished)
        self._view.nudge.connect(self._nudge)
        self.setCentralWidget(self._view)

        self._build_toolbar()
        self._build_properties_dock()
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        self._cursor_label = QLabel()
        self._status.addPermanentWidget(self._cursor_label)

        # React when TTS (or an upload) rewrites the save; debounced (writers touch it often).
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _p: self._disk_timer.start())
        self._disk_timer = QTimer(self)
        self._disk_timer.setSingleShot(True)
        self._disk_timer.setInterval(500)
        self._disk_timer.timeout.connect(self._on_save_changed_on_disk)

        self._load()
        self._update_title()
        QTimer.singleShot(0, self.fit_all)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _action(self, text: str, shortcuts: list[str], slot, tip: str = "") -> QAction:  # noqa: ANN001
        action = QAction(text, self)
        action.setShortcuts([QKeySequence(s) for s in shortcuts])
        action.setToolTip(f"{tip or text} ({' / '.join(shortcuts)})" if shortcuts else tip)
        action.triggered.connect(slot)
        self.addAction(action)  # shortcuts work even when the action isn't in the toolbar
        return action

    def _build_toolbar(self) -> None:
        tb = QToolBar("Table")
        tb.setMovable(False)
        self.addToolBar(tb)

        self._save_action = self._action("💾 Save", ["Ctrl+S"], self.save, "Save to the local save")
        self._save_action.setEnabled(False)
        tb.addAction(self._save_action)
        tb.addAction(self._action("↺ Reload", ["Ctrl+R"], self.revert, "Reload from disk"))
        tb.addAction(self._action("⤢ Fit", ["Ctrl+0"], self.fit_all, "Fit everything"))
        tb.addSeparator()

        tb.addAction(self._action("↶ 15°", ["Q"], lambda: self._rotate(-1), "Rotate left 15°"))
        tb.addAction(self._action("↷ 15°", ["E"], lambda: self._rotate(1), "Rotate right 15°"))
        tb.addAction(self._action("⇅ Flip", ["F"], self._flip, "Flip"))
        tb.addAction(self._action("＋", ["+", "="], lambda: self._scale(SCALE_STEP), "Scale up"))
        tb.addAction(self._action("－", ["-"], lambda: self._scale(1 / SCALE_STEP), "Scale down"))
        tb.addAction(self._action("🔒 Lock", ["L"], self._toggle_lock, "Lock / unlock"))
        tb.addSeparator()

        self._guides_action = self._action(
            "📐 Guides",
            ["G"],
            lambda: None,
            "Snap to other objects and the grid (hold Cmd to ignore)",
        )
        self._guides_action.setCheckable(True)
        self._guides_action.setChecked(True)
        self._guides_action.toggled.connect(self._set_guides_enabled)
        tb.addAction(self._guides_action)

        self._overlay_action = self._action(
            "Snap points && zones", ["Z"], lambda: None, "Show snap points and zones"
        )
        self._overlay_action.setCheckable(True)
        self._overlay_action.toggled.connect(self._set_overlay_visible)
        tb.addAction(self._overlay_action)

    def _build_properties_dock(self) -> None:
        dock = QDockWidget("Properties", self)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self._panel = PropertiesPanel()
        self._panel.setMinimumWidth(PROPS_MIN_WIDTH)
        self._panel.edited.connect(self._on_panel_edited)
        dock.setWidget(self._panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self.resizeDocks([dock], [PROPS_WIDTH], Qt.Orientation.Horizontal)

    def _update_title(self) -> None:
        mark = "● " if self._dirty else ""
        self.setWindowTitle(f"{mark}Table — {self._game_name}")
        self._save_action.setEnabled(bool(self._dirty))

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def _load(self) -> None:
        try:
            layout = self._manager.load_table()
        except Exception as exc:  # noqa: BLE001
            self._status.showMessage(f"  ✗  {exc}")
            return
        self._layout = layout
        self._dirty.clear()
        self._changed_on_disk = False
        self._populate_scene(layout)
        self._watch_save()
        self._update_title()

        zones = sum(1 for i in layout.items if i.kind == ItemKind.ZONE)
        self._status.showMessage(
            f"  ●  {len(layout.items) - zones} objects · {zones} zones · "
            f"{len(layout.snap_points)} snap points"
            + (f" · table: {layout.table_name}" if layout.table_name else "")
        )

    def _watch_save(self) -> None:
        # Writers replace the file atomically, which drops it from the watcher: re-add.
        path = self._manager.table_save_path()
        if path and path.exists() and str(path) not in self._watcher.files():
            self._watcher.addPath(str(path))

    def _populate_scene(self, layout: TableLayout) -> None:
        selected_guids = {i.item.guid for i in self._selected()}
        self._scene.clear()
        self._objects.clear()
        self._items_by_url.clear()
        self._overlay_items.clear()

        show_overlay = self._overlay_action.isChecked()
        for table_item in layout.items:
            gi = TableObjectItem(table_item)
            self._scene.addItem(gi)
            self._objects.append(gi)
            if table_item.kind == ItemKind.ZONE:
                self._overlay_items.append(gi)
                gi.setVisible(show_overlay)
            if table_item.guid in selected_guids:
                gi.setSelected(True)
            self._request_images(gi)

        for snap in layout.snap_points:
            si = SnapPointItem(snap)
            si.setVisible(show_overlay)
            self._scene.addItem(si)
            self._overlay_items.append(si)

        # Generous scene rect so panning isn't clamped to the objects' bounds.
        bounds = self._scene.itemsBoundingRect()
        margin = 40 * PX
        self._scene.setSceneRect(bounds.adjusted(-margin, -margin, margin, margin))

    def _request_images(self, gi: TableObjectItem) -> None:
        for url in gi.item.image_urls_needed():
            if gi.has_pixmap(url):
                continue
            if url in self._pixmaps:
                gi.set_pixmap(url, self._pixmaps[url])
                continue
            self._items_by_url.setdefault(url, []).append(gi)
            if url not in self._pending:
                self._pending.add(url)
                self._pool.start(_ImageTask(self._manager, url, self._signals))

    def _on_image_loaded(self, url: str, path: str) -> None:
        self._pending.discard(url)
        pixmap = QPixmap(path) if path else QPixmap()
        if pixmap.isNull():
            self._items_by_url.pop(url, None)
            return
        self._pixmaps[url] = pixmap
        for gi in self._items_by_url.pop(url, []):
            gi.set_pixmap(url, pixmap)
        self._refresh_panel()

    # ------------------------------------------------------------------
    # Editing
    # ------------------------------------------------------------------

    def _selected(self) -> list[TableObjectItem]:
        return [i for i in self._scene.selectedItems() if isinstance(i, TableObjectItem)]

    def _editable_selection(self) -> list[TableObjectItem]:
        selected = self._selected()
        if selected and not any(gi.item.editable for gi in selected):
            self._status.showMessage("  🔒  Locked — unlock it first (L)", 3000)
        return [gi for gi in selected if gi.item.editable]

    def _mark_dirty(self, gi: TableObjectItem) -> None:
        self._dirty.add(gi.item.index)
        self._update_title()

    def _commit(self, gis: list[TableObjectItem]) -> None:
        """Push model changes to the scene and record them as unsaved."""
        for gi in gis:
            gi.sync_from_model()
            self._request_images(gi)
            self._mark_dirty(gi)
        self._refresh_panel()

    def _rotate(self, direction: int) -> None:
        gis = self._editable_selection()
        for gi in gis:
            rotate_step(gi.item, direction)
        self._commit(gis)

    def _flip(self) -> None:
        gis = self._editable_selection()
        for gi in gis:
            flip(gi.item)
        self._commit(gis)

    def _scale(self, factor: float) -> None:
        gis = self._editable_selection()
        for gi in gis:
            scale_by(gi.item, factor)
        self._commit(gis)

    def _toggle_lock(self) -> None:
        gis = [gi for gi in self._selected() if gi.item.kind != ItemKind.ZONE]
        if not gis:
            return
        lock = not all(gi.item.locked for gi in gis)
        for gi in gis:
            gi.item.locked = lock
        self._commit(gis)

    def _on_items_changed(self, gis: list[TableObjectItem]) -> None:
        """Live feedback while dragging: mark unsaved and keep the panel in step."""
        for gi in gis:
            self._mark_dirty(gi)
        self._refresh_panel()

    def _on_edit_finished(self, gis: list[TableObjectItem], moved: bool) -> None:
        if moved:
            self._settle(gis)
        self._commit(gis)

    def _settle(self, gis: list[TableObjectItem]) -> None:
        """Raise moved objects so they rest on top of whatever they were dropped onto."""
        if not self._layout:
            return
        moving = {id(gi.item) for gi in gis}
        others = [i for i in self._layout.items if id(i) not in moving]
        for gi in gis:
            gi.item.height = resting_height(gi.item, others)

    def _nudge(self, dx: float, dy: float) -> None:
        gis = self._editable_selection()
        for gi in gis:
            gi.item.x += dx
            gi.item.y += dy
        self._settle(gis)
        self._commit(gis)

    def _on_panel_edited(self, field: str, value: object) -> None:
        selected = self._selected()
        if len(selected) != 1:
            return
        gi = selected[0]
        it = gi.item
        if field == "locked":
            it.locked = bool(value)
        elif not it.editable:
            return
        elif field == "x":
            it.x = float(value)  # type: ignore[arg-type]
        elif field == "z":
            it.y = -float(value)  # type: ignore[arg-type]
        elif field == "rotation":
            set_rotation(it, float(value) - 180.0)  # type: ignore[arg-type]
        elif field == "scale":
            set_scale(it, float(value))  # type: ignore[arg-type]
        elif field == "face_down" and bool(value) != it.face_down:
            flip(it)
        if field in ("x", "z") and self._layout:
            it.height = resting_height(it, self._layout.items)
        self._commit([gi])

    def _refresh_panel(self) -> None:
        self._panel.show_items([gi.item for gi in self._selected()])

    # ------------------------------------------------------------------
    # Saving / reverting
    # ------------------------------------------------------------------

    def save(self) -> bool:
        if not self._dirty or not self._layout:
            return True
        items = [self._layout.items[i] for i in sorted(self._dirty)]
        expected = None if self._changed_on_disk else self._layout.source_hash
        if self._changed_on_disk and not self._confirm_overwrite():
            return False
        try:
            try:
                new_hash = self._manager.save_table(items, expected)
            except TableConflictError:
                if not self._confirm_overwrite():
                    return False
                new_hash = self._manager.save_table(items, None)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Save failed", str(exc))
            return False

        self._layout.source_hash = new_hash
        self._dirty.clear()
        self._changed_on_disk = False
        self._watch_save()
        self._update_title()
        self._status.showMessage(f"  ✓  Saved {len(items)} object(s)", 5000)
        if not self._tts_warning_shown:
            self._tts_warning_shown = True
            QMessageBox.information(self, "Saved", _TTS_WARNING)
        return True

    def _confirm_overwrite(self) -> bool:
        reply = QMessageBox.warning(
            self,
            "Save changed on disk",
            "The save was modified outside the editor (TTS saved it, or an Update/Pull ran) "
            "after you opened it.\n\nOverwrite it with your changes? Objects you didn't touch "
            "keep their state from the version on disk.",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return reply == QMessageBox.StandardButton.Save

    def revert(self) -> None:
        if self._dirty:
            reply = QMessageBox.question(
                self,
                "Reload",
                f"Discard unsaved changes to {len(self._dirty)} object(s) and reload from disk?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Discard:
                return
        self._load()

    def _on_save_changed_on_disk(self) -> None:
        self._watch_save()
        if not self._layout or self._manager.table_save_hash() == self._layout.source_hash:
            return  # our own write, or nothing really changed
        if self._dirty:
            self._changed_on_disk = True
            self._status.showMessage(
                "  ⚠  The save changed on disk. Saving will ask before overwriting; "
                "Reload (Ctrl+R) discards your edits."
            )
            return
        self._load()

    def closeEvent(self, event) -> None:  # noqa: ANN001
        if self._dirty:
            reply = QMessageBox.question(
                self,
                "Unsaved changes",
                f"Save changes to {len(self._dirty)} object(s) before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if reply == QMessageBox.StandardButton.Cancel or (
                reply == QMessageBox.StandardButton.Save and not self.save()
            ):
                event.ignore()
                return
        self._pool.clear()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # View
    # ------------------------------------------------------------------

    def fit_all(self) -> None:
        visible = [i for i in self._scene.items() if i.isVisible()]
        if not visible:
            return
        rect = QRectF()
        for i in visible:
            rect = rect.united(i.sceneBoundingRect())
        self._view.fitInView(rect.adjusted(-PX, -PX, PX, PX), Qt.AspectRatioMode.KeepAspectRatio)

    def _set_guides_enabled(self, enabled: bool) -> None:
        self._view.guides_enabled = enabled
        self._status.showMessage(f"  📐  Guides {'on' if enabled else 'off'}", 2000)

    def _set_overlay_visible(self, visible: bool) -> None:
        for item in self._overlay_items:
            item.setVisible(visible)

    def _on_cursor_moved(self, x: float, z: float) -> None:
        self._cursor_label.setText(f"X {x:6.2f}   Z {z:6.2f}  ")


def open_table_window(
    manager: AssetManager, game_name: str, parent: QWidget | None = None
) -> TableWindow:
    window = TableWindow(manager, game_name, parent)
    window.setWindowFlag(Qt.WindowType.Window)
    window.show()
    return window
