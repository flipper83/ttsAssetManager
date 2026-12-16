"""Top-down 2D view of a TTS save (pure logic, no Qt, no I/O).

TTS is Y-up: the table is the X/Z plane. This module projects every object in
``ObjectStates`` onto that plane as a ``TableItem`` (centre, footprint size,
rotation, face up/down, image reference) so a UI can draw it without knowing
anything about the TTS JSON format.

Screen conventions used by every consumer:
- screen x =  posX
- screen y = -posZ  (+Z points away from the white player, i.e. "up" on screen)
- rotation = rotY - 180, clockwise in degrees (TTS objects face the white
  player at rotY = 180, which must render upright)

Footprint sizes at scale 1 live in ``BASE_SIZES``. They were calibrated against
a top-down TTS screenshot of a real save (~18 px per unit): cards are 2 x 3, and
image-shaped objects (tokens, tiles) keep a constant *area* — base² per unit of
scale — with the image aspect ratio splitting it between width and depth.
"""

import copy
import math
from dataclasses import dataclass, field
from enum import StrEnum


class ItemKind(StrEnum):
    CARD = "card"
    DECK = "deck"
    TILE = "tile"
    TOKEN = "token"
    FIGURINE = "figurine"
    CONTAINER = "container"
    ZONE = "zone"
    OTHER = "other"


# Footprint (width, depth) in TTS units at scale 1. For ASPECT_FROM_IMAGE kinds this is the
# size of a square image; other aspect ratios keep the same area (see apply_image_aspect).
BASE_SIZES: dict[ItemKind, tuple[float, float]] = {
    ItemKind.CARD: (2.0, 3.0),
    ItemKind.DECK: (2.0, 3.0),
    ItemKind.TILE: (2.0, 2.0),
    ItemKind.TOKEN: (3.71, 3.71),
    ItemKind.FIGURINE: (1.0, 1.0),
    ItemKind.CONTAINER: (2.2, 2.2),
    ItemKind.ZONE: (1.0, 1.0),
    ItemKind.OTHER: (1.0, 1.0),
}

# Legacy "DeckCustom" cards take the shape of their sheet cell (measured: 1.51 cells -> 4.55 x 3.05
# at scale 1), with the same constant-area rule and base as tokens.
LEGACY_DECK_BASE = 3.71

# TTS renders bags with a cloth texture that darkens their ColorDiffuse.
CONTAINER_SHADE = 0.45

# Editing
ROTATION_STEP = 15.0  # degrees; rotations always land on multiples of this
SCALE_STEP = 1.1  # factor applied per scale-up/down
MIN_SCALE, MAX_SCALE = 0.05, 100.0
DROP_CLEARANCE = 0.5  # units above the highest object underneath when dropping onto it

# Kinds whose footprint follows the image aspect ratio (constant area).
ASPECT_FROM_IMAGE = {ItemKind.TILE, ItemKind.TOKEN, ItemKind.FIGURINE}

_CARD_NAMES = {"Card", "CardCustom"}
_DECK_NAMES = {"Deck", "DeckCustom"}
_TILE_NAMES = {"Custom_Tile"}
_TOKEN_NAMES = {"Custom_Token"}
_FIGURINE_NAMES = {"Figurine_Custom"}
_ZONE_NAMES = {
    "HandTrigger",
    "ScriptingTrigger",
    "FogOfWarTrigger",
    "FogOfWar",
    "RandomizeTrigger",
    "LayoutZone",
    "DeckZone",
    "HiddenZone",
}
_TILE_TYPE_CIRCLE = 2  # CustomTile.Type: 0 box, 1 hex, 2 circle, 3 rounded box
_CONTAINER_NAMES = {"Bag", "Custom_Model_Bag", "Infinite_Bag", "Custom_Model_Infinite_Bag"}


