from pathlib import Path

import pytest

from tts_manager.builder import build_card, build_deck, build_tile, build_token
from tts_manager.image_cache import ImageCache, tts_cache_name
from tts_manager.table import (
    BASE_SIZES,
    DROP_CLEARANCE,
    MIN_SCALE,
    ImageRef,
    ItemKind,
    TableConflictError,
    apply_edits,
    apply_image_aspect,
    drag_rotate,
    drag_scale,
    flip,
    footprint_bounds,
    is_face_down,
    layout_from_save,
    pointer_angle,
    resting_height,
    rotate_step,
    scale_by,
    set_rotation,
    set_scale,
    snap_rotation,
    snapshot,
)


def _save(*objects: dict, **extra) -> dict:
    return {"ObjectStates": list(objects), **extra}


def _place(obj: dict, **transform) -> dict:
    obj["Transform"].update(transform)
    return obj


# ----------------------------------------------------------------------
# Projection
# ----------------------------------------------------------------------


def test_position_projects_onto_screen_plane() -> None:
    token = _place(build_token("gem", "https://x/gem.png"), posX=3.0, posY=1.5, posZ=4.0)
    item = layout_from_save(_save(token)).items[0]
    assert (item.x, item.y, item.height) == (3.0, -4.0, 1.5)


@pytest.mark.parametrize(
    ("rot_y", "expected"), [(180.0, 0.0), (270.0, 90.0), (90.0, 270.0), (0.0, 180.0)]
)
def test_rotation_is_upright_at_tts_default(rot_y: float, expected: float) -> None:
    token = _place(build_token("gem", "https://x/gem.png"), rotY=rot_y)
    assert layout_from_save(_save(token)).items[0].rotation == pytest.approx(expected)


@pytest.mark.parametrize(
    ("rot_z", "down"),
    [(0.0, False), (180.0, True), (-180.0, True), (179.0, True), (359.0, False), (45.0, False)],
)
def test_is_face_down(rot_z: float, down: bool) -> None:
    assert is_face_down(rot_z) is down


def test_index_and_guid_kept_for_later_edits() -> None:
    save = _save(build_token("a", "u"), build_token("b", "u"))
    items = layout_from_save(save).items
    assert [i.index for i in items] == [0, 1]
    assert items[1].guid == save["ObjectStates"][1]["GUID"]


def test_scale_multiplies_footprint() -> None:
    card = _place(build_card("hero", 1, "https://x/f.png"), scaleX=2.0, scaleZ=0.5)
    item = layout_from_save(_save(card)).items[0]
    base_w, base_d = BASE_SIZES[ItemKind.CARD]
    assert (item.width, item.depth) == (pytest.approx(base_w * 2), pytest.approx(base_d * 0.5))


# ----------------------------------------------------------------------
# Images
# ----------------------------------------------------------------------


def test_standalone_card_images() -> None:
    item = layout_from_save(
        _save(build_card("hero", 3, "https://x/f.png", "https://x/b.png"))
    ).items[0]
    assert item.kind == ItemKind.CARD
    assert item.front == ImageRef("https://x/f.png", 1, 1, 0)
    assert item.image == item.front
    assert item.back == ImageRef("https://x/b.png")


def test_face_down_card_shows_back() -> None:
    card = _place(build_card("hero", 3, "https://x/f.png", "https://x/b.png"), rotZ=180.0)
    item = layout_from_save(_save(card)).items[0]
    assert item.face_down
    assert item.image == item.back


def test_face_down_card_without_back_has_no_image() -> None:
    card = _place(build_card("hero", 3, "https://x/f.png"), rotZ=180.0)
    assert layout_from_save(_save(card)).items[0].image is None


def test_face_up_deck_shows_last_card_cell() -> None:
    deck = build_deck("spells", 2, "https://x/sheet.png", "https://x/back.png", 3, 2, 5)
    item = layout_from_save(_save(deck)).items[0]
    assert item.kind == ItemKind.DECK
    assert item.count == 5
    assert item.image == ImageRef("https://x/sheet.png", 3, 2, 4)


def test_face_down_deck_shows_shared_back() -> None:
    deck = _place(
        build_deck("spells", 2, "https://x/sheet.png", "https://x/back.png", 3, 2, 5), rotZ=180.0
    )
    item = layout_from_save(_save(deck)).items[0]
    assert item.image == ImageRef("https://x/back.png")
    assert item.front == ImageRef("https://x/sheet.png", 3, 2, 0)


