"""Smart alignment guides for the table editor (pure logic, no Qt).

While a box is dragged, ``snap_box`` looks for a small correction that makes one of
its edges or its centre line up with:

- an edge or the centre of another object (Keynote-style alignment guides),
- an object-to-object gap repeated next to it (equal spacing), or
- a line of the background grid.

Everything is in table units (screen space of ``table.py``: x = posX, y = -posZ).
The X and Y axes are solved independently; the Y axis reuses the X logic on
transposed boxes.
"""

from dataclasses import dataclass, field

# Grid candidates lose ties against objects: aligning to a neighbour is usually the intent.
_GRID_PENALTY = 0.25  # fraction of the threshold
_MATCH_EPS = 1e-6


@dataclass(frozen=True)
class Box:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def cx(self) -> float:
        return (self.left + self.right) / 2

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def width(self) -> float:
        return self.right - self.left

    def translated(self, dx: float, dy: float) -> "Box":
        return Box(self.left + dx, self.top + dy, self.right + dx, self.bottom + dy)

    def union(self, other: "Box") -> "Box":
        return Box(
            min(self.left, other.left),
            min(self.top, other.top),
            max(self.right, other.right),
            max(self.bottom, other.bottom),
        )

    def _transposed(self) -> "Box":
        return Box(self.top, self.left, self.bottom, self.right)


@dataclass(frozen=True)
class AlignGuide:
    """A guide line. vertical=True: the line x = pos, drawn from start to end along y."""

    vertical: bool
    pos: float
    start: float
    end: float
    grid: bool = False


@dataclass(frozen=True)
class SpacingMark:
    """An equal gap. horizontal=True: the gap spans x in [a, b], drawn at y = at."""

    horizontal: bool
    a: float
    b: float
    at: float


@dataclass
class SnapResult:
    dx: float = 0.0
    dy: float = 0.0
    guides: list[AlignGuide] = field(default_factory=list)
    spacings: list[SpacingMark] = field(default_factory=list)


def snap_box(
    moving: Box, others: list[Box], threshold: float, grid_step: float | None = None
) -> SnapResult:
    """Correction (dx, dy) to snap moving, plus the guides to draw once it is applied."""
    dx, guides_x, spacing_x = _snap_axis(moving, others, threshold, grid_step)
    t_dy, t_guides, t_spacing = _snap_axis(
        moving._transposed(), [o._transposed() for o in others], threshold, grid_step
    )
    return SnapResult(
        dx=dx,
        dy=t_dy,
        guides=guides_x + [_transpose_guide(g) for g in t_guides],
        spacings=spacing_x + [_transpose_spacing(s) for s in t_spacing],
    )


# ----------------------------------------------------------------------
# One axis (X); Y is solved on transposed boxes
# ----------------------------------------------------------------------


@dataclass
class _Candidate:
    score: float
    offset: float
    spacings: list[SpacingMark] = field(default_factory=list)


def _lines(box: Box) -> tuple[float, float, float]:
    return box.left, box.cx, box.right


def _snap_axis(
    moving: Box, others: list[Box], threshold: float, grid_step: float | None
) -> tuple[float, list[AlignGuide], list[SpacingMark]]:
    best: _Candidate | None = None

    def consider(candidate: _Candidate) -> None:
        nonlocal best
        if abs(candidate.offset) <= threshold and (best is None or candidate.score < best.score):
            best = candidate

    for other in others:
        for target in _lines(other):
            for line in _lines(moving):
                offset = target - line
                consider(_Candidate(abs(offset), offset))

    if grid_step:
        for line in _lines(moving):
            offset = round(line / grid_step) * grid_step - line
            consider(_Candidate(abs(offset) + _GRID_PENALTY * threshold, offset))

    for candidate in _spacing_candidates(moving, others, threshold):
        consider(candidate)

    if best is None:
        return 0.0, [], []
    snapped = moving.translated(best.offset, 0.0)
    return best.offset, _guides_for(snapped, others, grid_step), best.spacings


def _guides_for(box: Box, others: list[Box], grid_step: float | None) -> list[AlignGuide]:
    """Every alignment the snapped box now has, merged per line position."""
    spans: dict[float, tuple[float, float]] = {}
    for other in others:
        for target in _lines(other):
            if any(abs(target - line) < _MATCH_EPS for line in _lines(box)):
                key = round(target, 6)
                lo, hi = spans.get(key, (box.top, box.bottom))
                spans[key] = (min(lo, other.top, box.top), max(hi, other.bottom, box.bottom))
    guides = [AlignGuide(True, pos, lo, hi) for pos, (lo, hi) in sorted(spans.items())]
    if grid_step and not guides:
        for line in _lines(box):
            if abs(round(line / grid_step) * grid_step - line) < _MATCH_EPS:
                guides.append(AlignGuide(True, line, box.top, box.bottom, grid=True))
    return guides


def _row(moving: Box, others: list[Box]) -> list[Box]:
    """Objects sharing some vertical extent with moving: its neighbours along X."""
    return [o for o in others if o.top < moving.bottom and moving.top < o.bottom]


def _spacing_candidates(moving: Box, others: list[Box], threshold: float) -> list[_Candidate]:
    row = _row(moving, others)
    at = moving.cy
    lefts = sorted((o for o in row if o.right <= moving.cx), key=lambda o: o.right)
    rights = sorted((o for o in row if o.left >= moving.cx), key=lambda o: o.left)
    left = lefts[-1] if lefts else None
    right = rights[0] if rights else None
    out: list[_Candidate] = []

    if left is not None:
        # Repeat the gap between left and its own left neighbour.
        before = [o for o in row if o is not left and o.right <= left.left + _MATCH_EPS]
        if before:
            prev = max(before, key=lambda o: o.right)
            gap = left.left - prev.right
            if gap > 0:
                target = left.right + gap
                out.append(
                    _Candidate(
                        abs(target - moving.left),
                        target - moving.left,
                        [
                            SpacingMark(True, prev.right, left.left, at),
                            SpacingMark(True, left.right, target, at),
                        ],
                    )
                )
    if right is not None:
        after = [o for o in row if o is not right and o.left >= right.right - _MATCH_EPS]
        if after:
            nxt = min(after, key=lambda o: o.left)
            gap = nxt.left - right.right
            if gap > 0:
                target = right.left - gap
                out.append(
                    _Candidate(
                        abs(target - moving.right),
                        target - moving.right,
                        [
                            SpacingMark(True, target, right.left, at),
                            SpacingMark(True, right.right, nxt.left, at),
                        ],
                    )
                )
    if left is not None and right is not None:
        # Centre between both neighbours.
        target_left = (left.right + right.left - moving.width) / 2
        if target_left > left.right:
            out.append(
                _Candidate(
                    abs(target_left - moving.left),
                    target_left - moving.left,
                    [
                        SpacingMark(True, left.right, target_left, at),
                        SpacingMark(True, target_left + moving.width, right.left, at),
                    ],
                )
            )
    return out


def _transpose_guide(g: AlignGuide) -> AlignGuide:
    return AlignGuide(not g.vertical, g.pos, g.start, g.end, g.grid)


def _transpose_spacing(s: SpacingMark) -> SpacingMark:
    return SpacingMark(not s.horizontal, s.a, s.b, s.at)
