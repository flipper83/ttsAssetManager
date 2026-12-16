import pytest

from tts_manager.guides import AlignGuide, Box, SpacingMark, snap_box

TH = 0.2  # snapping threshold in table units


def _box(x: float, y: float, w: float = 2.0, h: float = 2.0) -> Box:
    """Box with its top-left corner at (x, y)."""
    return Box(x, y, x + w, y + h)


def test_no_snap_when_nothing_is_close() -> None:
    res = snap_box(_box(0.37, 0.41), [_box(10, 10)], TH)
    assert (res.dx, res.dy) == (0.0, 0.0)
    assert res.guides == [] and res.spacings == []


def test_left_edges_align() -> None:
    res = snap_box(_box(5.1, 0), [_box(5.0, 10)], TH)
    assert res.dx == pytest.approx(-0.1)
    assert AlignGuide(True, 5.0, 0.0, 12.0) in res.guides


def test_centres_align_vertically_and_horizontally() -> None:
    res = snap_box(_box(0.05, 7.88), [_box(0, 0, 2, 2), _box(10, 8, 2, 4)], TH)
    assert res.dx == pytest.approx(-0.05)  # left/centre/right with the first box
    assert res.dy == pytest.approx(0.12)  # top with the second box (y=8)
    assert any(not g.vertical and g.pos == pytest.approx(8.0) for g in res.guides)


def test_closest_target_wins() -> None:
    res = snap_box(_box(3.0, 0), [_box(3.15, 10), _box(2.95, 20)], TH)
    assert res.dx == pytest.approx(-0.05)


def test_all_coincident_alignments_are_reported() -> None:
    # Same width as the targets: left, centre and right all line up at once.
    res = snap_box(_box(4.1, 0), [_box(4, 5)], TH)
    assert sorted(g.pos for g in res.guides if g.vertical) == pytest.approx([4.0, 5.0, 6.0])


def test_grid_snap_when_no_object_is_close() -> None:
    res = snap_box(_box(0.93, 3.02), [], TH, grid_step=1.0)
    assert res.dx == pytest.approx(0.07)
    assert res.dy == pytest.approx(-0.02)
    assert all(g.grid for g in res.guides)


def test_objects_beat_grid_on_ties() -> None:
    # The object's right edge and a grid line are both at x=1.0: the object guide is shown.
    res = snap_box(_box(1.05, 0), [_box(-1.0, 10)], TH, grid_step=1.0)
    assert res.dx == pytest.approx(-0.05)
    assert res.guides and not res.guides[0].grid


def test_threshold_is_respected() -> None:
    res = snap_box(_box(5.3, 0), [_box(5.0, 10)], TH)
    assert res.dx == 0.0


def test_equal_spacing_repeats_gap_on_the_right() -> None:
    # a [0,2], b [3,5] -> gap 1; moving dropped near x=6 snaps so that gap b->moving is 1.
    a, b = _box(0, 0), _box(3, 0)
    res = snap_box(_box(6.12, 0.5, 2, 2), [a, b], TH)
    assert res.dx == pytest.approx(-0.12)
    assert SpacingMark(True, 2.0, 3.0, pytest.approx(1.5)) in res.spacings
    assert SpacingMark(True, 5.0, 6.0, pytest.approx(1.5)) in res.spacings


def test_equal_spacing_repeats_gap_on_the_left() -> None:
    b, c = _box(10, 0), _box(13, 0)  # gap 1 between them
    res = snap_box(_box(6.9, 0.3), [b, c], TH)  # target right edge 9 -> left 7
    assert res.dx == pytest.approx(0.1)
    assert len(res.spacings) == 2


def test_equal_spacing_centres_between_neighbours() -> None:
    left, right = _box(0, 0), _box(10, 0)  # free space [2, 10], moving width 2 -> left at 5
    res = snap_box(_box(5.15, 0.4), [left, right], TH)
    assert res.dx == pytest.approx(-0.15)
    gaps = sorted(s.b - s.a for s in res.spacings)
    assert gaps == pytest.approx([3.0, 3.0])


def test_equal_spacing_only_considers_the_same_row() -> None:
    a, b = _box(0, 20), _box(3, 20)  # far below the moving box: not neighbours
    res = snap_box(_box(6.12, 0), [a, b], TH)
    assert res.spacings == []


def test_vertical_equal_spacing() -> None:
    a, b = _box(0, 0), _box(0, 3)  # gap 1 along y
    res = snap_box(_box(0.5, 6.1, 2, 2), [a, b], TH)
    assert res.dy == pytest.approx(-0.1)
    assert all(not s.horizontal for s in res.spacings) and len(res.spacings) == 2


def test_box_union_and_translate() -> None:
    u = _box(0, 0).union(_box(5, 5))
    assert u == Box(0, 0, 7, 7)
    assert u.translated(1, -1) == Box(1, -1, 8, 6)
