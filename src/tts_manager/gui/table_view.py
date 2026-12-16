"""QGraphicsView for the table editor: grid background, zoom (wheel/pinch), pan, drag end."""

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QGraphicsScene, QGraphicsView

from .table_items import PX, SnapPointItem

MIN_ZOOM, MAX_ZOOM = 0.05, 20.0


class TableView(QGraphicsView):
    cursor_moved = pyqtSignal(float, float)  # TTS posX, posZ under the cursor
    drag_finished = pyqtSignal()  # left button released after interacting with items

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

    def _object_at(self, pos) -> bool:  # noqa: ANN001
        return any(
            not isinstance(i, SnapPointItem) and i.isVisible() for i in self.items(pos.toPoint())
        )

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        on_background = not self._object_at(event.position())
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
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_finished.emit()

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
