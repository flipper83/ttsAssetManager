"""Table editor window — a 2D top-down view of the game's local TTS save.

Phase 1 is read-only: pan/zoom, real images, selection with a properties panel,
and a toggle for snap points and zones. All save parsing lives in ``table.py``;
this module only draws a ``TableLayout`` and fetches images through
``AssetManager.fetch_image`` on a thread pool.
"""

from PyQt6.QtCore import (
    QEvent,
    QFileSystemWatcher,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QDockWidget,
    QFormLayout,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QLabel,
    QMainWindow,
    QSizePolicy,
    QStatusBar,
    QToolBar,
    QWidget,
)

from ..manager import AssetManager
from ..table import ImageRef, ItemKind, SnapPoint, TableItem, TableLayout, apply_image_aspect

PX = 50.0  # scene pixels per TTS unit
PROPS_WIDTH = 300  # initial width of the properties panel (user-resizable)
PROPS_MIN_WIDTH = 200
MIN_ZOOM, MAX_ZOOM = 0.05, 20.0
_MIN_LABEL_PX = 60  # placeholders narrower than this (scene px) skip their text label
_MIN_BADGE_PX = 50

_KIND_COLOR = {
    ItemKind.CARD: "#45475a",
    ItemKind.DECK: "#45475a",
    ItemKind.TILE: "#313244",
    ItemKind.TOKEN: "#313244",
    ItemKind.FIGURINE: "#585b70",
    ItemKind.CONTAINER: "#6c4f3d",
    ItemKind.ZONE: "#89b4fa",
    ItemKind.OTHER: "#585b70",
}