@dataclass(frozen=True)
class ImageRef:
    """An image URL, optionally a single cell of a sprite sheet (row-major index)."""

    url: str
    cols: int = 1
    rows: int = 1
    index: int = 0

    @property
    def is_sheet(self) -> bool:
        return self.cols * self.rows > 1


@dataclass
class TableItem:
    index: int  # position in save["ObjectStates"] (stable handle for edits)
    guid: str
    name: str  # TTS object type, e.g. "Deck", "Custom_Tile"
    nickname: str
    kind: ItemKind
    x: float  # screen-space centre (TTS units)
    y: float
    height: float  # posY — draw order (higher on top)
    rotation: float  # degrees, clockwise, 0 = upright for the white player
    width: float  # footprint in TTS units (scale already applied)
    depth: float
    face_down: bool = False
    locked: bool = False
    count: int = 0  # cards in a deck / objects in a container
    up_image: ImageRef | None = None  # what is visible face up
    down_image: ImageRef | None = None  # what is visible face down
    front: ImageRef | None = None  # front/back of the card or object currently on top
    back: ImageRef | None = None
    aspect_from_image: bool = False
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    area_base: float = 0.0  # side of the square footprint at scale 1, for aspect_from_image items
    round_shape: bool = False  # drawn as a circle/ellipse (bags, models, circular tiles)
    color: tuple[float, float, float] | None = None  # ColorDiffuse, for objects without image

    @property
    def label(self) -> str:
        return self.nickname or self.name

    @property
    def image(self) -> ImageRef | None:
        """The side currently visible."""
        return self.down_image if self.face_down else self.up_image

    @property
    def editable(self) -> bool:
        """Zones are structural and locked objects stay put (like in TTS) until unlocked."""
        return self.kind != ItemKind.ZONE and not self.locked

    @property
    def shape_image(self) -> ImageRef | None:
        """The image whose aspect ratio sets the footprint: the front, even when face down."""
        return self.front or self.image

    def image_urls_needed(self) -> list[str]:
        """URLs to load to draw this item: the visible side, plus the front if it sets the shape."""
        urls = [self.image.url] if self.image else []
        shape = self.shape_image
        if self.aspect_from_image and shape and shape.url not in urls:
            urls.append(shape.url)
        return urls


@dataclass
class SnapPoint:
    x: float
    y: float
    rotation: float


@dataclass
class TableLayout:
    items: list[TableItem] = field(default_factory=list)
    snap_points: list[SnapPoint] = field(default_factory=list)
    table_name: str = ""
    source_hash: str = ""  # hash of the save file this layout was read from (set by the manager)

    def image_urls(self) -> set[str]:
        urls = set()
        for item in self.items:
            for ref in (item.front, item.back, item.up_image, item.down_image):
                if ref and ref.url:
                    urls.add(ref.url)
        return urls


class TableConflictError(RuntimeError):
    """The save on disk no longer matches the layout being edited."""


# ----------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------


def layout_from_save(save: dict) -> TableLayout:
    """Project every top-level object (and global snap point) of a save onto the table plane."""
    layout = TableLayout(table_name=save.get("Table", ""))
    for i, obj in enumerate(save.get("ObjectStates", [])):
        layout.items.append(_item_from_object(i, obj))
    for sp in save.get("SnapPoints", []) or []:
        pos = sp.get("Position", {})
        rot = sp.get("Rotation", {})
        layout.snap_points.append(
            SnapPoint(
                x=float(pos.get("x", 0.0)),
                y=-float(pos.get("z", 0.0)),
                rotation=_screen_rotation(float(rot.get("y", 180.0))),
            )
        )
    return layout


def apply_image_aspect(item: TableItem, aspect: float) -> None:
    """Resize an image-shaped item (tile/token/figurine) once its image's width/height is known.

    TTS keeps the footprint area constant (base² at scale 1) and lets the aspect ratio split it:
    width = base·√aspect, depth = base/√aspect.
    """
    if not item.aspect_from_image or aspect <= 0:
        return
    base = item.area_base or BASE_SIZES[item.kind][0]
    root = math.sqrt(aspect)
    item.width = base * root * item.scale[0]
    item.depth = base / root * item.scale[2]


