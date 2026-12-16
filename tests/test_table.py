from pathlib import Path

import pytest

from tts_manager.builder import build_card, build_deck, build_tile, build_token
from tts_manager.image_cache import ImageCache, tts_cache_name
from tts_manager.table import (
    BASE_SIZES,
    ImageRef,
    ItemKind,
    apply_image_aspect,
    is_face_down,
    layout_from_save,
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


def test_apply_image_aspect_keeps_depth_and_scale() -> None:
    tile = _place(build_tile("board", "https://x/a.png"), scaleX=2.0, scaleZ=2.0)
    item = layout_from_save(_save(tile)).items[0]
    apply_image_aspect(item, 1.5)
    base_d = BASE_SIZES[ItemKind.TILE][1]
    assert item.depth == pytest.approx(base_d * 2.0)
    assert item.width == pytest.approx(base_d * 1.5 * 2.0)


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
