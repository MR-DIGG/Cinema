"""Small reusable custom-painted controls.

Everything is drawn with QPainter rather than loaded from an icon file,
so the app ships as pure source with no asset folder to keep in sync.

Three things live here that are not controls, because every control needs
them and there is nowhere better: ``font_for`` turns a §5 ``TypeRole`` into a
``QFont``, ``draw_text`` paints one, and the
``diamond``/``hexagon``/``hexagon_v``/``panel``/``triangle`` helpers return the
§4 shape family as polygons.

``FacetButton`` is the base every custom control now sits on.  It exists for
one reason worth stating: ``QAbstractButton`` activates on Space but ignores
Return, so before this class the settings button could be focused and not pressed
from the keyboard.  Fixing that per-control would have meant fixing it eight
times on this page alone.

``FlyoutMenu`` lives here rather than in ``explore_page.py``, where it was
written, because the Top 4 picker's search field needs the same panel.  That is
``paint_row``'s rule and not a new one: §11.4.3's "two similar files is the
intended cost" protects two independently-deletable child-process packages, and
two panel painters have no such independence — they ship together, are read
together, and duplicating them would buy only the freedom to drift apart by a
pixel.  Its four named subclasses stay with the page whose menus they are
(§16.0).
"""

import math

from PySide6.QtCore import (QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt,
                            Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QPainter,
                           QPainterPath, QPen, QPolygonF, QRegion)
from PySide6.QtWidgets import QAbstractButton, QWidget

from . import theme


# ============================================================== type plumbing

def font_for(role: theme.TypeRole) -> QFont:
    """A ``QFont`` for one §5 role.

    Sizes are set in pixels, not points, because §5's numbers are pixels at
    the 1440 × 900 artboard.  The half-pixel roles (12.5, 11.5, 10.5) round to
    the nearest whole pixel here; nothing lays out against the rendered height,
    only against the theme's own numbers, so the rounding never accumulates.
    """
    f = QFont()
    f.setFamilies(theme.UI_FAMILIES)
    f.setPixelSize(max(1, round(role.px)))
    f.setWeight(QFont.Weight(role.weight))
    if role.tracking:
        f.setLetterSpacing(QFont.AbsoluteSpacing, role.tracking)
    return f


def text_width(text: str, role: theme.TypeRole) -> float:
    if role.upper:
        text = text.upper()
    return QFontMetricsF(font_for(role)).horizontalAdvance(text)


def draw_text(p: QPainter, rect: QRectF, text: str, role: theme.TypeRole,
              color: str, align=Qt.AlignLeft | Qt.AlignVCenter,
              elide: bool = False) -> None:
    """Paint one string in one role.

    Two details this centralises.  Uppercase is applied here rather than being
    stored uppercased, per §5.  And Qt's ``AbsoluteSpacing`` adds the tracking
    after the *last* character too, so the **advance is one step wider than the
    ink** — and Qt centres the advance.  The ink therefore lands half a step to
    the **left** of true centre, and the rect is shifted **right** to put it
    back.

    That sign was wrong from the day this function was written, and the
    docstring stated the error rather than the behaviour: it said the string
    centred half a step right and shifted the rect left, which moved the ink a
    *full* step off instead of none.  Measured before and after, on a rect
    centred at 100 with ``T_MICRO``'s 2.6 px: ink centre 97.5 → **100.0**.  It
    was worth about three pixels under a 60 px diamond, and it is half the
    reason "MOVIES" was clipping (§8.6).
    """
    if role.upper:
        text = text.upper()
    f = font_for(role)
    fm = QFontMetricsF(f)
    if elide:
        text = fm.elidedText(text, Qt.ElideRight, rect.width())
    if align & Qt.AlignHCenter and role.tracking:
        rect = QRectF(rect).adjusted(role.tracking / 2.0, 0, role.tracking / 2.0, 0)
    p.setFont(f)
    p.setPen(QPen(QColor(color)))
    p.drawText(rect, int(align), text)


def paint_row(p: QPainter, rect: QRectF, label: str, hot: bool,
              pad: float = 0.0, role: theme.TypeRole = None,
              ink: str = None) -> None:
    """The ground under one list row: the hover fill and the label.

    Shared by ``SettingsRow`` and ``FlyoutMenu``, which want the same thing
    underneath — ``SET_ROW_H`` height, the ``SURFACE_CONTROL_HOVER`` fill,
    a ``T_BUTTON`` label on its baseline — and differ only in what sits at
    the right edge and whether a ``panel()`` is drawn behind the stack.

    ``LAYOUT.md`` §11.4.3's "two similar files is the intended cost" does not
    reach here, and the difference is worth stating: that paragraph protects
    two child-process packages that must stay independently deletable.  Two
    row painters have no such independence — they ship together and are read
    together — so the only thing duplicating them would buy is the freedom
    for the settings rows and the Explore flyouts to drift apart by a pixel.
    That is the bug ``theme.py`` exists to prevent, one layer up.

    The caller draws its own hairlines: only the container knows which rows
    are adjacent, and a row that drew its own would double them.
    """
    role = role or theme.T_BUTTON
    if hot:
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER)))
        p.drawRect(rect)
    colour = ink or (theme.TEXT_PRIMARY if hot else theme.TEXT_SECONDARY)
    draw_text(p, QRectF(rect).adjusted(pad, 0, -pad, 0), label, role, colour,
              Qt.AlignLeft | Qt.AlignVCenter)


def paint_progress(p: QPainter, x: float, y: float, length: float,
                   fraction: float, marker: bool = True) -> None:
    """A hairline with a triangular marker — §4's other deliberate non-bug.

    Not a rounded bar: a bar is a rectangle, and the tile thumbnail spends the
    one rectangle the design allows.  The marker is a triangle pointing down at
    the head, sitting *on* the rule rather than straddling it, so the rule stays
    a single unbroken line.

    Lifted out of ``ResumeBlock`` when Manage Data needed the same idiom for a
    running data job.  Same reasoning as ``paint_row``: two painters of one
    picture buy nothing but the freedom to drift, and this one is §4's whole
    answer to "how does this app show progress".

    ``marker=False`` draws the track alone, for a job whose total is not known
    yet.  There is no indeterminate idiom in the design and this deliberately
    does not invent one — a barber's pole would be the second animation in the
    app and would imply a completion the child cannot promise.

    Occupies ``theme.PROGRESS_ROW_H`` from ``y``.  The caller writes whatever
    text follows; the home page's is a duration and Manage Data's is a count,
    and neither belongs in here.
    """
    rule_y = y + theme.PROGRESS_MARKER + theme.PROGRESS_W / 2.0
    p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.PROGRESS_W))
    p.drawLine(QPointF(x, rule_y), QPointF(x + length, rule_y))
    if not marker:
        return

    head = x + length * max(0.0, min(1.0, fraction))
    p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.PROGRESS_W))
    p.drawLine(QPointF(x, rule_y), QPointF(head, rule_y))

    m = theme.PROGRESS_MARKER
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(theme.ACCENT_BASE))
    p.drawPolygon(triangle(head, y + m / 2.0, m, m, "down"))


# ================================================================== §4 shapes

def diamond(rect: QRectF, inset: float = 0.0) -> QPolygonF:
    """Square on its point, pulled ``inset`` px toward the centre along the axes.

    Insetting the vertices shrinks the diamond by slightly more than ``inset``
    measured perpendicular to its edges.  At the 1–5 px insets used here that
    difference is invisible and the arithmetic stays readable.
    """
    r = QRectF(rect).adjusted(inset, inset, -inset, -inset)
    return QPolygonF([
        QPointF(r.center().x(), r.top()),
        QPointF(r.right(), r.center().y()),
        QPointF(r.center().x(), r.bottom()),
        QPointF(r.left(), r.center().y()),
    ])


def hexagon(rect: QRectF, notch: float = theme.HEX_NOTCH,
            inset: float = 0.0) -> QPolygonF:
    """The elongated hexagon: a rectangle whose two ends come to a point."""
    r = QRectF(rect).adjusted(inset, inset, -inset, -inset)
    my = r.center().y()
    return QPolygonF([
        QPointF(r.left(), my),
        QPointF(r.left() + notch, r.top()),
        QPointF(r.right() - notch, r.top()),
        QPointF(r.right(), my),
        QPointF(r.right() - notch, r.bottom()),
        QPointF(r.left() + notch, r.bottom()),
    ])