def test_unique_back_deck_crops_back_sheet() -> None:
    deck = _place(
        build_deck("heroes", 1, "https://x/f.png", "https://x/b.png", 2, 2, 3, unique_back=True),
        rotZ=180.0,
    )
    item = layout_from_save(_save(deck)).items[0]
    assert item.image == ImageRef("https://x/b.png", 2, 2, 0)


def test_tile_images_and_aspect_flag() -> None:
    item = layout_from_save(
        _save(build_tile("forest", "https://x/a.png", "https://x/b.png"))
    ).items[0]
    assert item.kind == ItemKind.TILE
    assert item.aspect_from_image
    assert item.front == ImageRef("https://x/a.png")
    assert item.back == ImageRef("https://x/b.png")


def test_face_down_token_without_back_keeps_front() -> None:
    token = _place(build_token("gem", "https://x/gem.png"), rotZ=180.0)
    item = layout_from_save(_save(token)).items[0]
    assert item.image == ImageRef("https://x/gem.png")


def test_apply_image_aspect_keeps_area_and_scale() -> None:
    tile = _place(build_tile("board", "https://x/a.png"), scaleX=2.0, scaleZ=2.0)
    item = layout_from_save(_save(tile)).items[0]
    apply_image_aspect(item, 1.5)
    base = BASE_SIZES[ItemKind.TILE][0]
    assert item.width / item.depth == pytest.approx(1.5)
    assert item.width * item.depth == pytest.approx((base * 2.0) ** 2)


def test_token_size_matches_tts_reference() -> None:
    # Measured in TTS: a 2048x1311 token at scale 10.47 covers ~48.8 x 31.0 units.
    token = _place(build_token("board", "https://x/board.png"), scaleX=10.47, scaleZ=10.47)
    item = layout_from_save(_save(token)).items[0]
    apply_image_aspect(item, 2048 / 1311)
    assert item.width == pytest.approx(48.8, rel=0.02)
    assert item.depth == pytest.approx(31.0, rel=0.02)


def test_card_size_matches_tts_reference() -> None:
    # Measured in TTS: a deck at scale 1.35 covers ~2.7 x 4.0 units.
    deck = _place(
        build_deck("d", 1, "https://x/s.png", "https://x/b.png", 2, 1, 2), scaleX=1.35, scaleZ=1.35
    )
    item = layout_from_save(_save(deck)).items[0]
    assert item.width == pytest.approx(2.7, rel=0.03)
    assert item.depth == pytest.approx(4.0, rel=0.03)


def test_sideways_card_swaps_footprint() -> None:
    card = build_card("wide", 1, "https://x/f.png")
    card["SidewaysCard"] = True
    item = layout_from_save(_save(card)).items[0]
    assert item.width > item.depth


def test_legacy_deck_with_only_deck_ids_shows_top_card() -> None:
    deck = build_deck("d", 16, "https://x/s.png", "https://x/b.png", 10, 7, 3)
    del deck["ContainedObjects"]
    item = layout_from_save(_save(deck)).items[0]
    assert item.count == 3
    assert item.image == ImageRef("https://x/s.png", 10, 7, 2)


def test_circular_tile_is_round() -> None:
    tile = build_tile("coin", "https://x/c.png")
    tile["CustomImage"]["CustomTile"]["Type"] = 2
    assert layout_from_save(_save(tile)).items[0].round_shape


def test_models_use_color_diffuse_and_round_shape() -> None:
    model = {
        "Name": "Custom_Model",
        "Transform": {},
        "ColorDiffuse": {"r": 0.1, "g": 0.5, "b": 1.0},
    }
    item = layout_from_save(_save(model)).items[0]
    assert item.round_shape
    assert item.color == (0.1, 0.5, 1.0)


def test_apply_image_aspect_ignores_cards() -> None:
    item = layout_from_save(_save(build_card("hero", 1, "https://x/f.png"))).items[0]
    before = (item.width, item.depth)
    apply_image_aspect(item, 3.0)
    assert (item.width, item.depth) == before


def test_image_urls_collects_fronts_and_backs() -> None:
    save = _save(
        build_tile("forest", "https://x/a.png", "https://x/b.png"),
        build_token("gem", "https://x/g.png"),
    )
    assert layout_from_save(save).image_urls() == {
        "https://x/a.png",
        "https://x/b.png",
        "https://x/g.png",
    }