def is_face_down(rot_z: float) -> bool:
    """TTS objects flipped around their long axis have rotZ ≈ 180."""
    return abs(_normalize(rot_z)) > 90.0


# ----------------------------------------------------------------------
# Editing (mutates TableItems; apply_edits writes them back to a save)
# ----------------------------------------------------------------------


def snap_rotation(rotation: float, step: float = ROTATION_STEP) -> float:
    """Nearest multiple of step, in [0, 360)."""
    return (round(rotation / step) * step) % 360.0


def rotate_step(item: TableItem, direction: int, step: float = ROTATION_STEP) -> None:
    """Rotate to the next multiple of step clockwise (+1) or counter-clockwise (-1)."""
    eps = 1e-6
    current = item.rotation % 360.0
    if direction > 0:
        target = math.floor(current / step + eps) * step + step
    else:
        target = math.ceil(current / step - eps) * step - step
    item.rotation = target % 360.0


def set_rotation(item: TableItem, rotation: float, snap: bool = True) -> None:
    item.rotation = snap_rotation(rotation) if snap else rotation % 360.0


def flip(item: TableItem) -> None:
    item.face_down = not item.face_down


def scale_by(item: TableItem, factor: float) -> None:
    """Scale uniformly, clamped so the X scale stays within [MIN_SCALE, MAX_SCALE]."""
    sx = item.scale[0] or 1.0
    factor = min(max(factor, MIN_SCALE / sx), MAX_SCALE / sx)
    item.scale = tuple(s * factor for s in item.scale)  # type: ignore[assignment]
    item.width *= factor
    item.depth *= factor


def set_scale(item: TableItem, scale_x: float) -> None:
    scale_by(item, scale_x / (item.scale[0] or 1.0))


@dataclass(frozen=True)
class TransformSnapshot:
    """Transform state at the start of a handle drag, so each step recomputes from it."""

    x: float
    y: float
    width: float
    depth: float
    rotation: float
    scale: tuple[float, float, float]


def snapshot(item: TableItem) -> TransformSnapshot:
    return TransformSnapshot(item.x, item.y, item.width, item.depth, item.rotation, item.scale)


def restore(item: TableItem, snap: TransformSnapshot) -> None:
    item.x, item.y, item.width, item.depth = snap.x, snap.y, snap.width, snap.depth
    item.rotation, item.scale = snap.rotation, snap.scale


def drag_scale(
    item: TableItem, start: TransformSnapshot, anchor: tuple[float, float], factor: float
) -> None:
    """Scale uniformly by factor relative to start, keeping anchor fixed on the table.

    The anchor is the opposite corner (Keynote/Photoshop default) or the centre.
    """
    restore(item, start)
    scale_by(item, factor)
    effective = item.scale[0] / (start.scale[0] or 1.0)
    ax, ay = anchor
    item.x = ax + (start.x - ax) * effective
    item.y = ay + (start.y - ay) * effective


def pointer_angle(cx: float, cy: float, px: float, py: float) -> float:
    """Clockwise angle in degrees of the point (px, py) around (cx, cy); 0 = straight up."""
    return math.degrees(math.atan2(px - cx, -(py - cy))) % 360.0


def drag_rotate(
    item: TableItem, start: TransformSnapshot, start_angle: float, angle: float, snap: bool = True
) -> None:
    """Rotate by how far the pointer turned around the item since the drag started."""
    set_rotation(item, start.rotation + (angle - start_angle), snap=snap)