def hexagon_v(rect: QRectF, notch: float = theme.HEX_NOTCH) -> QPolygonF:
    """The same hexagon stood on end: its two points are top and bottom.

    A separate function rather than an orientation argument on ``hexagon``,
    because every one of that function's callers wants the horizontal form and
    a defaulted flag on a shape primitive is a thing to get wrong silently.
    The two are otherwise the same shape and share ``HEX_NOTCH``, which is what
    keeps a page tab and a header pill reading as one object turned.

    **No ``inset`` argument**, and that is the one place the two differ.  Its
    only caller is ``PageTab``, whose shape is cut off by the top of the frame
    and which therefore has to inset three edges and hold the fourth — see
    ``PageTab.shape_rect``.  A symmetric ``inset`` here would have exactly one
    user and that user would be wrong to call it.
    """
    r = QRectF(rect)
    mx = r.center().x()
    return QPolygonF([
        QPointF(mx, r.top()),
        QPointF(r.right(), r.top() + notch),
        QPointF(r.right(), r.bottom() - notch),
        QPointF(mx, r.bottom()),
        QPointF(r.left(), r.bottom() - notch),
        QPointF(r.left(), r.top() + notch),
    ])


def panel(rect: QRectF, chamfer: float = theme.MENU_CHAMFER,
          inset: float = 0.0) -> QPolygonF:
    """A flyout panel: top-left and bottom-right corners cut at 45°.

    §4 names no shape for a flyout — a panel has to hold rows of text, which
    neither a diamond nor a hexagon can do without wasting most of its width.
    Chamfering one pair of opposite corners is the diamond's own angle applied
    to a rectangle, which keeps it in the family without pretending to be one
    of the three.  Defined once here so Hide, Filter, the TV subcategories and
    the highlight band cannot drift apart.
    """
    r = QRectF(rect).adjusted(inset, inset, -inset, -inset)
    c = chamfer
    return QPolygonF([
        QPointF(r.left() + c, r.top()),
        QPointF(r.right(), r.top()),
        QPointF(r.right(), r.bottom() - c),
        QPointF(r.right() - c, r.bottom()),
        QPointF(r.left(), r.bottom()),
        QPointF(r.left(), r.top() + c),
    ])


def sheets(rect: QRectF) -> tuple:
    """The "opens a window" mark: two offset, chamfered sheets.

    ``HomeButton`` already draws two offset hexagon sheets and they already
    mean *a page behind a page*; this is that idea at row scale, chamfered
    like ``panel()`` rather than hexagonal, because what opens here is a
    window and a window is a panel in this design.

    Returns (back, front) so the caller can stroke the back and fill the
    front — the occlusion is what makes two shapes read as one object.
    """
    w, h = theme.SET_SHEET
    dx, dy = theme.SET_SHEET_STEP
    c = theme.SET_SHEET_CHAMFER
    x, y = rect.left(), rect.top()
    back = panel(QRectF(x + dx, y, w, h), c)
    front = panel(QRectF(x, y + dy, w, h), c)
    return back, front


def triangle(cx: float, cy: float, w: float, h: float, direction: str) -> QPolygonF:
    """An isoceles triangle centred on ``(cx, cy)``, pointing four ways."""
    hw, hh = w / 2.0, h / 2.0
    if direction == "up":
        pts = [(0, -hh), (hw, hh), (-hw, hh)]
    elif direction == "down":
        pts = [(0, hh), (hw, -hh), (-hw, -hh)]
    elif direction == "left":
        pts = [(-hw, 0), (hw, -hh), (hw, hh)]
    else:
        pts = [(hw, 0), (-hw, -hh), (-hw, hh)]
    return QPolygonF([QPointF(cx + x, cy + y) for x, y in pts])


def shape_region(bounds: QRect, shapes) -> QRegion:
    """Every pixel of ``bounds`` that one of the convex ``shapes`` touches.

    The clickable half of a drawn shape, for ``setMask``.  Rounded outward to
    whole pixels, row by row, and not left to ``QRegion(QPolygon)``: a mask
    clips painting as well as the mouse, and Qt's own rounding would shave the
    antialiased edge off two sides of every diamond.
    """
    region = QRegion()
    for shape in shapes:
        pts = [(pt.x(), pt.y()) for pt in shape]
        edges = list(zip(pts, pts[1:] + pts[:1]))
        box = shape.boundingRect()
        for y in range(max(bounds.top(), math.floor(box.top())),
                       min(bounds.bottom() + 1, math.ceil(box.bottom()))):
            xs = [px for px, py in pts if y <= py <= y + 1]
            for (x1, y1), (x2, y2) in edges:
                for cut in (y, y + 1):
                    if min(y1, y2) < cut < max(y1, y2):
                        xs.append(x1 + (x2 - x1) * (cut - y1) / (y2 - y1))
            left, right = math.floor(min(xs)), math.ceil(max(xs))
            if right > left:
                region += QRect(left, y, right - left, 1)
    return region & QRegion(bounds)


# ============================================================ the button base

