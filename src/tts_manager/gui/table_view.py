"""QGraphicsView for the table editor.

Navigation: wheel/pinch zoom, pan by dragging the background (or middle button,
or two-finger scroll). Editing, Keynote-style:

- drag objects to move them (the whole editable selection moves together), with
  smart guides against other objects, equal spacing and the grid; hold Cmd while
  dragging to ignore guides;
- a single selected object shows corner handles (uniform scale from the opposite
  corner, or from the centre with Alt) and a rotation handle above it (15° steps,
  free with Shift);
- arrow keys nudge by 0.1 units (1 unit with Shift).

The view mutates the TableItems through ``table.py`` helpers and reports changes
with signals; the window owns dirty tracking and saving.
"""

import math
from dataclasses import dataclass, field

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QGraphicsScene, QGraphicsView

from ..guides import Box, SnapResult, snap_box
from ..table import (
    TransformSnapshot,
    drag_rotate,
    drag_scale,
    footprint_bounds,
    pointer_angle,
    snapshot,
)
from .table_items import PX, TableObjectItem

MIN_ZOOM, MAX_ZOOM = 0.05, 20.0
SNAP_PX = 6  # guide snapping distance, in screen pixels
FINE_GRID_MIN_PX = 12  # snap to every grid line only when a unit is at least this big on screen
HANDLE_PX = 9
HANDLE_HIT_PX = 10
ROTATE_HANDLE_OFFSET_PX = 28
NUDGE, NUDGE_BIG = 0.1, 1.0

_GUIDE_COLOR = QColor("#f5c2e7")
_HANDLE_COLOR = QColor("#f9e2af")


@dataclass
class _MoveOp:
    items: list[TableObjectItem]
    press: tuple[float, float]  # table units
    starts: dict[TableObjectItem, tuple[float, float]]
    start_box: Box
    others: list[Box]
    clicked: TableObjectItem
    moved: bool = False


@dataclass
class _HandleOp:
    kind: str  # "scale" | "rotate"
    item: TableObjectItem
    start: TransformSnapshot
    anchor: tuple[float, float] = (0.0, 0.0)  # scale: fixed point
    start_dist: float = 1.0
    start_angle: float = 0.0  # rotate
    changed: bool = False
    label: str = ""
    label_pos: QPointF = field(default_factory=QPointF)


def _box_of(gi: TableObjectItem) -> Box:
    return Box(*footprint_bounds(gi.item))


