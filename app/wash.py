"""The film wash — thumbnails without image assets.

``theme`` §6 specifies it and this paints it.  Every poster, tile and hero is
generated the same way from one integer, so the project keeps its zero-asset
rule and item *n* is recognisable as the same title wherever it appears.

Three layers, in order:

    1  a two-stop linear gradient at ``WASH_ANGLE``
    2  one flat-polygon motif at low opacity
    3  a bottom-weighted vignette

The motifs are all straight-edged on purpose.  A wash gets clipped into a
rectangle here, but into a diamond for the resume hero and a triangle for the
Top 4 block, and a straight-edged motif survives all three without looking
broken.  That is the only reason the §4 shape rule is affordable at all — so
if a motif is ever added, it does not get a curve.

The caller sets any clip it wants before calling; this module only fills the
rectangle it is handed.
"""

import math

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPolygonF

from . import theme

# Motif ink.  White at low alpha rather than a palette colour: the motif has to
# read on all eight hues without any of them being special-cased, and §2 has no
# role for "a lightening of whatever is underneath".
_MOTIF_ALPHA = 0.085

# The vignette is a CSS inset shadow in §6 (0 -20px 32px -18px).  A negative
# y-offset on an inset shadow darkens the BOTTOM edge, so the QPainter form is
# a vertical gradient that is clear over the top half and reaches the shadow's
# own alpha at the bottom.
_VIGNETTE_START = 0.46
_VIGNETTE_ALPHA = 0.75


def _hsl(hue, sat_pct, light_pct):
    c = QColor()
    c.setHslF((hue % 360) / 360.0, sat_pct / 100.0, light_pct / 100.0)
    return c


def _gradient(rect: QRectF, hue: float) -> QLinearGradient:
    """The §6 two-stop gradient, angled the way CSS measures angles.

    ``WASH_ANGLE`` is a CSS ``linear-gradient`` angle: degrees clockwise from
    "toward the top".  Qt wants two points, so the direction is turned into a
    unit vector and the line is drawn through the centre, long enough that both
    stops land outside the box on the correct sides.
    """
    t = math.radians(theme.WASH_ANGLE)
    dx, dy = math.sin(t), -math.cos(t)      # screen coords: +y is down
    length = abs(rect.width() * dx) + abs(rect.height() * dy)
    c = rect.center()
    g = QLinearGradient(
        QPointF(c.x() - dx * length / 2, c.y() - dy * length / 2),
        QPointF(c.x() + dx * length / 2, c.y() + dy * length / 2),
    )
    g.setColorAt(0.0, _hsl(hue, theme.WASH_SAT[0], theme.WASH_LIGHT[0]))
    g.setColorAt(1.0, _hsl(hue, theme.WASH_SAT[1], theme.WASH_LIGHT[1]))
    return g


# --------------------------------------------------------------------- motifs
# Each returns a list of polygons in unit coordinates — (0,0) top-left of the
# thumbnail, (1,1) bottom-right — so one table serves every size the wash is
# ever drawn at.

def _peak():
    return [[(0.14, 0.98), (0.50, 0.22), (0.86, 0.98)]]


def _horizon():
    return [[(0.0, 0.64), (1.0, 0.46), (1.0, 1.0), (0.0, 1.0)]]


def _rake():
    bars = []
    for i in range(4):
        x = 0.08 + i * 0.24
        bars.append([(x, 1.0), (x + 0.30, 0.0), (x + 0.42, 0.0), (x + 0.12, 1.0)])
    return bars


def _levels():
    return [
        [(0.10, 0.86), (0.90, 0.86), (0.90, 1.0), (0.10, 1.0)],
        [(0.22, 0.68), (0.78, 0.68), (0.78, 0.80), (0.22, 0.80)],
        [(0.34, 0.50), (0.66, 0.50), (0.66, 0.62), (0.34, 0.62)],
    ]


def _chevrons():
    out = []
    for i in range(2):
        y = 0.30 + i * 0.26
        out.append([(0.16, y), (0.50, y + 0.28), (0.84, y),
                    (0.84, y + 0.12), (0.50, y + 0.40), (0.16, y + 0.12)])
    return out


def _cross():
    return [
        [(0.06, 0.16), (0.20, 0.06), (0.94, 0.84), (0.80, 0.94)],
        [(0.80, 0.06), (0.94, 0.16), (0.20, 0.94), (0.06, 0.84)],
    ]


def _steps():
    pts = [(0.06, 1.0)]
    for i in range(4):
        x = 0.06 + i * 0.22
        y = 1.0 - i * 0.22
        pts += [(x, y), (x + 0.22, y), (x + 0.22, y - 0.22)]
    pts.append((1.0, 1.0))
    return [pts]


def _fan():
    out = []
    for i in range(4):
        a0 = math.radians(8 + i * 22)
        a1 = math.radians(20 + i * 22)
        out.append([(0.0, 1.0),
                    (math.cos(a0) * 1.4, 1.0 - math.sin(a0) * 1.4),
                    (math.cos(a1) * 1.4, 1.0 - math.sin(a1) * 1.4)])
    return out


# Keyed by name so the table cannot silently drift out of step with §6's
# WASH_MOTIFS tuple — a missing key raises at import instead of painting blank.
_MOTIFS = {
    "peak": _peak, "horizon": _horizon, "rake": _rake, "levels": _levels,
    "chevrons": _chevrons, "cross": _cross, "steps": _steps, "fan": _fan,
}
assert set(_MOTIFS) == set(theme.WASH_MOTIFS)


# ---------------------------------------------------------------------- paint

def wash_hue(index: int) -> float:
    """The hue item ``index`` always resolves to."""
    return theme.WASH_HUES[index % len(theme.WASH_HUES)] + theme.WASH_HUE_OFFSET


def paint_wash(p, rect: QRectF, index: int, vignette: bool = True) -> None:
    """Fill ``rect`` with item ``index``'s wash.

    ``index`` is the only input, which is what makes a title look the same in
    a rail, in the hero and in the Top 4 block without anything being stored.
    """
    rect = QRectF(rect)
    n = index % len(theme.WASH_HUES)

    p.save()
    p.setPen(Qt.NoPen)

    # 1 — gradient
    p.setBrush(_gradient(rect, wash_hue(index)))
    p.drawRect(rect)

    # 2 — motif.  Clipped to the rect because several motifs deliberately run
    # off the edge — a motif that fits inside the frame reads as a logo.
    p.setBrush(QColor(255, 255, 255, round(_MOTIF_ALPHA * 255)))
    p.setClipRect(rect, Qt.IntersectClip)
    for poly in _MOTIFS[theme.WASH_MOTIFS[n]]():
        p.drawPolygon(QPolygonF([
            QPointF(rect.x() + ux * rect.width(), rect.y() + uy * rect.height())
            for ux, uy in poly
        ]))

    # 3 — vignette
    if vignette:
        v = QLinearGradient(rect.topLeft(), QPointF(rect.x(), rect.bottom()))
        v.setColorAt(0.0, QColor(0, 0, 0, 0))
        v.setColorAt(_VIGNETTE_START, QColor(0, 0, 0, 0))
        v.setColorAt(1.0, QColor(0, 0, 0, round(_VIGNETTE_ALPHA * 255)))
        p.setBrush(v)
        p.drawRect(rect)

    p.restore()