class FacetButton(QAbstractButton):
    """Shared behaviour for every custom-painted control on the page.

    Subclasses implement ``paint_body``.  What they get for free: repaint on
    hover, the pointing-hand cursor, strong focus, and Return/Enter activation
    — which ``QAbstractButton`` does not provide and which was a real defect
    while settings was the only control in the app.

    **A button exists only where it is drawn.**  ``click_shapes`` names the
    drawn outline and the widget is masked to it, so outside the outline there
    is no hover, no hand cursor, no focus and no press: the pointer is simply
    over whatever lies behind.  Overriding ``hitButton`` alone is not enough.
    It stops the *press*, but Qt still hovers and focuses the whole rectangle,
    which lit a button up from beside it without pressing it (Ian,
    2026-12-25).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    # ------------------------------------------------------------ the outline
    def click_shapes(self):
        """The convex polygons this control is drawn as, in local coordinates,
        or ``None`` for a row or a text action, which is its whole rectangle.

        A mask clips painting too, so everything drawn has to fall inside."""
        return None

    def click_region(self) -> QRegion:
        shapes = self.click_shapes()
        if shapes is None:
            return QRegion(self.rect())
        return shape_region(self.rect(), shapes)

    def fit_to_shape(self):
        """Mask the widget to its outline.  Called on every resize; a subclass
        whose outline changes without one calls it itself."""
        if self.click_shapes() is not None:
            self.setMask(self.click_region())

    def hitButton(self, pos):
        pt = QPointF(pos)
        return self.click_region().contains(
            QPoint(math.floor(pt.x()), math.floor(pt.y())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_to_shape()

    # ------------------------------------------------------------- state read
    @property
    def hot(self) -> bool:
        """Hover *or* focus — §2 defines them as the same treatment."""
        return self.underMouse() or self.hasFocus()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.update()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        # The fix.  QAbstractButton maps Space to click and drops Return, so
        # every custom control in the app was keyboard-focusable and then
        # keyboard-dead for the most obvious key to press.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        self.paint_body(p)
        p.end()

    def paint_body(self, p: QPainter) -> None:      # pragma: no cover - abstract
        raise NotImplementedError

    def surface_pen(self) -> QPen:
        return QPen(
            QColor(theme.ACCENT_BASE) if self.hot
            else QColor(*theme.LINE_CONTROL_RGBA),
            theme.BORDER_W,
        )

    def surface_brush(self) -> QBrush:
        return QBrush(QColor(
            theme.SURFACE_CONTROL_HOVER if self.hot else theme.SURFACE_CONTROL
        ))

    def ink(self) -> QColor:
        return QColor(theme.ACCENT_BASE if self.hot else theme.TEXT_SECONDARY)

    def body_inset(self) -> float:
        return theme.BORDER_W / 2 + (theme.PRESSED_INSET if self.isDown() else 0)


# ================================================================= the glyphs
# Header-hexagon glyphs.  §9.11 sizes the hexagons and never says what is
# drawn inside them, so these three are the one invented thing on the page.
# All three are built from the §4 family rather than borrowed from the usual
# icon set: a funnel IS a down triangle, "hide" is a diamond with its lower
# half withheld, and the magnifier's lens is a diamond instead of a circle.
# Any of them can be swapped without touching layout.

def _glyph_filter(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawPolygon(triangle(cx, cy - g * 0.10, g, g * 0.66, "down"))
    p.setPen(QPen(ink, 2))
    p.drawLine(QPointF(cx, cy + g * 0.10), QPointF(cx, cy + g * 0.45))


def _glyph_hide(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    half = g / 2.0
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawPolygon(triangle(cx, cy - half * 0.5, g, half, "up"))
    p.setPen(QPen(ink, 1.5))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(QPolygonF([
        QPointF(cx - half, cy), QPointF(cx, cy + half), QPointF(cx + half, cy),
    ]))


def _glyph_search(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    lens = g * 0.62
    p.setPen(QPen(ink, 1.8))
    p.setBrush(Qt.NoBrush)
    p.drawPolygon(diamond(QRectF(cx - lens / 2 - g * 0.12, cy - lens / 2 - g * 0.12,
                                 lens, lens)))
    p.drawLine(QPointF(cx + g * 0.10, cy + g * 0.10),
               QPointF(cx + g * 0.46, cy + g * 0.46))


def _glyph_play(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    # Nudged right by a twelfth: a right-pointing triangle on its true centre
    # reads as leaning out of whatever contains it.
    p.drawPolygon(triangle(cx + g / 12.0, cy, g * 0.86, g, "right"))


def _glyph_rewind(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """Two left triangles.  Start over is a rewind, not a reload."""
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    w = g * 0.52
    p.drawPolygon(triangle(cx - w * 0.44, cy, w, g * 0.86, "left"))
    p.drawPolygon(triangle(cx + w * 0.52, cy, w, g * 0.86, "left"))


def _glyph_plus(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """The one glyph here that is not from the §4 family, because a plus is a
    plus.  It is two lines, not a shape, which is what keeps it out of the
    rectangle rule."""
    p.setPen(QPen(ink, 1.8, Qt.SolidLine, Qt.FlatCap))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(cx - g / 2, cy), QPointF(cx + g / 2, cy))
    p.drawLine(QPointF(cx, cy - g / 2), QPointF(cx, cy + g / 2))


# ----------------------------------------------------------- player glyphs
# The player band's six (§18.9).  Same discipline as the six above: triangles
# and lines only, no circles and no borrowed icon set, so any one can be
# swapped without touching layout.  The speaker cone is ``play`` turned
# around — a solid left triangle — and everything else is lines.

def _glyph_pause(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """Two bars, as lines — the same reasoning as ``plus``."""
    p.setPen(QPen(ink, 2.4, Qt.SolidLine, Qt.FlatCap))
    p.setBrush(Qt.NoBrush)
    dx = g * 0.20
    p.drawLine(QPointF(cx - dx, cy - g / 2), QPointF(cx - dx, cy + g / 2))
    p.drawLine(QPointF(cx + dx, cy - g / 2), QPointF(cx + dx, cy + g / 2))


def _glyph_volume(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """A cone and two waves.  The cone is a solid left triangle; the waves are
    chevrons rather than arcs, because an arc is a circle on day release."""
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawPolygon(triangle(cx - g * 0.28, cy, g * 0.44, g * 0.72, "left"))
    p.setPen(QPen(ink, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    for i, r in enumerate((0.22, 0.44)):
        path = QPainterPath(QPointF(cx + g * (0.02 + 0.16 * i),
                                    cy - g * r * 0.7))
        path.lineTo(QPointF(cx + g * (0.14 + 0.16 * i), cy))
        path.lineTo(QPointF(cx + g * (0.02 + 0.16 * i), cy + g * r * 0.7))
        p.drawPath(path)


def _glyph_mute(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """The cone with its waves struck out — two crossing lines, not a slash
    through the whole glyph, so the cone stays legible at 17 px."""
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    p.drawPolygon(triangle(cx - g * 0.28, cy, g * 0.44, g * 0.72, "left"))
    p.setPen(QPen(ink, 1.6, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    x0, x1 = cx + g * 0.06, cx + g * 0.44
    p.drawLine(QPointF(x0, cy - g * 0.19), QPointF(x1, cy + g * 0.19))
    p.drawLine(QPointF(x0, cy + g * 0.19), QPointF(x1, cy - g * 0.19))


def _glyph_audio(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """Three level bars of unequal height — a track, not a loudness.  Distinct
    from ``volume`` on purpose: one picks *which* sound, the other how much."""
    p.setPen(QPen(ink, 2.0, Qt.SolidLine, Qt.FlatCap))
    p.setBrush(Qt.NoBrush)
    for dx, h in ((-0.30, 0.5), (0.0, 1.0), (0.30, 0.7)):
        p.drawLine(QPointF(cx + g * dx, cy + g * 0.5),
                   QPointF(cx + g * dx, cy + g * (0.5 - h)))


def _glyph_subtitle(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """Two caption lines, low in the frame the way captions sit — the lower
    one shorter, the way a centred last line is."""
    p.setPen(QPen(ink, 2.0, Qt.SolidLine, Qt.FlatCap))
    p.setBrush(Qt.NoBrush)
    p.drawLine(QPointF(cx - g / 2, cy + g * 0.10),
               QPointF(cx + g / 2, cy + g * 0.10))
    p.drawLine(QPointF(cx - g * 0.28, cy + g * 0.38),
               QPointF(cx + g * 0.28, cy + g * 0.38))


def _glyph_fullscreen(p: QPainter, cx: float, cy: float, g: float,
                      ink: QColor):
    """Four corner brackets.  Eight lines and no rectangle — the frame they
    imply is the video's own, which is the point."""
    p.setPen(QPen(ink, 1.8, Qt.SolidLine, Qt.FlatCap))
    p.setBrush(Qt.NoBrush)
    h, a = g / 2.0, g * 0.30
    for sx in (-1, 1):
        for sy in (-1, 1):
            corner_x, corner_y = cx + sx * h, cy + sy * h
            p.drawLine(QPointF(corner_x, corner_y),
                       QPointF(corner_x - sx * a, corner_y))
            p.drawLine(QPointF(corner_x, corner_y),
                       QPointF(corner_x, corner_y - sy * a))


def _glyph_more(p: QPainter, cx: float, cy: float, g: float, ink: QColor):
    """Three small hexagons in a row — the family's "more" mark (§18.12).

    The usual ellipsis is three dots, and a dot is a circle, which §4 does not
    have; the elongated ``hexagon`` at a 45° notch is the dot the family does
    have, the same way the magnifier's lens is a diamond.  Filled, because at
    a third of ``PLAYER_GLYPH`` an outline is a smudge.  Three and not two so
    it cannot be read as a pause.
    """
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    w, h = g * 0.28, g * 0.24
    for dx in (-0.36, 0.0, 0.36):
        box = QRectF(cx + g * dx - w / 2.0, cy - h / 2.0, w, h)
        p.drawPolygon(hexagon(box, h / 2.0))


# Thirteen.  ``compass`` was Explore's and went when Explore became a tab
# read down its length: a glyph there costs its size plus SP_SM at the head of a
# 140 px shape, and it would have marked one of the pair and not the other.  It
# is deleted rather than parked — an unreferenced glyph is the kind of thing the
# next reader assumes is load-bearing.  Bringing it back is ten lines and a
# table entry, recorded in ``LAYOUT.md`` §6.  The second row is the player
# band's (§18.9); ``back`` is not here because it is ``IconDiamondButton``'s
# ``left`` chevron at ``SHAPE_ENTRY``, not a glyph.  ``more`` is the band's
# thirteenth, the More diamond that took the speed numeral's slot (§18.12).
_GLYPHS = {"filter": _glyph_filter, "hide": _glyph_hide, "search": _glyph_search,
           "play": _glyph_play, "rewind": _glyph_rewind, "plus": _glyph_plus,
           "pause": _glyph_pause, "volume": _glyph_volume, "mute": _glyph_mute,
           "audio": _glyph_audio, "subtitle": _glyph_subtitle,
           "fullscreen": _glyph_fullscreen, "more": _glyph_more}


def draw_glyph(p: QPainter, name: str, cx: float, cy: float,
               g: float, ink: QColor) -> None:
    """Paint one header glyph centred on ``(cx, cy)`` at width ``g``."""
    _GLYPHS[name](p, cx, cy, g, ink)


# ============================================================== the settings