class TableView(QGraphicsView):
    cursor_moved = pyqtSignal(float, float)  # TTS posX, posZ under the cursor
    items_changed = pyqtSignal(list)  # live, while dragging: list[TableObjectItem]
    edit_finished = pyqtSignal(list, bool)  # (items, moved) when a drag/handle op ends
    nudge = pyqtSignal(float, float)  # arrow keys, table units (screen axes)

    def __init__(self, scene: QGraphicsScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.guides_enabled = True
        self._pan_from: QPointF | None = None
        self._move: _MoveOp | None = None
        self._handle: _HandleOp | None = None
        self._snap: SnapResult | None = None
        scene.selectionChanged.connect(self.viewport().update)

    # ------------------------------------------------------------------
    # Geometry helpers
    # ------------------------------------------------------------------

    @property
    def zoom(self) -> float:
        return self.transform().m11()

    def _units(self, view_pos: QPointF) -> tuple[float, float]:
        p = self.mapToScene(view_pos.toPoint())
        return p.x() / PX, p.y() / PX

    def _objects(self) -> list[TableObjectItem]:
        return [i for i in self.scene().items() if isinstance(i, TableObjectItem) and i.isVisible()]

    def _object_at(self, view_pos: QPointF) -> TableObjectItem | None:
        for item in self.items(view_pos.toPoint()):  # topmost first
            if isinstance(item, TableObjectItem) and item.isVisible():
                return item
        return None

    def _selected(self) -> list[TableObjectItem]:
        return [i for i in self.scene().selectedItems() if isinstance(i, TableObjectItem)]

    def _handle_target(self) -> TableObjectItem | None:
        selected = self._selected()
        if len(selected) == 1 and selected[0].item.editable and selected[0].isVisible():
            return selected[0]
        return None

    def _corners(self, gi: TableObjectItem) -> list[QPointF]:
        """Scene corners: top-left, top-right, bottom-right, bottom-left (item frame)."""
        body = gi.body_rect()
        return [
            gi.mapToScene(p)
            for p in (body.topLeft(), body.topRight(), body.bottomRight(), body.bottomLeft())
        ]

    def _rotate_knob(self, gi: TableObjectItem) -> tuple[QPointF, QPointF]:
        """Scene points of the rotation handle and of the top-edge midpoint it hangs from."""
        body = gi.body_rect()
        top_mid = gi.mapToScene(QPointF(0, body.top()))
        knob = gi.mapToScene(QPointF(0, body.top() - ROTATE_HANDLE_OFFSET_PX / self.zoom))
        return knob, top_mid

    def _hit_handle(self, view_pos: QPointF) -> tuple[str, int] | None:
        gi = self._handle_target()
        if gi is None:
            return None

        def near(scene_pt: QPointF) -> bool:
            d = QPointF(self.mapFromScene(scene_pt)) - view_pos
            return math.hypot(d.x(), d.y()) <= HANDLE_HIT_PX

        if near(self._rotate_knob(gi)[0]):
            return "rotate", -1
        for i, corner in enumerate(self._corners(gi)):
            if near(corner):
                return "scale", i
        return None

    # ------------------------------------------------------------------
    # Zoom / pan
    # ------------------------------------------------------------------

    def _zoom_by(self, factor: float) -> None:
        if MIN_ZOOM < self.zoom * factor < MAX_ZOOM:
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

    # ------------------------------------------------------------------
    # Mouse
    # ------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        pos = event.position()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._start_pan(pos)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        hit = self._hit_handle(pos)
        if hit is not None:
            self._start_handle(hit, pos, event.modifiers())
            return

        gi = self._object_at(pos)
        if gi is None:
            self.scene().clearSelection()
            self._start_pan(pos)
            return

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:  # Cmd-click on macOS
            gi.setSelected(not gi.isSelected())
            return
        if not gi.isSelected():
            self.scene().clearSelection()
            gi.setSelected(True)
        self._start_move(gi, pos)

    def _start_pan(self, pos: QPointF) -> None:
        self._pan_from = pos
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _start_move(self, clicked: TableObjectItem, pos: QPointF) -> None:
        items = [gi for gi in self._selected() if gi.item.editable]
        if not items:
            self._move = _MoveOp([], self._units(pos), {}, Box(0, 0, 0, 0), [], clicked)
            return
        start_box = _box_of(items[0])
        for gi in items[1:]:
            start_box = start_box.union(_box_of(gi))
        moving = set(items)
        self._move = _MoveOp(
            items=items,
            press=self._units(pos),
            starts={gi: (gi.item.x, gi.item.y) for gi in items},
            start_box=start_box,
            others=[_box_of(o) for o in self._objects() if o not in moving],
            clicked=clicked,
        )

    def _start_handle(self, hit: tuple[str, int], pos: QPointF, modifiers) -> None:  # noqa: ANN001
        gi = self._handle_target()
        assert gi is not None
        it = gi.item
        op = _HandleOp(kind=hit[0], item=gi, start=snapshot(it))
        mx, my = self._units(pos)
        if op.kind == "scale":
            corners = [(p.x() / PX, p.y() / PX) for p in self._corners(gi)]
            from_centre = bool(modifiers & Qt.KeyboardModifier.AltModifier)
            op.anchor = (it.x, it.y) if from_centre else corners[(hit[1] + 2) % 4]
            cx, cy = corners[hit[1]]
            op.start_dist = max(math.hypot(cx - op.anchor[0], cy - op.anchor[1]), 1e-6)
        else:
            op.start_angle = pointer_angle(it.x, it.y, mx, my)
        self._handle = op

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001
        pos = event.position()
        ux, uy = self._units(pos)
        self.cursor_moved.emit(ux, -uy)

        if self._pan_from is not None:
            delta = pos - self._pan_from
            self._pan_from = pos
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            return
        if self._handle is not None:
            self._drag_handle(ux, uy, pos, event.modifiers())
            return
        if self._move is not None:
            self._drag_move(ux, uy, event.modifiers())
            return
        self._update_hover_cursor(pos)

    def _drag_move(self, ux: float, uy: float, modifiers) -> None:  # noqa: ANN001
        op = self._move
        assert op is not None
        if not op.items:
            return
        dx, dy = ux - op.press[0], uy - op.press[1]
        self._snap = None
        if self.guides_enabled and not modifiers & Qt.KeyboardModifier.ControlModifier:
            unit_px = PX * self.zoom
            grid = 1.0 if unit_px >= FINE_GRID_MIN_PX else 5.0
            self._snap = snap_box(
                op.start_box.translated(dx, dy), op.others, SNAP_PX / unit_px, grid
            )
            dx += self._snap.dx
            dy += self._snap.dy
        for gi in op.items:
            sx, sy = op.starts[gi]
            gi.item.x, gi.item.y = sx + dx, sy + dy
            gi.sync_from_model()
        op.moved = op.moved or abs(dx) > 1e-9 or abs(dy) > 1e-9
        self.items_changed.emit(op.items)
        self.viewport().update()

    def _drag_handle(self, ux: float, uy: float, pos: QPointF, modifiers) -> None:  # noqa: ANN001
        op = self._handle
        assert op is not None
        it = op.item.item
        if op.kind == "scale":
            factor = math.hypot(ux - op.anchor[0], uy - op.anchor[1]) / op.start_dist
            drag_scale(it, op.start, op.anchor, factor)
            op.label = f"×{it.scale[0]:.2f}"
        else:
            angle = pointer_angle(op.start.x, op.start.y, ux, uy)
            free = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
            drag_rotate(it, op.start, op.start_angle, angle, snap=not free)
            op.label = f"{(it.rotation + 180.0) % 360.0:.0f}°"  # TTS rotY, as in the panel
        op.changed = True
        op.label_pos = pos
        op.item.sync_from_model()
        self.items_changed.emit([op.item])
        self.viewport().update()

    def _update_hover_cursor(self, pos: QPointF) -> None:
        hit = self._hit_handle(pos)
        if hit is None:
            self.unsetCursor()
        elif hit[0] == "rotate":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            diag = hit[1] in (0, 2)
            self.setCursor(
                Qt.CursorShape.SizeFDiagCursor if diag else Qt.CursorShape.SizeBDiagCursor
            )

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001
        if self._pan_from is not None:
            self._pan_from = None
            self.unsetCursor()
            return
        if self._handle is not None:
            op, self._handle = self._handle, None
            if op.changed:
                self.edit_finished.emit([op.item], False)
            self.viewport().update()
            return
        if self._move is not None:
            op, self._move = self._move, None
            self._snap = None
            if op.moved:
                self.edit_finished.emit(op.items, True)
            elif not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                # A plain click inside a multi-selection selects just that object.
                self.scene().clearSelection()
                op.clicked.setSelected(True)
            self.viewport().update()
            return
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------
    # Keyboard
    # ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: ANN001
        step = NUDGE_BIG if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else NUDGE
        moves = {
            Qt.Key.Key_Left: (-step, 0.0),
            Qt.Key.Key_Right: (step, 0.0),
            Qt.Key.Key_Up: (0.0, -step),
            Qt.Key.Key_Down: (0.0, step),
        }
        if event.key() in moves:
            self.nudge.emit(*moves[event.key()])
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------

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

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.resetTransform()  # draw in viewport pixels: constant size at any zoom
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._snap is not None:
            self._paint_snap(painter, self._snap)
        target = self._handle_target()
        if target is not None and self._move is None:
            self._paint_handles(painter, target)
        if self._handle is not None and self._handle.label:
            self._paint_label(painter, self._handle.label, self._handle.label_pos)
        painter.restore()

    def _view_pt(self, ux: float, uy: float) -> QPointF:
        return QPointF(self.mapFromScene(QPointF(ux * PX, uy * PX)))

    def _paint_snap(self, painter: QPainter, snap: SnapResult) -> None:
        margin = 0.6  # units past the boxes so the line reads as a guide
        for g in snap.guides:
            pen = QPen(_GUIDE_COLOR, 1, Qt.PenStyle.DashLine if g.grid else Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            if g.vertical:
                a, b = self._view_pt(g.pos, g.start - margin), self._view_pt(g.pos, g.end + margin)
            else:
                a, b = self._view_pt(g.start - margin, g.pos), self._view_pt(g.end + margin, g.pos)
            painter.drawLine(a, b)
        painter.setPen(QPen(_GUIDE_COLOR, 1.5))
        tick = 5
        for s in snap.spacings:
            if s.horizontal:
                a, b = self._view_pt(s.a, s.at), self._view_pt(s.b, s.at)
                painter.drawLine(a, b)
                for p in (a, b):
                    painter.drawLine(p + QPointF(0, -tick), p + QPointF(0, tick))
            else:
                a, b = self._view_pt(s.at, s.a), self._view_pt(s.at, s.b)
                painter.drawLine(a, b)
                for p in (a, b):
                    painter.drawLine(p + QPointF(-tick, 0), p + QPointF(tick, 0))

    def _paint_handles(self, painter: QPainter, gi: TableObjectItem) -> None:
        knob, top_mid = self._rotate_knob(gi)
        knob_v, top_v = QPointF(self.mapFromScene(knob)), QPointF(self.mapFromScene(top_mid))
        painter.setPen(QPen(_HANDLE_COLOR, 1.5))
        painter.drawLine(top_v, knob_v)
        painter.setBrush(QBrush(QColor("#1e1e2e")))
        painter.drawEllipse(knob_v, HANDLE_PX / 2 + 1, HANDLE_PX / 2 + 1)
        painter.setBrush(QBrush(_HANDLE_COLOR))
        painter.setPen(QPen(QColor("#11111b"), 1))
        h = HANDLE_PX
        for corner in self._corners(gi):
            c = QPointF(self.mapFromScene(corner))
            painter.drawRect(QRectF(c.x() - h / 2, c.y() - h / 2, h, h))

    @staticmethod
    def _paint_label(painter: QPainter, text: str, pos: QPointF) -> None:
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        w = 12 + 8 * len(text)
        rect = QRectF(pos.x() + 14, pos.y() + 14, w, 22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(17, 17, 27, 225)))
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(_HANDLE_COLOR)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