# ----------------------------------------------------------------------
# Unknown objects, zones, snap points
# ----------------------------------------------------------------------


def test_unknown_objects_become_placeholders() -> None:
    die = {
        "Name": "Die_6",
        "GUID": "abc123",
        "Transform": {"posX": 1.0, "posZ": 2.0, "rotY": 180.0},
    }
    item = layout_from_save(_save(die)).items[0]
    assert item.kind == ItemKind.OTHER
    assert item.image is None
    assert item.label == "Die_6"


def test_bag_is_container_with_count() -> None:
    bag = {
        "Name": "Bag",
        "Transform": {},
        "ContainedObjects": [{"Name": "Die_6"}, {"Name": "Die_6"}],
    }
    item = layout_from_save(_save(bag)).items[0]
    assert item.kind == ItemKind.CONTAINER
    assert item.count == 2


def test_zone_size_comes_from_scale() -> None:
    zone = {"Name": "HandTrigger", "Transform": {"scaleX": 12.0, "scaleY": 5.0, "scaleZ": 4.0}}
    item = layout_from_save(_save(zone)).items[0]
    assert item.kind == ItemKind.ZONE
    assert (item.width, item.depth) == (12.0, 4.0)


def test_snap_points_are_projected() -> None:
    save = _save(
        SnapPoints=[{"Position": {"x": 1.0, "y": 1.0, "z": 2.0}, "Rotation": {"y": 270.0}}]
    )
    snap = layout_from_save(save).snap_points[0]
    assert (snap.x, snap.y) == (1.0, -2.0)
    assert snap.rotation == pytest.approx(90.0)


def test_table_name_and_empty_save() -> None:
    layout = layout_from_save({"Table": "Table_Custom"})
    assert layout.table_name == "Table_Custom"
    assert layout.items == [] and layout.snap_points == []


# ----------------------------------------------------------------------
# Image cache (no network: only cache hits are exercised)
# ----------------------------------------------------------------------


def test_tts_cache_name_strips_non_alphanumerics() -> None:
    assert tts_cache_name("https://a.github.io/r/x_1.png") == "httpsagithubiorx1png"


def test_image_cache_prefers_tts_mod_cache(tmp_path: Path) -> None:
    url = "https://a.github.io/r/gem.png"
    tts_dir = tmp_path / "Mods" / "Images"
    tts_dir.mkdir(parents=True)
    tts_file = tts_dir / f"{tts_cache_name(url)}.png"
    tts_file.write_bytes(b"img")
    cache = ImageCache(tmp_path / "cache", tts_dir)
    assert cache.get(url) == tts_file


def test_image_cache_hits_own_cache(tmp_path: Path) -> None:
    url = "https://a.github.io/r/gem.png"
    cache = ImageCache(tmp_path / "cache", tmp_path / "missing")
    cached = cache.cache_path(url)
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"img")
    assert cache.get(url) == cached
    assert cache.lookup("https://a.github.io/r/other.png") is None


def test_image_cache_empty_url(tmp_path: Path) -> None:
    assert ImageCache(tmp_path).get("") is None


def test_legacy_deck_custom_follows_cell_shape() -> None:
    # Measured in TTS: a DeckCustom with 1.51-aspect cells at scale 1 covers ~4.55 x 3.05 units.
    deck = build_deck("d", 16, "https://x/s.png", "https://x/b.png", 10, 7, 3)
    deck["Name"] = "DeckCustom"
    item = layout_from_save(_save(deck)).items[0]
    apply_image_aspect(item, 1.51)
    assert item.width == pytest.approx(4.55, rel=0.03)
    assert item.depth == pytest.approx(3.05, rel=0.03)


def test_regular_deck_ignores_image_aspect() -> None:
    item = layout_from_save(_save(build_deck("d", 1, "https://x/s.png", "", 2, 1, 2))).items[0]
    before = (item.width, item.depth)
    apply_image_aspect(item, 1.51)
    assert (item.width, item.depth) == before


def test_bags_are_shaded() -> None:
    bag = {"Name": "Bag", "Transform": {}, "ColorDiffuse": {"r": 1.0, "g": 1.0, "b": 1.0}}
    item = layout_from_save(_save(bag)).items[0]
    assert all(ch < 0.5 for ch in item.color or ())