class SettingsButton(FacetButton):
    """Settings button: a diamond carrying a hand-drawn gear glyph.

    Named for what it opens, not for what it draws.  It was ``GearButton``
    while it was a circle with a gear on it; once Facet made it a diamond
    the shape stopped being the identifying feature, and the class was the
    last of four names still saying "gear" -- the attribute, the tokens,
    the tooltip and the accessible name all say "settings".

    Diamond and not a circle: the circle read as generic app chrome, while the
    diamond is the same shape family as the resume hero and the icon buttons,
    which is what makes the screen read as one system.  See ``theme.py`` §8.1
    and ``LAYOUT.md`` §6.
    """

    def __init__(self, parent=None, size: int = theme.SETTINGS_SIZE):
        super().__init__(parent)
        self._d = size
        self.setFixedSize(size, size)
        self.setToolTip("Settings")
        self.setAccessibleName("Settings")

    def sizeHint(self) -> QSize:
        return QSize(self._d, self._d)

    def click_shapes(self):
        return (diamond(QRectF(self.rect())),)

    def paint_body(self, p: QPainter):
        box = QRectF(0, 0, self._d, self._d)
        inset = self.body_inset()

        p.setPen(self.surface_pen())
        p.setBrush(self.surface_brush())
        p.drawPolygon(diamond(box, inset))

        # The design puts the focus hairline *outside* the shape; this widget is
        # sized exactly to the diamond, so there is no room out there and it is
        # drawn just inside the border instead.  Revisit if it ever gets padding.
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 3))

        # Gear glyph.  Sized from SETTINGS_GLYPH, not from the button: a
        # diamond's usable interior is far smaller than a circle's, so glyph
        # geometry can no longer be a fraction of the control.
        g = theme.SETTINGS_GLYPH
        ink = self.ink()
        p.save()
        p.translate(QPointF(self._d / 2.0, self._d / 2.0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(ink))
        tooth_w, tooth_h = g * 0.203, g * 0.250
        for i in range(8):
            p.save()
            p.rotate(i * 45)
            p.drawRoundedRect(QRectF(-tooth_w / 2, -g / 2, tooth_w, tooth_h), 1.5, 1.5)
            p.restore()
        p.setPen(QPen(ink, g * 0.133))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(0, 0), g * 0.242, g * 0.242)
        p.restore()


# ============================================================= the home button