def footprint_bounds(item: TableItem) -> tuple[float, float, float, float]:
    """Axis-aligned (left, top, right, bottom) bounds of the rotated footprint, screen space."""
    a = math.radians(item.rotation)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    half_w = (item.width * c + item.depth * s) / 2
    half_h = (item.width * s + item.depth * c) / 2
    return item.x - half_w, item.y - half_h, item.x + half_w, item.y + half_h


def _overlaps(a: TableItem, b: TableItem) -> bool:
    al, at, ar, ab = footprint_bounds(a)
    bl, bt, br, bb = footprint_bounds(b)
    return al < br and bl < ar and at < bb and bt < ab


def resting_height(item: TableItem, others: list[TableItem]) -> float:
    """Height to drop item at so it lands on top of whatever it now overlaps, never lower.

    TTS resolves the rest with physics when the save loads; spawning inside another
    object would instead fling it away.
    """
    height = item.height
    for other in others:
        if other is item or other.kind == ItemKind.ZONE:
            continue
        if _overlaps(item, other):
            height = max(height, other.height + DROP_CLEARANCE)
    return height


def apply_edits(save: dict, items: list[TableItem]) -> dict:
    """Return a copy of save with the Transform/Locked state of the given items written back.

    Each item is matched by its ObjectStates index and must still have the same GUID;
    otherwise TableConflictError is raised and nothing is applied.
    """
    result = copy.deepcopy(save)
    objects = result.get("ObjectStates", [])
    for item in items:
        if item.index >= len(objects) or objects[item.index].get("GUID", "") != item.guid:
            raise TableConflictError(
                f"Object '{item.label}' ({item.guid}) is no longer at position {item.index}"
            )
    for item in items:
        obj = objects[item.index]
        t = obj.setdefault("Transform", {})
        t["posX"] = round(item.x, 5)
        t["posY"] = round(item.height, 5)
        t["posZ"] = round(-item.y, 5)
        t["rotY"] = round((item.rotation + 180.0) % 360.0, 5)
        if is_face_down(float(t.get("rotZ", 0.0))) != item.face_down:
            t["rotZ"] = round((float(t.get("rotZ", 0.0)) + 180.0) % 360.0, 5)
        t["scaleX"], t["scaleY"], t["scaleZ"] = (round(v, 5) for v in item.scale)
        obj["Locked"] = item.locked
    return result


# ----------------------------------------------------------------------
# Internal
# ----------------------------------------------------------------------


def _normalize(angle: float) -> float:
    """Map any angle to (-180, 180]."""
    a = angle % 360.0
    return a - 360.0 if a > 180.0 else a


def _screen_rotation(rot_y: float) -> float:
    return _normalize(rot_y - 180.0) % 360.0


def _kind_of(obj: dict) -> ItemKind:
    name = obj.get("Name", "")
    if name in _CARD_NAMES:
        return ItemKind.CARD
    if name in _DECK_NAMES:
        return ItemKind.DECK
    if name in _TILE_NAMES:
        return ItemKind.TILE
    if name in _TOKEN_NAMES:
        return ItemKind.TOKEN
    if name in _FIGURINE_NAMES:
        return ItemKind.FIGURINE
    if name in _ZONE_NAMES:
        return ItemKind.ZONE
    if name in _CONTAINER_NAMES or (obj.get("ContainedObjects") and name not in _DECK_NAMES):
        return ItemKind.CONTAINER
    return ItemKind.OTHER


def _card_images(card: dict, custom_deck: dict) -> tuple[ImageRef | None, ImageRef | None]:
    """Front/back image of a card, cropped from its CustomDeck sprite sheet via CardID."""
    card_id = card.get("CardID")
    if card_id is None:
        return None, None
    deck_key, index = divmod(int(card_id), 100)
    entry = (card.get("CustomDeck") or custom_deck).get(str(deck_key))
    if not entry:
        return None, None
    cols = int(entry.get("NumWidth", 1) or 1)
    rows = int(entry.get("NumHeight", 1) or 1)
    front = ImageRef(entry.get("FaceURL", ""), cols, rows, index) if entry.get("FaceURL") else None
    back_url = entry.get("BackURL", "")
    if not back_url:
        return front, None
    if entry.get("UniqueBack"):
        return front, ImageRef(back_url, cols, rows, index)
    return front, ImageRef(back_url)