def test_face_down_deck_custom_takes_shape_from_front() -> None:
    deck = _place(build_deck("d", 16, "https://x/s.png", "https://x/b.png", 10, 7, 3), rotZ=180.0)
    deck["Name"] = "DeckCustom"
    item = layout_from_save(_save(deck)).items[0]
    assert item.image == ImageRef("https://x/b.png")
    assert item.shape_image == ImageRef("https://x/s.png", 10, 7, 0)
    assert item.image_urls_needed() == ["https://x/b.png", "https://x/s.png"]


def test_regular_items_need_only_visible_image() -> None:
    deck = _place(build_deck("d", 1, "https://x/s.png", "https://x/b.png", 2, 1, 2), rotZ=180.0)
    assert layout_from_save(_save(deck)).items[0].image_urls_needed() == ["https://x/b.png"]


# ----------------------------------------------------------------------
# Editing
# ----------------------------------------------------------------------


def _item(obj: dict):
    return layout_from_save(_save(obj)).items[0]


@pytest.mark.parametrize(
    ("rotation", "expected"), [(0.0, 0.0), (7.0, 0.0), (8.0, 15.0), (352.0, 345.0), (359.0, 0.0)]
)
def test_snap_rotation(rotation: float, expected: float) -> None:
    assert snap_rotation(rotation) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("start", "direction", "expected"),
    [
        (0.0, 1, 15.0),
        (0.0, -1, 345.0),
        (7.0, 1, 15.0),
        (7.0, -1, 0.0),
        (345.0, 1, 0.0),
        (15.0, -1, 0.0),
    ],
)
def test_rotate_step_lands_on_next_multiple(start: float, direction: int, expected: float) -> None:
    item = _item(build_token("gem", "u"))
    item.rotation = start
    rotate_step(item, direction)
    assert item.rotation == pytest.approx(expected)


def test_flip_swaps_visible_side_of_card() -> None:
    item = _item(build_card("hero", 1, "https://x/f.png", "https://x/b.png"))
    flip(item)
    assert item.face_down and item.image == ImageRef("https://x/b.png")
    flip(item)
    assert item.image == ImageRef("https://x/f.png", 1, 1, 0)


def test_flip_deck_shows_first_card_back_then_last_card_front() -> None:
    deck = _place(
        build_deck("d", 2, "https://x/s.png", "https://x/b.png", 3, 2, 5, unique_back=True),
        rotZ=180.0,
    )
    item = _item(deck)
    assert item.image == ImageRef("https://x/b.png", 3, 2, 0)
    flip(item)
    assert item.image == ImageRef("https://x/s.png", 3, 2, 4)


def test_scale_by_is_uniform_and_resizes_footprint() -> None:
    item = _item(build_card("hero", 1, "u"))
    w, d = item.width, item.depth
    scale_by(item, 2.0)
    assert item.scale == (2.0, 2.0, 2.0)
    assert (item.width, item.depth) == (pytest.approx(w * 2), pytest.approx(d * 2))


def test_scale_is_clamped() -> None:
    item = _item(build_card("hero", 1, "u"))
    set_scale(item, 0.0001)
    assert item.scale[0] == pytest.approx(MIN_SCALE)


def test_locked_and_zone_items_are_not_editable() -> None:
    card = build_card("hero", 1, "u")
    assert _item(card).editable
    card["Locked"] = True
    assert not _item(card).editable
    assert not _item({"Name": "HandTrigger", "Transform": {}}).editable


def test_resting_height_lands_on_top_of_overlapping_objects() -> None:
    board = _place(build_tile("board", "u"), posY=1.0, scaleX=5.0, scaleZ=5.0)
    gem = _place(build_token("gem", "u"), posX=30.0, posY=1.0, scaleX=0.2, scaleZ=0.2)
    zone = {"Name": "HandTrigger", "Transform": {"posY": 10.0, "scaleX": 50.0, "scaleZ": 50.0}}
    items = layout_from_save(_save(board, gem, zone)).items
    gem_item = items[1]
    assert resting_height(gem_item, items) == pytest.approx(1.0)  # off the board; zones ignored
    gem_item.x = 0.0
    assert resting_height(gem_item, items) == pytest.approx(1.0 + DROP_CLEARANCE)


def test_footprint_bounds_account_for_rotation() -> None:
    item = _item(build_card("hero", 1, "u"))  # 2 x 3
    item.rotation = 90.0
    left, top, right, bottom = footprint_bounds(item)
    assert (right - left, bottom - top) == (pytest.approx(3.0), pytest.approx(2.0))