class _HomeScrim(QWidget):
    """The page-coloured falloff under ``HomeButton`` — paint, never a target.

    Its own widget because the button is masked to its diamond and a mask
    clips painting.  The mouse passes straight through it to the tiles.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event):
        from PySide6.QtGui import QRadialGradient
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.width() / 2.0
        c = QPointF(r, r)
        g = QRadialGradient(c, r)
        page = QColor(theme.SURFACE_PAGE)
        # Five stops, not two.  A short ramp leaves a visible disc edge over the
        # rail behind it, which is the collision the scrim exists to prevent.
        for stop, alpha in ((0.0, 255), (0.34, 246), (0.58, 200),
                            (0.78, 96), (1.0, 0)):
            g.setColorAt(stop, QColor(page.red(), page.green(), page.blue(), alpha))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(c, r, r)
        p.end()


class HomeButton(FacetButton):
    """Explore's bottom-right corner action — back to the front page.

    The glyph is two Facet hexagons offset by ``HOME_GLYPH_STEP`` — a stack of
    sheets.  §9.6 and §9.11 fix the shape and the position and say nothing
    about what is inside it, so the choice is made here.  It is built from
    §4's own elongated ``hexagon`` rather than the regular one the mark was
    designed with, so the page gains no new shape.

    Two departures from the header hexagons are deliberate.  The ends are
    notched at half the sheet's height, which puts them on the diamond's own
    45°; ``HEX_NOTCH``'s 20 is sized for a 168 px pill and a notch scaled
    proportionally (~3 px) would leave the rectangle §4 forbids.  And the
    front sheet is *filled* with the body's brush before it is stroked, which
    knocks out the half of the back sheet it covers — without that, the two
    outlines cross and read as one tangled shape rather than a pile.

    It replaced a solid left-pointing triangle.  That glyph was solid because
    the rail end-controls are chevron diamonds and a stroked triangle at this
    size would have read "scroll", not "leave".  The argument does not carry
    over and does not need to: the chevrons are open strokes, and this is the
    only closed doubled outline on the page.

    It also brings its own scrim.  The button floats over the results, so
    without a page-coloured falloff underneath it collides with whatever tile
    happens to be behind it.  The scrim is part of the control, not of the
    page, so the page cannot forget to draw it: ``_HomeScrim`` is a sibling
    this button makes, and ``event`` keeps it directly underneath.
    """

    def __init__(self, parent=None, size: int = theme.SHAPE_ENTRY):
        super().__init__(parent)
        self._d = size
        self._scrim = theme.HOME_SCRIM
        # The widget is the scrim, with the diamond centred inside it.
        self.setFixedSize(self._scrim, self._scrim)
        self.setToolTip("Home")
        self.setAccessibleName("Home")
        self._scrim_under = _HomeScrim(parent) if parent is not None else None
        self._place_scrim()

    def _place_scrim(self):
        under = self._scrim_under
        if under is not None:
            under.setGeometry(self.geometry())
            under.setVisible(not self.isHidden())
            under.stackUnder(self)

    def event(self, event):
        done = super().event(event)
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.ZOrderChange,
                            QEvent.Show, QEvent.ShowToParent,
                            QEvent.HideToParent):
            self._place_scrim()
        return done

    def diamond_rect(self) -> QRectF:
        o = (self._scrim - self._d) / 2.0
        return QRectF(o, o, self._d, self._d)

    def click_shapes(self):
        # Only the diamond; the scrim is decoration and must not swallow
        # clicks on the tiles it sits over.
        return (diamond(self.diamond_rect()),)

    def glyph_sheets(self) -> tuple:
        """The glyph's two sheets as polygons, back first.

        Exposed rather than inlined so the smoke test can assert they still
        clear the diamond; ``paint_body`` is the only other caller.
        """
        gw, gh = theme.HOME_GLYPH
        sx, sy = theme.HOME_GLYPH_STEP
        notch = gh / 2.0
        c = self.diamond_rect().center()
        front = QRectF(c.x() - (gw + sx) / 2.0, c.y() - (gh + sy) / 2.0, gw, gh)
        return hexagon(front.translated(sx, sy), notch), hexagon(front, notch)

    def paint_body(self, p: QPainter):
        box = self.diamond_rect()
        inset = self.body_inset()
        p.setPen(self.surface_pen())
        p.setBrush(self.surface_brush())
        p.drawPolygon(diamond(box, inset))

        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 3))

        back, front = self.glyph_sheets()
        p.setPen(QPen(self.ink(), theme.HOME_GLYPH_W))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(back)
        # Filling the front sheet with the body's own brush before stroking it
        # is what makes the pair read as a stack instead of a tangle.  It uses
        # surface_brush() rather than a literal so the knockout keeps matching
        # the diamond underneath through hover and press.
        p.setBrush(self.surface_brush())
        p.drawPolygon(front)


# ================================================== the header hexagon button

class HexButton(FacetButton):
    """A Facet hexagon carrying a glyph and a label — Filter, Hide, Search.

    Width is fixed by §9.11 rather than measured from the label, so the three
    sit on one rhythm; the glyph-and-label group is centred inside that width.
    §9.11 derives the widths as glyph + SP_SM + label + HEX_PAD_H each end and
    then rounds them, so measuring here would put the content a few pixels off
    the drawn position on any machine whose font metrics differ.

    ``active`` is a persistent accent state, distinct from hover: it is what an
    open flyout shows on the button that opened it.

    ``accent`` is the home page's addition: a **solid** accent hexagon, used by
    Explore and by Resume.  It is not a third state — it is the resting look of
    a primary action, and it changes what hover can do.  A filled control has no
    fill left to lighten, so hover moves its *edge* to ``TEXT_ON_ACCENT``
    instead, and the label and glyph stay white throughout.  `set_active` is
    meaningless on one and is left alone rather than forbidden.

    ``glyph`` may be **None**, which centres the label alone.  Manage Data's
    four buttons take that form: ``Scan``, ``Probe``, ``Match`` and ``Fetch
    Catalogue`` are already verbs, and inventing four glyphs for them would be
    four chances to be arbitrary in an app with six glyphs where every one of
    them is doing real work.  It is the same reasoning that made the settings root
    rows rather than pills (``LAYOUT.md`` §11.1).
    """

    def __init__(self, label: str, glyph: str | None, width: int,
                 height: int = theme.SHAPE_NAV, parent=None,
                 accent: bool = False, glyph_size: int = theme.HEX_GLYPH):
        super().__init__(parent)
        self._label = label
        self._glyph = glyph
        self._accent = accent
        self._glyph_size = glyph_size
        self._active = False
        self.setFixedSize(width, height)
        self.setAccessibleName(label)

    def set_active(self, on: bool):
        if self._active != on:
            self._active = on
            self.update()

    def is_active(self) -> bool:
        return self._active

    def set_label(self, label: str):
        """Change the printed label without rebuilding the button.

        Added for the highlight band's one button that is two things — WATCH on
        a title you have not started and RESUME on one you have (§9.7).  Width
        is fixed by the caller either way, and both labels are short enough for
        ``RESUME_PILL_W``, so nothing reflows; a second button would have been
        two widgets for one action and one of them always hidden.
        """
        if self._label != label:
            self._label = label
            self.setAccessibleName(label)
            self.update()

    def label(self) -> str:
        """What it currently prints.  ``TextAction`` has had this since it was
        written; this button gained ``set_label`` without it, which left the
        two halves of one idea on different classes and the only way to read it
        a private attribute."""
        return self._label

    def set_accent(self, on: bool):
        """Move the primary-action look at runtime.

        Explore and Resume are accent for ever, so this was not needed until
        Manage Data, where the accent marks the pipeline's *next available*
        step and therefore has to travel: roots → catalogue → scan → probe
        → match.  That travelling is what makes the window readable at a
        glance (``LAYOUT.md`` §11.4).
        """
        if self._accent != on:
            self._accent = on
            self.update()

    def click_shapes(self):
        return (hexagon(QRectF(self.rect())),)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        lit = self.hot or self._active

        if not self.isEnabled():
            # Gated, not merely un-hovered.  A disabled control keeps the
            # control surface but drops to LINE_TRACK's weaker hairline and
            # TEXT_TERTIARY, so "cannot press this yet" reads differently from
            # "have not pressed this yet".  Nothing else in the app was ever
            # disabled, which is why this branch did not exist before.
            #
            # **And for months it did not actually read differently.** Measured
            # across a whole Scan button, the two swaps below differ from the
            # enabled rest state by a **mean of 0.86/255, worst 14**:
            # LINE_CONTROL α82 → LINE_TRACK α61 is one value on a dark ground,
            # and TEXT_SECONDARY → TEXT_TERTIARY is #8A909C → #7C8290.  So
            # Manage Data's gate — §11.4.8's "at any moment exactly one button
            # is the next one, and the window is telling you which" — was
            # invisible, and since only one button ever wears the accent, a
            # user could not tell a *gated* hexagon from an ungated one the
            # accent simply was not on.  ``GATED_OPACITY`` puts the difference
            # on the **label**, at 79/255, which is the part that gets read.
            # Ian chose it over dropping the surface (a larger area moving a
            # smaller amount) on 2026-08-25.
            #
            # Set before anything is drawn and left to the painter's own
            # restore: ``paint_body`` is called inside ``FacetButton``'s
            # ``paintEvent``, which owns the ``QPainter``, and every branch
            # here returns rather than falling through.
            p.setOpacity(theme.GATED_OPACITY)
            p.setPen(QPen(QColor(*theme.LINE_TRACK_RGBA), theme.BORDER_W))
            p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
            p.drawPolygon(hexagon(box, theme.HEX_NOTCH, inset))
            lw_off = text_width(self._label, theme.T_BUTTON)
            if self._glyph is None:
                draw_text(p, box, self._label, theme.T_BUTTON,
                          theme.TEXT_TERTIARY, Qt.AlignHCenter | Qt.AlignVCenter)
            else:
                g = self._glyph_size
                x = box.center().x() - (g + theme.SP_SM + lw_off) / 2.0
                _GLYPHS[self._glyph](p, x + g / 2.0, box.center().y(), g,
                                     QColor(theme.TEXT_TERTIARY))
                draw_text(p, QRectF(x + g + theme.SP_SM, 0, lw_off + 2,
                                    box.height()),
                          self._label, theme.T_BUTTON, theme.TEXT_TERTIARY,
                          Qt.AlignLeft | Qt.AlignVCenter)
            p.setOpacity(1.0)
            return

        if self._accent:
            edge = QColor(theme.TEXT_ON_ACCENT if lit else theme.ACCENT_BASE)
            fill = QColor(theme.ACCENT_BASE)
            ink = QColor(theme.TEXT_ON_ACCENT)
            label_colour = theme.TEXT_ON_ACCENT
            ring = theme.TEXT_ON_ACCENT
        else:
            edge = (QColor(theme.ACCENT_BASE) if lit
                    else QColor(*theme.LINE_CONTROL_RGBA))
            fill = QColor(theme.SURFACE_CONTROL_HOVER if lit
                          else theme.SURFACE_CONTROL)
            ink = QColor(theme.ACCENT_BASE if lit else theme.TEXT_SECONDARY)
            label_colour = theme.TEXT_PRIMARY if lit else theme.TEXT_SECONDARY
            ring = theme.ACCENT_BASE

        p.setPen(QPen(edge, theme.BORDER_W))
        p.setBrush(QBrush(fill))
        p.drawPolygon(hexagon(box, theme.HEX_NOTCH, inset))

        if self.hasFocus():
            p.setPen(QPen(QColor(ring), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(hexagon(box, theme.HEX_NOTCH, inset + theme.BORDER_W + 3))

        lw = text_width(self._label, theme.T_BUTTON)
        if self._glyph is None:
            # No glyph: the label is the whole group, so it centres on the
            # hexagon rather than sitting where a glyph would have left it.
            draw_text(p, box, self._label, theme.T_BUTTON, label_colour,
                      Qt.AlignHCenter | Qt.AlignVCenter)
            return

        g = self._glyph_size
        group = g + theme.SP_SM + lw
        x = box.center().x() - group / 2.0

        _GLYPHS[self._glyph](p, x + g / 2.0, box.center().y(), g, ink)
        draw_text(p, QRectF(x + g + theme.SP_SM, 0, lw + 2, box.height()),
                  self._label, theme.T_BUTTON, label_colour,
                  Qt.AlignLeft | Qt.AlignVCenter)


# ========================================================== the icon diamond

class IconDiamondButton(FacetButton):
    """A ``SHAPE_ICON`` diamond with a stroked chevron — the rail end controls.

    ``glyph_name`` swaps the chevron for one of ``_GLYPHS`` — the player
    band's diamonds (§18.9).  One optional argument rather than a subclass,
    because the surface, hover, focus and disabled treatments are identical
    and the *only* difference is what is drawn in the middle.  The chevron
    stays the default, so every rail is untouched.
    """

    def __init__(self, direction: str, parent=None, size: int = theme.SHAPE_ICON,
                 glyph_name: str | None = None,
                 glyph_size: int = theme.PLAYER_GLYPH):
        super().__init__(parent)
        self._dir = direction
        self._d = size
        self._glyph_name = glyph_name
        self._glyph_size = glyph_size
        self.setFixedSize(size, size)
        self.setAccessibleName(glyph_name.capitalize() if glyph_name
                               else "Scroll " + direction)

    def set_glyph_name(self, glyph_name: str | None):
        """The play diamond swaps ``play`` ↔ ``pause`` — state shown by the
        control that changes it, repainted from the player's own signal."""
        if self._glyph_name != glyph_name:
            self._glyph_name = glyph_name
            if glyph_name:
                self.setAccessibleName(glyph_name.capitalize())
            self.update()

    def click_shapes(self):
        return (diamond(QRectF(self.rect())),)

    def paint_body(self, p: QPainter):
        box = QRectF(self.rect())
        inset = self.body_inset()
        enabled = self.isEnabled()

        p.setPen(QPen(QColor(theme.ACCENT_BASE) if (self.hot and enabled)
                      else QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL_HOVER
                                 if (self.hot and enabled) else theme.SURFACE_CONTROL)))
        p.drawPolygon(diamond(box, inset))

        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, inset + theme.BORDER_W + 3))

        # A disabled end-control drops to the track tint rather than
        # disappearing: the rail still has two ends when it is at one of them.
        ink = (self.ink() if enabled else QColor(*theme.LINE_TRACK_RGBA))
        cx, cy = box.center().x(), box.center().y()
        if self._glyph_name:
            draw_glyph(p, self._glyph_name, cx, cy, self._glyph_size, ink)
            return
        # Scaled with the diamond: 4.5 was drawn for SHAPE_ICON 44, and the
        # player's SHAPE_ENTRY 60 back diamond would otherwise carry a rail's
        # chevron in a third more surface (§18.3).  At 44 this is exactly the
        # 4.5 every rail has always had.
        s = 4.5 * self._d / theme.SHAPE_ICON
        d = -1 if self._dir == "left" else 1
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ink, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(cx - d * s * 0.5, cy - s))
        path.lineTo(QPointF(cx + d * s * 0.5, cy))
        path.lineTo(QPointF(cx - d * s * 0.5, cy + s))
        p.drawPath(path)