def _item_from_object(index: int, obj: dict) -> TableItem:
    t = obj.get("Transform", {})
    kind = _kind_of(obj)
    scale = (
        float(t.get("scaleX", 1.0)),
        float(t.get("scaleY", 1.0)),
        float(t.get("scaleZ", 1.0)),
    )
    base_w, base_d = BASE_SIZES[kind]
    face_down = is_face_down(float(t.get("rotZ", 0.0)))

    item = TableItem(
        index=index,
        guid=obj.get("GUID", ""),
        name=obj.get("Name", ""),
        nickname=obj.get("Nickname", ""),
        kind=kind,
        x=float(t.get("posX", 0.0)),
        y=-float(t.get("posZ", 0.0)),
        height=float(t.get("posY", 0.0)),
        rotation=_screen_rotation(float(t.get("rotY", 180.0))),
        width=base_w * scale[0],
        depth=base_d * scale[2],
        face_down=face_down,
        locked=bool(obj.get("Locked", False)),
        aspect_from_image=kind in ASPECT_FROM_IMAGE,
        scale=scale,
    )

    if kind == ItemKind.CARD:
        item.front, item.back = _card_images(obj, obj.get("CustomDeck", {}))
        item.up_image, item.down_image = item.front, item.back
    elif kind == ItemKind.DECK:
        contained = obj.get("ContainedObjects", []) or []
        # Legacy decks may only list DeckIDs; a bare CardID is enough to find the image.
        cards = contained or [{"CardID": cid} for cid in obj.get("DeckIDs", [])]
        item.count = len(cards)
        if cards:
            # Face down, the visible card is the one drawn next (first); face up, the last one.
            custom_deck = obj.get("CustomDeck", {})
            item.up_image = _card_images(cards[-1], custom_deck)[0]
            item.down_image = _card_images(cards[0], custom_deck)[1]
            top = cards[0] if face_down else cards[-1]
            item.front, item.back = _card_images(top, custom_deck)
    elif kind in (ItemKind.TILE, ItemKind.TOKEN, ItemKind.FIGURINE):
        img = obj.get("CustomImage", {})
        if img.get("ImageURL"):
            item.front = ImageRef(img["ImageURL"])
        if img.get("ImageSecondaryURL"):
            item.back = ImageRef(img["ImageSecondaryURL"])
        # Without a back of its own, a flipped tile/token shows its front mirrored; keep the front.
        item.up_image, item.down_image = item.front, item.back or item.front
        item.round_shape = img.get("CustomTile", {}).get("Type") == _TILE_TYPE_CIRCLE
    elif kind == ItemKind.ZONE:
        # Zones are unit cubes stretched by their scale: the scale *is* the size.
        item.width, item.depth = scale[0], scale[2]
    elif kind == ItemKind.CONTAINER:
        item.count = len(obj.get("ContainedObjects", []) or [])

    if item.name == "DeckCustom":
        item.aspect_from_image = True
        item.area_base = LEGACY_DECK_BASE
    if kind in (ItemKind.CARD, ItemKind.DECK) and obj.get("SidewaysCard"):
        item.width, item.depth = item.depth, item.width
    if kind in (ItemKind.CONTAINER, ItemKind.OTHER):
        item.round_shape = kind == ItemKind.CONTAINER or item.name.startswith("Custom_Model")
        c = obj.get("ColorDiffuse")
        if c:
            shade = CONTAINER_SHADE if kind == ItemKind.CONTAINER else 1.0
            r, g, b = (float(c.get(ch, 1.0)) * shade for ch in "rgb")
            item.color = (r, g, b)
    return item
