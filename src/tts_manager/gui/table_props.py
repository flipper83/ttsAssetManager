"""Properties panel of the table editor: read-only info plus editors for the transform."""

from PyQt6.QtCore import QLocale, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QWidget,
)

from ..table import MAX_SCALE, MIN_SCALE, ROTATION_STEP, ItemKind, TableItem

_COORD_RANGE = 500.0


def _value_label() -> QLabel:
    label = QLabel("—")
    label.setObjectName("prop_value")
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    # Ignore the text's preferred width so selecting an object never widens the dock;
    # long values wrap instead. The dock can still be resized by hand.
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _spin(minimum: float, maximum: float, step: float, decimals: int) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(minimum, maximum)
    spin.setSingleStep(step)
    spin.setDecimals(decimals)
    spin.setKeyboardTracking(False)  # emit on Enter / arrows / focus out, not per keystroke
    # Always "." as decimal separator (UI is English; a system locale may expect ",").
    spin.setLocale(QLocale.c())
    spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    spin.setMinimumWidth(60)
    spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
    return spin


class PropertiesPanel(QWidget):
    """Shows the selected item. Edits are emitted as (field, value); the window applies them.

    Fields: "x", "z" (TTS posX/posZ), "rotation" (TTS rotY), "scale" (uniform, X axis),
    "face_down" and "locked".
    """

    edited = pyqtSignal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        form = QFormLayout(self)
        # Explicit so macOS defaults (centred form, fields kept at size hint) don't apply.
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self._name = _value_label()
        self._type = _value_label()
        self._guid = _value_label()
        self._count = _value_label()
        self._image = _value_label()
        self._height = _value_label()

        self._x = _spin(-_COORD_RANGE, _COORD_RANGE, 0.5, 2)
        self._z = _spin(-_COORD_RANGE, _COORD_RANGE, 0.5, 2)
        position = QWidget()
        row = QHBoxLayout(position)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("X"))
        row.addWidget(self._x, 1)
        row.addWidget(QLabel("Z"))
        row.addWidget(self._z, 1)

        self._rotation = _spin(0.0, 360.0 - ROTATION_STEP, ROTATION_STEP, 0)
        self._rotation.setWrapping(True)
        self._rotation.setSuffix("°")
        self._scale = _spin(MIN_SCALE, MAX_SCALE, 0.1, 2)
        self._face_down = QCheckBox("Face down")
        self._locked = QCheckBox("Locked")

        form.addRow("Name:", self._name)
        form.addRow("Type:", self._type)
        form.addRow("GUID:", self._guid)
        form.addRow("Position:", position)
        form.addRow("Height:", self._height)
        form.addRow("Rotation:", self._rotation)
        form.addRow("Scale:", self._scale)
        form.addRow("", self._face_down)
        form.addRow("", self._locked)
        form.addRow("Count:", self._count)
        form.addRow("Image:", self._image)

        self._editors = (self._x, self._z, self._rotation, self._scale, self._face_down)
        self._x.valueChanged.connect(lambda v: self.edited.emit("x", v))
        self._z.valueChanged.connect(lambda v: self.edited.emit("z", v))
        self._rotation.valueChanged.connect(lambda v: self.edited.emit("rotation", v))
        self._scale.valueChanged.connect(lambda v: self.edited.emit("scale", v))
        self._face_down.toggled.connect(lambda v: self.edited.emit("face_down", v))
        self._locked.toggled.connect(lambda v: self.edited.emit("locked", v))

        self.show_items([])

    def show_items(self, items: list[TableItem]) -> None:
        """Refresh from the selection without emitting edits."""
        widgets = (*self._editors, self._locked)
        for w in widgets:
            w.blockSignals(True)
        try:
            if len(items) == 1:
                self._show_one(items[0])
            else:
                self._show_none(f"{len(items)} selected" if items else "—")
        finally:
            for w in widgets:
                w.blockSignals(False)

    def _show_none(self, text: str) -> None:
        for label in (self._name, self._type, self._guid, self._height, self._count, self._image):
            label.setText(text if label is self._name else "—")
        for w in (*self._editors, self._locked):
            w.setEnabled(False)
        for spin in (self._x, self._z, self._rotation, self._scale):
            spin.setSpecialValueText("")
            spin.clear()
        self._face_down.setChecked(False)
        self._locked.setChecked(False)

    def _show_one(self, it: TableItem) -> None:
        self._name.setText(it.nickname or "—")
        self._type.setText(it.name)
        self._guid.setText(it.guid or "—")
        self._height.setText(f"{it.height:.2f}")
        has_count = it.kind in (ItemKind.DECK, ItemKind.CONTAINER)
        self._count.setText(str(it.count) if has_count else "—")
        # Zero-width spaces after separators let long URLs wrap inside the panel.
        image = it.image.url.replace("/", "/​") if it.image else "—"
        if it.image and it.image.is_sheet:
            image += f"\n(cell {it.image.index} of {it.image.cols}×{it.image.rows})"
        self._image.setText(image)

        self._x.setValue(it.x)
        self._z.setValue(-it.y)
        self._rotation.setValue((it.rotation + 180.0) % 360.0)
        self._scale.setValue(it.scale[0])
        self._face_down.setChecked(it.face_down)
        self._locked.setChecked(it.locked)

        for w in self._editors:
            w.setEnabled(it.editable)
        self._locked.setEnabled(it.kind != ItemKind.ZONE)