# ==================================================================== the row

class SettingsRow(FacetButton):
    """One destination in a settings list.

    One class with four labels rather than four classes: the rows differ by a
    label and an indicator, and the moment they are separate classes the fifth
    difference is free.
    """

    SCREEN = "screen"        # goes deeper into this window
    WINDOW = "window"        # opens a separate top-level window
    TERMINAL = "terminal"    # nothing to navigate to
    MARKED = "marked"        # the live one in a list of choices
    CHOICE = "choice"        # opens a flyout of values; the value trails (§11.9)

    def __init__(self, label: str, kind: str = SCREEN, parent=None,
                 trailing: str = ""):
        super().__init__(parent)
        self._label = label
        self._kind = kind
        #: A figure the row carries on its right, before the indicator —
        #: Manage Data's fifth band prints what is waiting there.  A separate
        #: string and not a longer label, for `TitleSuggestionMenu`'s reason
        #: (§9.9): the two are set at different sizes and elide differently,
        #: and a label that has to be reformatted to change a number is a
        #: label nobody keeps truthful.
        self._trailing = trailing
        self.setFixedHeight(theme.SET_ROW_H)
        self.setAccessibleName(label)

    def label(self) -> str:
        return self._label

    def kind(self) -> str:
        return self._kind

    def trailing(self) -> str:
        return self._trailing

    def set_trailing(self, text: str):
        if self._trailing != text:
            self._trailing = text
            self.update()

    def paint_body(self, p: QPainter):
        """A disabled row is drawn quiet, not identical.

        `HexButton` grew a disabled look when Manage Data gated the stages,
        and for the reason recorded there: nothing in this app had ever been
        unavailable, so there was no resting state for "not now".  A row can
        be unavailable for exactly one reason (a job is running), and a row
        that looks pressable while it is not is the failure §11.4.8 spends a
        paragraph on, inverted.
        """
        box = QRectF(self.rect())
        live = self.isEnabled()
        paint_row(p, box, self._label, self.hot and live,
                  ink=None if live else theme.TEXT_TERTIARY)

        ink = QColor(theme.ACCENT_BASE if (self.hot and live)
                     else (theme.TEXT_SECONDARY if live else theme.LINE_TRACK))
        cy = box.center().y()

        mark_w = {self.SCREEN: theme.SET_INDICATOR[0],
                  self.WINDOW: theme.SET_SHEET[0] + theme.SET_SHEET_STEP[0],
                  self.MARKED: theme.SET_MARK,
                  self.CHOICE: theme.SET_INDICATOR[1]}.get(self._kind, 0)
        if self._trailing:
            right = box.right() - (mark_w + theme.SP_M if mark_w else 0)
            draw_text(p, QRectF(box.left(), box.top(),
                                right - box.left(), box.height()),
                      self._trailing, theme.T_TILE_META, theme.TEXT_TERTIARY,
                      Qt.AlignRight | Qt.AlignVCenter, elide=True)

        if self._kind == self.SCREEN:
            tw, th = theme.SET_INDICATOR
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(ink))
            p.drawPolygon(triangle(box.right() - tw / 2.0, cy, tw, th, "right"))

        elif self._kind == self.WINDOW:
            w, h = theme.SET_SHEET
            dx, dy = theme.SET_SHEET_STEP
            back, front = sheets(QRectF(box.right() - (w + dx),
                                        cy - (h + dy) / 2.0, w + dx, h + dy))
            p.setPen(QPen(ink, theme.BORDER_W))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(back)
            # The front sheet is filled with the PAGE rather than left
            # transparent: the occlusion is what makes two outlines read as one
            # object instead of as a lattice.
            p.setBrush(QBrush(QColor(theme.SURFACE_PAGE)))
            p.drawPolygon(front)

        elif self._kind == self.CHOICE:
            # The same triangle as SCREEN, pointing DOWN: a flyout opens
            # under the row rather than a screen opening beyond it.  Turned,
            # so its width is the indicator's height.
            tw, th = theme.SET_INDICATOR
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(ink))
            p.drawPolygon(triangle(box.right() - th / 2.0, cy, th, tw, "down"))

        elif self._kind == self.MARKED:
            m = theme.SET_MARK
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(QColor(theme.ACCENT_BASE)))
            p.drawPolygon(diamond(QRectF(box.right() - m, cy - m / 2.0, m, m)))

        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT_BASE), theme.FOCUS_RING_W))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box.adjusted(1, 1, -1, -1))


# =============================================================== the text action

class TextAction(FacetButton):
    """A labelled action with no container at all — just an accent underline.

    §4's shape rule is why this is a class rather than a small pill: a box here
    would be a rectangle, and the tile thumbnail already spends the one
    rectangle the design allows.  So the affordance is an ``UNDERLINE_W`` accent
    rule under the label and nothing else.

    Two consequences of having no surface.  There is no fill to lighten on
    hover, so the *label* carries the state — ``TEXT_SECONDARY`` at rest,
    ``TEXT_PRIMARY`` when hot — while the underline stays accent throughout, or
    it would vanish at rest and stop reading as an action.  And ``PRESSED_INSET``
    has nothing to inset, so a press shifts the pair down by it instead.

    Width is measured from the label, unlike every hexagon in the app: a text
    action has no drawn edge for a fixed width to hold steady, so measuring is
    what keeps the underline the length of the word on every font family.

    It lives here rather than with the home page because ``TileRow`` puts it in
    a rail head, and ``TileRow`` is shared.

    **A fourth consequence, added with §9.12's remove mode.**  With no fill and
    no border, the underline is the only thing this control can colour — so it
    is what carries ``tone``.  ``DESTRUCTIVE_BASE`` there is not a state of the
    button: it is the MODE's own mark, the same hue on the head as on every bin
    in the grid below it, which is what ties the control to what it did.  The
    label still carries hover, exactly as above.
    """

    def __init__(self, label: str, parent=None, role: theme.TypeRole = None,
                 tone: str = None):
        super().__init__(parent)
        self._label = label
        self._role = role or theme.T_BUTTON
        self._tone = tone or theme.ACCENT_BASE
        self.setAccessibleName(label)
        self._fit()

    def tone(self) -> str:
        return self._tone

    def set_tone(self, tone: str):
        if tone != self._tone:
            self._tone = tone
            self.update()

    def label(self) -> str:
        return self._label

    def set_label(self, label: str):
        if label != self._label:
            self._label = label
            self.setAccessibleName(label)
            self._fit()
            self.update()

    def _fit(self):
        # The box is the text plus the underline's clearance below it.  Two px
        # of slack on the width absorbs the trailing tracking Qt adds after the
        # last character.
        w = text_width(self._label, self._role) + 2
        h = self._role.px + theme.SP_HAIR + theme.UNDERLINE_W + 2
        self.setFixedSize(round(w), round(h))      # 18 at T_BUTTON == RAIL_HEAD_H

    def paint_body(self, p: QPainter):
        drop = theme.PRESSED_INSET if self.isDown() else 0
        box = QRectF(0, drop, self.width(), self._role.px + 2)
        draw_text(p, box, self._label, self._role,
                  theme.TEXT_PRIMARY if self.hot else theme.TEXT_SECONDARY,
                  Qt.AlignLeft | Qt.AlignVCenter)

        y = box.bottom() + theme.SP_HAIR
        p.setPen(QPen(QColor(self._tone), theme.UNDERLINE_W))
        p.drawLine(QPointF(0, y), QPointF(self.width() - 2, y))

        if self.hasFocus():
            # No border to sit inside, so focus is the same rule repeated at
            # the label's cap height — the only other edge the control has.
            p.setPen(QPen(QColor(self._tone), theme.FOCUS_RING_W))
            p.drawLine(QPointF(0, box.top()), QPointF(self.width() - 2, box.top()))