def test_apply_edits_writes_transform_and_lock() -> None:
    card = _place(build_card("hero", 1, "u"), posX=1.0, posY=1.5, posZ=2.0, rotY=180.0, rotZ=0.0)
    save = _save(card, build_token("gem", "u"))
    item = layout_from_save(save).items[0]
    item.x, item.y, item.height = 4.0, -6.0, 2.0
    rotate_step(item, 1)
    flip(item)
    scale_by(item, 1.5)
    item.locked = True

    out = apply_edits(save, [item])
    t = out["ObjectStates"][0]["Transform"]
    assert (t["posX"], t["posY"], t["posZ"]) == (4.0, 2.0, 6.0)
    assert t["rotY"] == pytest.approx(195.0)
    assert t["rotZ"] == pytest.approx(180.0)
    assert (t["scaleX"], t["scaleY"], t["scaleZ"]) == (1.5, 1.5, 1.5)
    assert out["ObjectStates"][0]["Locked"] is True
    # Input untouched, other objects untouched.
    assert save["ObjectStates"][0]["Transform"]["posX"] == 1.0
    assert out["ObjectStates"][1] == save["ObjectStates"][1]


def test_apply_edits_flip_back_restores_rot_z() -> None:
    card = _place(build_card("hero", 1, "u"), rotZ=180.0)
    save = _save(card)
    item = layout_from_save(save).items[0]
    flip(item)
    assert apply_edits(save, [item])["ObjectStates"][0]["Transform"]["rotZ"] == pytest.approx(0.0)


def test_apply_edits_unflipped_keeps_rot_z() -> None:
    card = _place(build_card("hero", 1, "u"), rotZ=179.5)
    save = _save(card)
    item = layout_from_save(save).items[0]
    item.x = 3.0
    assert apply_edits(save, [item])["ObjectStates"][0]["Transform"]["rotZ"] == 179.5


def test_apply_edits_detects_moved_objects() -> None:
    save = _save(build_token("a", "u"), build_token("b", "u"))
    item = layout_from_save(save).items[1]
    save["ObjectStates"].pop(0)  # someone removed an object: indices shifted
    with pytest.raises(TableConflictError):
        apply_edits(save, [item])


# ----------------------------------------------------------------------
# Handle drags
# ----------------------------------------------------------------------


def test_drag_scale_keeps_opposite_corner_fixed() -> None:
    item = _item(build_card("hero", 1, "u"))  # 2 x 3 centred at (0, 0)
    start = snapshot(item)
    anchor = (-1.0, -1.5)  # top-left corner; dragging the bottom-right one
    drag_scale(item, start, anchor, 2.0)
    assert item.scale[0] == pytest.approx(2.0)
    assert (item.x, item.y) == (pytest.approx(1.0), pytest.approx(1.5))
    assert item.x - item.width / 2 == pytest.approx(-1.0)  # anchor edge unchanged


def test_drag_scale_from_centre_keeps_position() -> None:
    item = _item(_place(build_card("hero", 1, "u"), posX=3.0, posZ=-4.0))
    start = snapshot(item)
    drag_scale(item, start, (item.x, item.y), 0.5)
    assert (item.x, item.y) == (pytest.approx(3.0), pytest.approx(4.0))
    assert item.scale[0] == pytest.approx(0.5)


def test_drag_scale_recomputes_from_start_each_step() -> None:
    item = _item(build_card("hero", 1, "u"))
    start = snapshot(item)
    for factor in (1.5, 3.0, 1.2):
        drag_scale(item, start, (0.0, 0.0), factor)
    assert item.scale[0] == pytest.approx(1.2)


@pytest.mark.parametrize(
    ("px", "py", "expected"), [(0, -1, 0.0), (1, 0, 90.0), (0, 1, 180.0), (-1, 0, 270.0)]
)
def test_pointer_angle_is_clockwise_from_up(px: float, py: float, expected: float) -> None:
    assert pointer_angle(0, 0, px, py) == pytest.approx(expected)


def test_drag_rotate_snaps_unless_free() -> None:
    item = _item(build_card("hero", 1, "u"))
    start = snapshot(item)
    drag_rotate(item, start, 0.0, 37.0)
    assert item.rotation == pytest.approx(30.0)
    drag_rotate(item, start, 0.0, 37.0, snap=False)
    assert item.rotation == pytest.approx(37.0)


def test_set_rotation_free_wraps() -> None:
    item = _item(build_card("hero", 1, "u"))
    set_rotation(item, -10.0, snap=False)
    assert item.rotation == pytest.approx(350.0)
