"""Scene items for the table editor: one per TTS object, plus snap point markers."""

from collections.abc import Callable

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QGraphicsItem

from ..table import ImageRef, ItemKind, SnapPoint, TableItem, apply_image_aspect

PX = 50.0  # scene pixels per TTS unit
_MIN_LABEL_PX = 60  # placeholders narrower than this (scene px) skip their text label
_MIN_BADGE_PX = 50
_ZONE_Z_OFFSET = 10_000  # zones are drawn (and picked) below every object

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


def cell_rect(pixmap: QPixmap, ref: ImageRef) -> QRectF:
    """Source rect of a sprite-sheet cell (or the whole image)."""
    cw = pixmap.width() / ref.cols
    ch = pixmap.height() / ref.rows
    col, row = ref.index % ref.cols, ref.index // ref.cols
    return QRectF(col * cw, row * ch, cw, ch)


class TableObjectItem(QGraphicsItem):
    """Draws one TableItem. Dragging it updates the model and calls on_moved."""

    def __init__(self, item: TableItem) -> None:
        super().__init__()
        self.item = item
        self.on_moved: Callable[[TableObjectItem], None] | None = None
        self._pixmaps: dict[str, QPixmap] = {}
        self._syncing = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setToolTip(item.label)
        self.sync_from_model()

    # ------------------------------------------------------------------
    # Model <-> item
    # ------------------------------------------------------------------

    def sync_from_model(self) -> None:
        """Re-read position, rotation, size, stacking and movability from the TableItem."""
        it = self.item
        self._syncing = True
        try:
            self.prepareGeometryChange()
            self.setPos(it.x * PX, it.y * PX)
            self.setRotation(it.rotation)
            self.setZValue(it.height - (_ZONE_Z_OFFSET if it.kind == ItemKind.ZONE else 0))
            self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, it.editable)
        finally:
            self._syncing = False
        self.update()

    def itemChange(self, change, value):  # noqa: ANN001, ANN201
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and not self._syncing:
            self.item.x = self.pos().x() / PX
            self.item.y = self.pos().y() / PX
            if self.on_moved:
                self.on_moved(self)
        return super().itemChange(change, value)

    def set_pixmap(self, url: str, pixmap: QPixmap) -> None:
        """Receive a loaded image: kept for drawing either side; the front sets the shape."""
        if pixmap.isNull():
            return
        self.prepareGeometryChange()
        self._pixmaps[url] = pixmap
        shape = self.item.shape_image
        if shape and shape.url == url:
            cell = cell_rect(pixmap, shape)
            if cell.height() > 0:
                apply_image_aspect(self.item, cell.width() / cell.height())
        self.update()

    def has_pixmap(self, url: str) -> bool:
        return url in self._pixmaps

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------

    def boundingRect(self) -> QRectF:
        w, d = self.item.width * PX, self.item.depth * PX
        pad = 3.0
        return QRectF(-w / 2 - pad, -d / 2 - pad, w + 2 * pad, d + 2 * pad)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        if self.item.round_shape:
            path.addEllipse(self._body())
        else:
            path.addRect(self._body())
        return path

    def _body(self) -> QRectF:
        w, d = self.item.width * PX, self.item.depth * PX
        return QRectF(-w / 2, -d / 2, w, d)

    def paint(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        body = self._body()
        it = self.item
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        image = it.image
        pixmap = self._pixmaps.get(image.url) if image else None

        if it.kind == ItemKind.ZONE:
            color = QColor(_KIND_COLOR[ItemKind.ZONE])
            color.setAlpha(35)
            painter.setBrush(QBrush(color))
            painter.setPen(QPen(QColor("#89b4fa"), 1.5, Qt.PenStyle.DashLine))
            painter.drawRect(body)
            self._draw_label(painter, body, it.label, it.rotation)
        elif pixmap is not None and image is not None:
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
            painter.drawPixmap(body, pixmap, cell_rect(pixmap, image))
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