# ================================================================ the flyout

class FlyoutMenu(QWidget):
    """A dropdown panel: chamfered, custom-painted, no platform chrome.

    Not a ``QMenu``.  ``QMenu`` would give hover-opened submenus for free, but
    it draws platform-styled chrome the rest of this project spends real effort
    avoiding (``QAbstractButton`` over ``QPushButton``, painted marks over
    ``QCheckBox``), and §9.11 specifies the panel's own shape down to the
    chamfer.  What that costs is written out below: hover timing, the diagonal
    travel to a submenu, and dismissal, all by hand.

    A row is ``(key, label)``.  ``marks`` names the keys currently marked;
    ``has_submenu`` names the keys that open one.  The widget is a child of the
    page rather than a top-level popup, so it clips to the window and cannot be
    left behind when the window moves.

    ``trailing`` is an optional right-hand string per row — the year on a
    suggestion (§9.9).  It is a parallel list rather than a third element in the
    tuple so that the four menus that have no use for one are untouched, and it
    shortens the label's own box, so a long title elides against the year
    instead of under it.

    **Two highlights, and they are not the same thing.**  ``_hover`` is where
    the pointer is; ``_active_row`` is where the *keyboard* is, which the
    suggestion panel opens on row 0 and the arrow keys move.  A menu that never
    sets one behaves exactly as it did before this existed.
    """

    row_clicked = Signal(str)
    row_hovered = Signal(str)       # emits "" when the pointer leaves every row
    entered = Signal()              # pointer arrived anywhere on the panel —
                                    # what cancels a submenu's close timer

    #: The §5 role a row's label is painted in.  A menu row is a control, so the
    #: default is ``T_BUTTON`` and reads as ``DRAMA``; a row that is a film's
    #: name is not, and the suggestion panel overrides it — §5's roles are
    #: semantic, and "The Godfather" set in a button's caps is not a title.
    LABEL_ROLE = theme.T_BUTTON

    def __init__(self, rows, width: int, parent=None, has_submenu=()):
        super().__init__(parent)
        self._rows = list(rows)
        self._trailing = []
        self._marks = set()
        self._submenu = set(has_submenu)
        self._markable = False
        self._hover = -1
        self._active_row = -1
        # A panel is only as tall as the page can show.  Zero means unbounded,
        # which is what the three fixed-length menus want.
        self._max_h = 0
        self._scroll = 0
        self.setMouseTracking(True)
        self.setFixedSize(width, self.height_for(len(self._rows)))
        self.hide()

    @staticmethod
    def height_for(n: int) -> int:
        return round(2 * theme.MENU_PAD[1] + n * theme.MENU_ROW_H)

    # ------------------------------------------------------------ scrolling
    #
    # **A data-derived list can be longer than the window, and three of the four
    # are.**  The real library offers 12 decades, 23 genres, 75 countries and 80
    # languages; at ``MENU_ROW_H`` 44 those last two want panels 3,320 and 3,540
    # px tall inside a window whose minimum height is 900.  The panel is a child
    # of the page, so Qt clips it — sixty of the seventy-five countries were
    # simply unreachable, silently.  Only ``decade_options`` ever had this
    # arithmetic done for it.
    #
    # So the panel clamps to the room below its own top edge and the wheel moves
    # the rows inside it.  No scrollbar and no new chrome: **rows clipping at the
    # panel's bottom edge is the same scroll cue the eighth tile is to a rail**
    # (§9.7), and this page already refused a scrollbar once for that reason.

    def set_max_height(self, height: int):
        """The tallest this panel may be where it is about to be shown."""
        self._max_h = max(0, int(height))
        self._apply_height()

    def natural_height(self) -> int:
        return self.height_for(len(self._rows))

    def set_panel_width(self, width: int):
        """Re-width the panel.  For one that tracks a field it hangs from.

        The four Explore menus are fixed at construction; the Top 4 picker's
        field runs to the content edge of a resizable window, so its panel is
        as wide as the field is at the moment it is laid out.
        """
        self.setFixedSize(max(1, int(width)), self.height())
        self._apply_height()

    def _apply_height(self):
        natural = self.natural_height()
        height = min(natural, self._max_h) if self._max_h else natural
        # Never so short that a row cannot be read; if the page really has less
        # room than one row, the clip is the honest outcome.
        self.setFixedSize(self.width(), max(1, height))
        self.set_scroll(self._scroll)

    def max_scroll(self) -> int:
        return max(0, self.natural_height() - self.height())

    def scrolls(self) -> bool:
        return self.max_scroll() > 0

    def set_scroll(self, value: int):
        value = max(0, min(int(value), self.max_scroll()))
        if value != self._scroll:
            self._scroll = value
            self.update()
        else:
            self._scroll = value

    def wheelEvent(self, event):
        if self.scrolls():
            self.set_scroll(self._scroll - event.angleDelta().y())
            # Recompute what is under the pointer: the rows moved, the pointer
            # did not, and a stale hover index would mark the wrong row.
            self._hover = self.row_index_at(event.position().y())
            self.update()
        event.accept()

    # ------------------------------------------------------------------ state
    def set_marks(self, keys):
        keys = set(keys)
        if keys != self._marks:
            self._marks = keys
            self.update()

    def marks(self):
        return set(self._marks)

    def set_rows(self, rows, has_submenu=(), trailing=()):
        self._rows = list(rows)
        self._trailing = list(trailing)
        self._submenu = set(has_submenu)
        self._hover = -1
        self._active_row = -1
        # Back to the top: the new list is a different list, and holding the old
        # offset would open a rebuilt menu part-way down for no reason.
        self._scroll = 0
        self._apply_height()
        self.update()

    def rows(self):
        return list(self._rows)

    # ---------------------------------------------------------- the keyboard
    def active_row(self) -> int:
        """Where the keyboard is, or -1.  See the class docstring."""
        return self._active_row

    def active_key(self) -> str:
        i = self._active_row
        return self._rows[i][0] if 0 <= i < len(self._rows) else ""

    def set_active_row(self, i: int):
        """Light row ``i`` and scroll it into view.  -1 lights nothing."""
        i = int(i)
        self._active_row = i if 0 <= i < len(self._rows) else -1
        self._scroll_row_into_view(self._active_row)
        self.update()

    def move_active_row(self, delta: int):
        """Arrow-key movement.  Stops at both ends rather than wrapping.

        Wrapping would mean holding ↓ eventually shows row 0 again, which reads
        as the list having reset — and the list is short by construction.
        """
        if not self._rows:
            return
        if self._active_row < 0:
            self.set_active_row(0 if delta > 0 else len(self._rows) - 1)
            return
        self.set_active_row(max(0, min(len(self._rows) - 1,
                                       self._active_row + delta)))

    def scroll_to_key(self, key: str):
        """Scroll so the row with this key is visible, without lighting it.

        For a panel that opens on a long list with one row already chosen: the
        chosen row is the one the person is looking for, and a panel that opens
        at the top of a thirty-row list hides it below the clip.
        """
        for i, row in enumerate(self._rows):
            if row[0] == key:
                self._scroll_row_into_view(i)
                return

    def _scroll_row_into_view(self, i: int):
        if i < 0 or not self.scrolls():
            return
        top = theme.MENU_PAD[1] + i * theme.MENU_ROW_H
        bottom = top + theme.MENU_ROW_H
        visible = self.height() - theme.MENU_PAD[1]
        if top - self._scroll < theme.MENU_PAD[1]:
            self.set_scroll(top - theme.MENU_PAD[1])
        elif bottom - self._scroll > visible:
            self.set_scroll(bottom - visible)

    def row_rect(self, i: int) -> QRectF:
        return QRectF(0, theme.MENU_PAD[1] + i * theme.MENU_ROW_H - self._scroll,
                      self.width(), theme.MENU_ROW_H)

    def row_index_at(self, y: float) -> int:
        i = int((y + self._scroll - theme.MENU_PAD[1]) // theme.MENU_ROW_H)
        return i if 0 <= i < len(self._rows) else -1

    # ------------------------------------------------------------------ mouse
    def mouseMoveEvent(self, event):
        i = self.row_index_at(event.position().y())
        if i != self._hover:
            self._hover = i
            self.update()
            self.row_hovered.emit(self._rows[i][0] if i >= 0 else "")

    def enterEvent(self, event):
        self.entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()
        self.row_hovered.emit("")
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        i = self.row_index_at(event.position().y())
        if i >= 0:
            self.row_clicked.emit(self._rows[i][0])
        event.accept()

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = QRectF(self.rect())

        p.setPen(QPen(QColor(*theme.LINE_CONTROL_RGBA), theme.BORDER_W))
        p.setBrush(QBrush(QColor(theme.SURFACE_CONTROL)))
        p.drawPolygon(panel(box, theme.MENU_CHAMFER, theme.BORDER_W / 2))

        pad_h = theme.MENU_PAD[0]
        for i, (key, label) in enumerate(self._rows):
            r = self.row_rect(i)
            # Qt would clip these anyway; skipping them keeps an eighty-row
            # language list from costing eighty text layouts a repaint.
            if r.bottom() < 0 or r.top() > box.height():
                continue
            lit = (i == self._hover or i == self._active_row)
            if lit:
                # Clipped to the panel so the hover fill cannot square off a
                # chamfered corner on the first or last row.
                p.save()
                clip = QPainterPath()
                clip.addPolygon(panel(box, theme.MENU_CHAMFER, theme.BORDER_W))
                p.setClipPath(clip)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.SURFACE_CONTROL_HOVER))
                p.drawRect(r)
                p.restore()

            x = pad_h
            if self._markable:
                # The indent is kept whether or not this row is marked, so
                # labels do not jump sideways as the user toggles them.
                self._draw_mark(p, x, r.center().y(), key in self._marks)
                x += theme.MARK_SIZE + theme.SP_SM

            # The trailing string is measured before the label is drawn, so the
            # label elides against it rather than running underneath it.
            tail = self._trailing[i] if i < len(self._trailing) else ""
            tail_w = 0.0
            if tail:
                tail_w = text_width(tail, theme.T_TILE_META) + theme.SP_SM
                draw_text(p, QRectF(r.right() - pad_h - tail_w + theme.SP_SM,
                                    r.top(), tail_w - theme.SP_SM, r.height()),
                          tail, theme.T_TILE_META,
                          theme.TEXT_SECONDARY if lit else theme.TEXT_TERTIARY,
                          Qt.AlignRight | Qt.AlignVCenter)

            draw_text(p, QRectF(x, r.top(),
                                r.width() - x - pad_h - tail_w, r.height()),
                      label, self.LABEL_ROLE,
                      theme.TEXT_PRIMARY if (lit or key in self._marks)
                      else theme.TEXT_SECONDARY,
                      Qt.AlignLeft | Qt.AlignVCenter, elide=True)

            if key in self._submenu:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.ACCENT_BASE if lit
                                  else theme.TEXT_SECONDARY))
                p.drawPolygon(triangle(r.right() - pad_h - 3, r.center().y(),
                                       7, 10, "right"))
        p.end()

    def set_markable(self, on: bool):
        """Whether every row reserves space for the painted indicator."""
        self._markable = on
        self.update()

    def _draw_mark(self, p: QPainter, x: float, cy: float, on: bool):
        """§9.3's painted indicator.

        A diamond, not a square — §4 allows exactly one rectangle in the app
        and the tile thumbnail spends it.
        """
        s = theme.MARK_SIZE
        box = QRectF(x, cy - s / 2.0, s, s)
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.ACCENT_BASE))
            p.drawPolygon(diamond(box))
            p.setPen(QPen(QColor(theme.TEXT_ON_ACCENT), 1.6,
                          Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            path = QPainterPath(QPointF(box.left() + s * 0.30, box.center().y()))
            path.lineTo(QPointF(box.center().x() - s * 0.02, box.center().y() + s * 0.22))
            path.lineTo(QPointF(box.right() - s * 0.26, box.center().y() - s * 0.24))
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor(theme.TEXT_SECONDARY), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(diamond(box, 0.6))


# ==================================================== the suggestion dropdown

class TitleSuggestionMenu(FlyoutMenu):
    """What both search bars drop as you type — §9.9.

    A ``FlyoutMenu`` whose rows are titles and whose trailing strings are
    years.  It holds the ``RailItem``s behind those rows, because the Top 4
    picker needs the one that was chosen and not merely its id: a `MediaRef`
    wants the title and the wash index too, and re-reading the library for a
    row the user is looking at would be asking a question already answered.

    **The key handling lives here rather than in either bar.**  Two bars, two
    screens, one set of rules — ``handle_key`` is what a bar's event filter
    calls, and it returns whether it consumed the key.  A copy in each bar
    would be the same drift ``paint_row`` exists to prevent, one layer up.

    Enter with nothing to choose returns **False** and does nothing at all
    (settled 2026-08-23).  That is the whole of "Enter does nothing when the
    dropdown is empty" — there is no other path out of the widget, because a
    raw query string has nowhere to go until §9.10's page exists.
    """

    suggestion_chosen = Signal(str)     # the chosen title's media_id

    #: A row here is a film's name, not a control's label, so it is set in the
    #: role a title is set in everywhere else in the app.  ``T_BUTTON``'s caps
    #: would print ``THE GODFATHER PART II`` — legible, and not the title.
    LABEL_ROLE = theme.T_TILE_TITLE

    def __init__(self, width: int, parent=None):
        super().__init__((), width, parent)
        self._items = ()
        # Never taller than ``SUGGEST_LIMIT`` rows, however much room is below.
        self._max_h = theme.SUGGEST_PANEL_H
        # Click and Enter are the same commit, so they are the same signal.
        self.row_clicked.connect(self.suggestion_chosen)

    def set_max_height(self, height: int):
        """Clamp to ``SUGGEST_PANEL_H`` as well as to the room given.

        Since 2026-12-08 the panel holds EVERY match, not the first eight, so a
        page with plenty of room below would otherwise grow it to the floor.
        Eight rows show; the rest scroll into view as the arrow keys reach them.
        """
        height = int(height)
        super().set_max_height(min(height, theme.SUGGEST_PANEL_H) if height > 0
                               else theme.SUGGEST_PANEL_H)

    # ----------------------------------------------------------------- rows
    def items(self) -> tuple:
        """The ``RailItem``s currently offered, in row order."""
        return self._items

    def item_for(self, media_id: str):
        """The offered item with this id, or ``None``."""
        for item in self._items:
            if item.media_id == media_id:
                return item
        return None

    def set_items(self, items):
        """Replace the offered list.  Row 0 lights, which is what Enter takes.

        The year is a trailing string and not part of the label so that a long
        title elides against it — ``Star Wars: Episode V - The Empi… 1980`` —
        rather than pushing the year off the panel.
        """
        self._items = tuple(items)
        self.set_rows([(it.media_id, it.title_text or it.media_id)
                       for it in self._items],
                      trailing=[str(it.year) if it.year else ""
                                for it in self._items])
        self.set_active_row(0 if self._items else -1)

    # ------------------------------------------------------------- the mouse
    def mouseMoveEvent(self, event):
        """The pointer takes the highlight off the keyboard.

        Otherwise two rows are lit at once and a click and Return disagree
        about which one the user meant.
        """
        super().mouseMoveEvent(event)
        if self._hover >= 0 and self._hover != self._active_row:
            self.set_active_row(self._hover)

    # ---------------------------------------------------------- the keyboard
    def handle_key(self, event) -> bool:
        """``True`` if this panel consumed the key.  Called by a bar's filter."""
        if not self.isVisible():
            return False
        key = event.key()
        if key == Qt.Key_Down:
            self.move_active_row(1)
            return True
        if key == Qt.Key_Up:
            self.move_active_row(-1)
            return True
        if key in (Qt.Key_PageDown, Qt.Key_PageUp):
            page = max(1, (self.height() - 2 * theme.MENU_PAD[1])
                       // theme.MENU_ROW_H)
            self.move_active_row(page if key == Qt.Key_PageDown else -page)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            media_id = self.active_key()
            if media_id:
                self.suggestion_chosen.emit(media_id)
            return True
        if key == Qt.Key_Escape:
            # Dismiss, and stop there.  The SECOND Escape finds this panel
            # hidden, is not consumed, and reaches the page — which is the
            # convention Explore and the settings screens already share.
            self.hide()
            return True
        return False
