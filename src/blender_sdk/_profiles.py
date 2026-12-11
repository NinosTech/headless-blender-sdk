"""Topology checks for the model's small planar profiles."""

from collections.abc import Sequence

Point = tuple[float, float]


def _turn(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_edge(a: Point, b: Point, p: Point) -> bool:
    return _turn(a, b, p) == 0 and all(
        min(lo, hi) <= x <= max(lo, hi) for lo, hi, x in zip(a, b, p)
    )


def check_polygon(points: Sequence[Point]) -> None:
    """Reject zero area, backtracking, touching and crossing edges."""
    if len(points) < 3 or len(set(points)) != len(points):
        raise ValueError("profile needs at least three distinct points without repeats")
    edges = list(zip(points, (*points[1:], points[0])))
    area = sum(a[0] * b[1] - a[1] * b[0] for a, b in edges)
    if area == 0:
        raise ValueError("profile encloses no area")
    for i, (a, b) in enumerate(edges):
        prev = edges[i - 1][0]
        if _on_edge(prev, a, b) or _on_edge(a, b, prev):
            raise ValueError(f"profile reverses at point {i}")
        for j in range(i + 2, len(edges)):
            if not i and j == len(edges) - 1:
                continue
            c, d = edges[j]
            if (
                _turn(a, b, c) * _turn(a, b, d) < 0
                and _turn(c, d, a) * _turn(c, d, b) < 0
            ) or (
                _on_edge(a, b, c)
                or _on_edge(a, b, d)
                or _on_edge(c, d, a)
                or _on_edge(c, d, b)
            ):
                raise ValueError(f"profile edges {i} and {j} intersect")