_STYLESHEET = """
QMainWindow, QWidget { background: #1e1e2e; color: #cdd6f4; font-size: 13px; }
QToolBar { background: #181825; border-bottom: 1px solid #313244; spacing: 6px; padding: 4px; }
QToolButton { background: #313244; border: 1px solid #45475a; border-radius: 4px;
  padding: 4px 10px; }
QToolButton:hover { background: #45475a; }
QToolButton:checked { background: #1e66f5; border-color: #1e66f5; color: #ffffff; }
QDockWidget::title { background: #181825; padding: 6px; }
QLabel#prop_value { color: #bac2de; }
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
        self._signals.loaded.emit(self._url, str(path) if path else "")


# ----------------------------------------------------------------------
# Scene items
# ----------------------------------------------------------------------


def _cell_rect(pixmap: QPixmap, ref: ImageRef) -> QRectF:
    """Source rect of a sprite-sheet cell (or the whole image)."""
    cw = pixmap.width() / ref.cols
    ch = pixmap.height() / ref.rows
    col, row = ref.index % ref.cols, ref.index // ref.cols
    return QRectF(col * cw, row * ch, cw, ch)


class TableObjectItem(QGraphicsItem):
    def __init__(self, item: TableItem) -> None:
        super().__init__()
        self.item = item
        self._pixmap: QPixmap | None = None
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setPos(item.x * PX, item.y * PX)
        self.setRotation(item.rotation)
        is_zone = item.kind == ItemKind.ZONE
        self.setZValue(item.height - (10_000 if is_zone else 0))
        self.setToolTip(item.label)

    def set_pixmap(self, url: str, pixmap: QPixmap) -> None:
        """Receive a loaded image: the visible side is drawn, the front sets the shape."""
        if pixmap.isNull():
            return
        self.prepareGeometryChange()
        it = self.item
        if it.image and it.image.url == url:
            self._pixmap = pixmap
        shape = it.shape_image
        if shape and shape.url == url:
            cell = _cell_rect(pixmap, shape)
            if cell.height() > 0:
                apply_image_aspect(it, cell.width() / cell.height())
        self.update()

    def boundingRect(self) -> QRectF:
        w, d = self.item.width * PX, self.item.depth * PX
        pad = 3.0
        return QRectF(-w / 2 - pad, -d / 2 - pad, w + 2 * pad, d + 2 * pad)

    def _body(self) -> QRectF:
        w, d = self.item.width * PX, self.item.depth * PX
        return QRectF(-w / 2, -d / 2, w, d)

    def paint(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        body = self._body()
        it = self.item
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if it.kind == ItemKind.ZONE:
            color = QColor(_KIND_COLOR[ItemKind.ZONE])
            color.setAlpha(35)
            painter.setBrush(QBrush(color))
            painter.setPen(QPen(QColor("#89b4fa"), 1.5, Qt.PenStyle.DashLine))
            painter.drawRect(body)
            self._draw_label(painter, body, it.label, it.rotation)
        elif self._pixmap and not self._pixmap.isNull() and it.image:
            if it.kind == ItemKind.DECK and it.count > 1:
                # A couple of offset outlines hint at a stack.
                painter.setPen(QPen(QColor("#11111b"), 1))
                painter.setBrush(QBrush(QColor("#313244")))
                painter.drawRoundedRect(body.translated(4, 4), 6, 6)
                painter.drawRoundedRect(body.translated(2, 2), 6, 6)
            painter.save()
            if it.round_shape:
                clip = QPainterPath()
                clip.addEllipse(body)
                painter.setClipPath(clip)
            painter.drawPixmap(body, self._pixmap, _cell_rect(self._pixmap, it.image))
            painter.restore()
        else:
            fill = QColor(_KIND_COLOR[it.kind])
            if it.color:
                fill = QColor.fromRgbF(*(min(max(c, 0.0), 1.0) for c in it.color))
            painter.setBrush(QBrush(fill))
            painter.setPen(QPen(QColor("#11111b" if it.color else "#7f849c"), 1))
            if it.round_shape:
                painter.drawEllipse(body)
            else:
                painter.drawRoundedRect(body, 6, 6)
            text = it.label
            if it.face_down and it.kind in (ItemKind.CARD, ItemKind.DECK):
                text += "\n(face down)"
            if body.width() >= _MIN_LABEL_PX:
                self._draw_label(painter, body, text, it.rotation)

        small = body.width() < _MIN_BADGE_PX
        if it.kind in (ItemKind.DECK, ItemKind.CONTAINER) and it.count and not small:
            self._draw_badge(painter, body, str(it.count))
        if it.locked and not small:
            self._draw_badge(painter, body, "🔒", left=True)

        if self.isSelected():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#f9e2af"), 3))
            painter.drawRect(body.adjusted(-1.5, -1.5, 1.5, 1.5))

    @staticmethod
    def _draw_label(painter: QPainter, body: QRectF, text: str, rotation: float) -> None:
        painter.save()
        if 90 < rotation % 360 < 270:
            painter.rotate(180)  # keep text readable on objects facing away
        painter.setPen(QColor("#cdd6f4"))
        font = QFont()
        font.setPixelSize(max(9, min(14, int(body.height() / 6))))
        painter.setFont(font)
        painter.drawText(
            body.adjusted(4, 4, -4, -4),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            text,
        )
        painter.restore()

    @staticmethod
    def _draw_badge(painter: QPainter, body: QRectF, text: str, left: bool = False) -> None:
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        w = 10 + 8 * len(text)
        x = body.left() + 4 if left else body.right() - w - 4
        rect = QRectF(x, body.top() + 4, w, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(17, 17, 27, 210)))
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(QColor("#f9e2af"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class SnapPointItem(QGraphicsItem):
    RADIUS = 6.0

    def __init__(self, snap: SnapPoint) -> None:
        super().__init__()
        self.setPos(snap.x * PX, snap.y * PX)
        self.setRotation(snap.rotation)
        self.setZValue(9_000)

    def boundingRect(self) -> QRectF:
        r = self.RADIUS + 2
        return QRectF(-r, -r * 2.5, 2 * r, r * 3.5)

    def paint(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#94e2d5"), 2))
        painter.setBrush(QBrush(QColor(148, 226, 213, 60)))
        painter.drawEllipse(QPointF(0, 0), self.RADIUS, self.RADIUS)
        painter.drawLine(QPointF(0, -self.RADIUS), QPointF(0, -self.RADIUS * 2.2))


# ----------------------------------------------------------------------
# View: grid background, wheel zoom, drag-to-pan
# ----------------------------------------------------------------------


class TableView(QGraphicsView):
    cursor_moved = pyqtSignal(float, float)  # TTS posX, posZ under the cursor

    def __init__(self, scene: QGraphicsScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setMouseTracking(True)
        self._pan_from: QPointF | None = None

    def _zoom_by(self, factor: float) -> None:
        current = self.transform().m11()
        if MIN_ZOOM < current * factor < MAX_ZOOM:
            self.scale(factor, factor)

    def wheelEvent(self, event) -> None:  # noqa: ANN001
        # Trackpads send pixel deltas: two-finger scroll pans, Ctrl/Cmd + scroll zooms.
        # A mouse wheel only sends angle deltas and always zooms.
        is_trackpad = not event.pixelDelta().isNull()
        zoom_modifier = event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier
        )
        if is_trackpad and not zoom_modifier:
            delta = event.pixelDelta()
            h, v = self.horizontalScrollBar(), self.verticalScrollBar()
            h.setValue(h.value() - delta.x())
            v.setValue(v.value() - delta.y())
            return
        dy = event.angleDelta().y()
        if dy:
            self._zoom_by(1.15 if dy > 0 else 1 / 1.15)

    def viewportEvent(self, event) -> bool:  # noqa: ANN001
        # Trackpad pinch (macOS native gesture): value() is the relative scale change.
        if (
            event.type() == QEvent.Type.NativeGesture
            and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture
        ):
            self._zoom_by(1.0 + event.value())
            return True
        return super().viewportEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        on_background = self.itemAt(event.position().toPoint()) is None
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and on_background
        ):
            self._pan_from = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            if on_background:
                self.scene().clearSelection()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001
        scene_pos = self.mapToScene(event.position().toPoint())
        self.cursor_moved.emit(scene_pos.x() / PX, -scene_pos.y() / PX)
        if self._pan_from is not None:
            delta = event.position() - self._pan_from
            self._pan_from = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001
        if self._pan_from is not None:
            self._pan_from = None
            self.unsetCursor()
            return
        super().mouseReleaseEvent(event)

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, QColor("#11111b"))
        minor = PX
        left = int(rect.left() // minor) * minor
        top = int(rect.top() // minor) * minor
        minor_pen = QPen(QColor("#1e1e2e"), 0)
        major_pen = QPen(QColor("#313244"), 0)
        x = left
        while x < rect.right():
            painter.setPen(major_pen if round(x / PX) % 5 == 0 else minor_pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += minor
        y = top
        while y < rect.bottom():
            painter.setPen(major_pen if round(y / PX) % 5 == 0 else minor_pen)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += minor
        painter.setPen(QPen(QColor("#585b70"), 0))
        painter.drawLine(QPointF(rect.left(), 0), QPointF(rect.right(), 0))
        painter.drawLine(QPointF(0, rect.top()), QPointF(0, rect.bottom()))


# ----------------------------------------------------------------------
# Window
# ----------------------------------------------------------------------


class TableWindow(QMainWindow):
    def __init__(
        self, manager: AssetManager, game_name: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._layout: TableLayout | None = None
        self._pixmaps: dict[str, QPixmap] = {}
        self._pending: set[str] = set()
        self._items_by_url: dict[str, list[TableObjectItem]] = {}
        self._overlay_items: list[QGraphicsItem] = []
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._signals = _ImageSignals()
        self._signals.loaded.connect(self._on_image_loaded)

        self.setWindowTitle(f"Table — {game_name}")
        self.resize(1200, 800)
        self.setStyleSheet(_STYLESHEET)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._scene = QGraphicsScene(self)
        self._scene.selectionChanged.connect(self._on_selection_changed)
        self._view = TableView(self._scene)
        self._view.cursor_moved.connect(self._on_cursor_moved)
        self.setCentralWidget(self._view)

        self._build_toolbar()
        self._build_properties_dock()
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        self._cursor_label = QLabel()
        self._status.addPermanentWidget(self._cursor_label)

        # Reload when TTS (or an upload) rewrites the save; debounced (writers touch it often).
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(lambda _p: self._reload_timer.start())
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(500)
        self._reload_timer.timeout.connect(self.reload)

        self.reload()
        QTimer.singleShot(0, self.fit_all)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_toolbar(self) -> None:
        tb = QToolBar("Table")
        tb.setMovable(False)
        self.addToolBar(tb)

        reload_action = QAction("↺ Reload", self)
        reload_action.setShortcut(QKeySequence("Ctrl+R"))
        reload_action.triggered.connect(self.reload)
        tb.addAction(reload_action)

        fit_action = QAction("⤢ Fit", self)
        fit_action.setShortcut(QKeySequence("F"))
        fit_action.triggered.connect(self.fit_all)
        tb.addAction(fit_action)

        tb.addSeparator()
        self._overlay_action = QAction("Snap points && zones", self)
        self._overlay_action.setCheckable(True)
        self._overlay_action.setChecked(False)
        self._overlay_action.setShortcut(QKeySequence("Z"))
        self._overlay_action.toggled.connect(self._set_overlay_visible)
        tb.addAction(self._overlay_action)

    def _build_properties_dock(self) -> None:
        dock = QDockWidget("Properties", self)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        panel = QWidget()
        form = QFormLayout(panel)
        # Explicit so macOS defaults (centred form, fields kept at size hint) don't apply.
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._props: dict[str, QLabel] = {}
        for key in (
            "Name",
            "Type",
            "GUID",
            "Position",
            "Rotation",
            "Scale",
            "Face",
            "Locked",
            "Count",
            "Image",
        ):
            value = QLabel("—")
            value.setObjectName("prop_value")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            # Ignore the text's preferred width so selecting an object never widens the dock;
            # long values wrap instead. The dock can still be resized by hand.
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            form.addRow(f"{key}:", value)
            self._props[key] = value
        panel.setMinimumWidth(PROPS_MIN_WIDTH)
        dock.setWidget(panel)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self.resizeDocks([dock], [PROPS_WIDTH], Qt.Orientation.Horizontal)
        self._props_dock = dock

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def reload(self) -> None:
        try:
            layout = self._manager.load_table()
        except Exception as exc:  # noqa: BLE001
            self._status.showMessage(f"  ✗  {exc}")
            return
        self._layout = layout
        self._populate_scene(layout)

        path = self._manager.table_save_path()
        if path and str(path) not in self._watcher.files():
            self._watcher.addPath(str(path))

        zones = sum(1 for i in layout.items if i.kind == ItemKind.ZONE)
        self._status.showMessage(
            f"  ●  {len(layout.items) - zones} objects · {zones} zones · "
            f"{len(layout.snap_points)} snap points"
            + (f" · table: {layout.table_name}" if layout.table_name else "")
        )

    def _populate_scene(self, layout: TableLayout) -> None:
        selected_guids = {
            i.item.guid for i in self._scene.selectedItems() if isinstance(i, TableObjectItem)
        }
        self._scene.clear()
        self._items_by_url.clear()
        self._overlay_items.clear()

        show_overlay = self._overlay_action.isChecked()
        for table_item in layout.items:
            gi = TableObjectItem(table_item)
            self._scene.addItem(gi)
            if table_item.kind == ItemKind.ZONE:
                self._overlay_items.append(gi)
                gi.setVisible(show_overlay)
            if table_item.guid in selected_guids:
                gi.setSelected(True)
            for url in table_item.image_urls_needed():
                self._request_image(url, gi)

        for snap in layout.snap_points:
            si = SnapPointItem(snap)
            si.setVisible(show_overlay)
            self._scene.addItem(si)
            self._overlay_items.append(si)

        # Generous scene rect so panning isn't clamped to the objects' bounds.
        bounds = self._scene.itemsBoundingRect()
        margin = 40 * PX
        self._scene.setSceneRect(bounds.adjusted(-margin, -margin, margin, margin))

    def _request_image(self, url: str, gi: TableObjectItem) -> None:
        if url in self._pixmaps:
            gi.set_pixmap(url, self._pixmaps[url])
            return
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
        self._on_selection_changed()

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------

    def fit_all(self) -> None:
        visible = [i for i in self._scene.items() if i.isVisible()]
        if not visible:
            return
        rect = QRectF()
        for i in visible:
            rect = rect.united(i.sceneBoundingRect())
        self._view.fitInView(rect.adjusted(-PX, -PX, PX, PX), Qt.AspectRatioMode.KeepAspectRatio)

    def _set_overlay_visible(self, visible: bool) -> None:
        for item in self._overlay_items:
            item.setVisible(visible)

    def _on_cursor_moved(self, x: float, z: float) -> None:
        self._cursor_label.setText(f"X {x:6.2f}   Z {z:6.2f}  ")

    def _on_selection_changed(self) -> None:
        selected = [i for i in self._scene.selectedItems() if isinstance(i, TableObjectItem)]
        if len(selected) != 1:
            for label in self._props.values():
                label.setText("—" if not selected else f"{len(selected)} selected")
            return
        it = selected[0].item
        sx, sy, sz = it.scale
        # Zero-width spaces after separators let long URLs wrap inside the fixed-width panel.
        image = it.image.url.replace("/", "/\u200b") if it.image else "—"
        if it.image and it.image.is_sheet:
            image += f"\n(cell {it.image.index} of {it.image.cols}×{it.image.rows})"
        values = {
            "Name": it.nickname or "—",
            "Type": it.name,
            "GUID": it.guid or "—",
            "Position": f"x {it.x:.2f}  y {it.height:.2f}  z {-it.y:.2f}",
            "Rotation": f"{(it.rotation + 180) % 360:.0f}°",
            "Scale": f"{sx:.2f} × {sy:.2f} × {sz:.2f}",
            "Face": "down" if it.face_down else "up",
            "Locked": "yes" if it.locked else "no",
            "Count": str(it.count) if it.kind in (ItemKind.DECK, ItemKind.CONTAINER) else "—",
            "Image": image,
        }
        for key, value in values.items():
            self._props[key].setText(value)

    def closeEvent(self, event) -> None:  # noqa: ANN001
        self._pool.clear()
        super().closeEvent(event)


def open_table_window(
    manager: AssetManager, game_name: str, parent: QWidget | None = None
) -> TableWindow:
    window = TableWindow(manager, game_name, parent)
    window.setWindowFlag(Qt.WindowType.Window)
    window.show()
    return window
