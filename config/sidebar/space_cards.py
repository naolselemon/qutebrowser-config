"""Tabbed Space covers and their heading controls, in live rail coordinates."""

from bisect import bisect_right
from functools import lru_cache
from zlib import crc32

from qutebrowser.api import config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QPointF, QRect, QRectF, Qt
from qutebrowser.qt.gui import QColor, QFont, QLinearGradient, QPainterPath, QPen


# Edit these by top-level Space name. Children inherit the cover's ink.
# Each entry is (Phosphor icon, dark-theme ink, light-theme ink).
_COVERS = {
    'development': ('code', '#96bfff', '#265ba4'),
    'design': ('pen-nib', '#c6acff', '#7140a7'),
    'reading list': ('books', '#ffd091', '#86500c'),
    'music': ('headphones', '#77e0c3', '#006d5a'),
    'work': ('briefcase', '#93ccff', '#216792'),
    'research': ('planet', '#97dce8', '#166676'),
    'personal': ('star', '#ffa8bc', '#a13455'),
    'archive': ('archive', '#b7c4de', '#475777'),
}
_ALIASES = {'dev': 'development', 'code': 'development', 'reading': 'reading list',
            'books': 'reading list', 'audio': 'music'}
_INKS = tuple(entry[1:] for entry in _COVERS.values())
_PITCH = MainWindow._zen_rail_metrics[-1]


@lru_cache(maxsize=128)
def _cover(root):
    key = root.casefold()
    entry = _COVERS.get(_ALIASES.get(key, key))
    if entry:
        return entry
    # Python's string hash changes between runs. A saved Space should not.
    return ('folder-simple', *_INKS[crc32(key.encode()) % len(_INKS)])


def _accent(name):
    cover = _cover(name.partition('/')[0])
    return QColor(cover[2 if MainWindow._zen_theme_palette['mode'] == 'light' else 1])


def _tint(ink, opacity):
    color = QColor(ink)
    color.setAlphaF(opacity)
    return color


def _depth(spaces, name):
    base = spaces.heading_info[spaces.focus_root][1] if spaces.focus_root else 0
    return spaces.heading_info[name][1] - base


def _left(depth, width):
    # Deep trees keep a usable title column. The pin's selection mark sits
    # seven pixels to the left, on the axis of its parent folder glyph.
    if width >= 232:
        base, step = 42, 23
    elif width >= 148:
        base, step = 32, 17
    else:
        base, step = (22 if width >= 108 else 18), 9
    return base + min(step * depth, max(0, (width - 88) // 2))


def _controls(bar, name, count, line):
    """One layout for paint, peek, tooltips and the sounding-tabs menu."""
    width = bar.width()
    cy = line.top() + line.height() // 2
    caret = width - (30 if width >= 232 else 21) if width >= 120 else None
    end = caret - (13 if width >= 232 else 8) if caret else line.right() - 2
    size = max(18, 7 * len(str(count)) + 5)
    badge = QRect(end - size, cy - 11, size, 22)
    sound = getattr(bar, '_zen_sound', None)
    wave = None
    if sound and bar._zen_spaces.is_folded(name) and sound.has_sound(name):
        wave = QRect(badge.left() - 19, badge.top(), 19, badge.height())
    return badge, wave, caret


def _part(bar, hit, pos):
    name, count, line = hit
    if bar._zen_spaces.is_folded(name):
        badge, wave, _ = _controls(bar, name, count, line)
        if badge.contains(pos):
            return 'count', badge
        if wave is not None and wave.contains(pos):
            return 'sound', wave
    return 'heading', line


def _sheet(painter, width, top, end, label, ink, paper, active):
    """A recessed back page and a rounded cover with a raised left tab."""
    left = 12.5 if width >= 232 else 9.5
    right = width - left
    y, bottom = top + 2.5, end - 5.5
    shoulder = y + 7
    tab = left + min(40 + 3 * len(label), (right - left) * .48)
    radius = 9
    painter.setPen(QPen(_tint(ink, .14), .8))
    painter.setBrush(_tint(ink, .045))
    painter.drawRoundedRect(QRectF(left + 4, y + 3, right - left - 8, 20), 8, 8)

    face = QPainterPath(QPointF(left, y + radius))
    face.quadTo(left, y, left + radius, y)
    face.lineTo(tab, y)
    face.cubicTo(tab + 8, y, tab + 8, shoulder, tab + 17, shoulder)
    face.lineTo(right - radius, shoulder)
    face.quadTo(right, shoulder, right, shoulder + radius)
    face.lineTo(right, bottom - radius)
    face.quadTo(right, bottom, right - radius, bottom)
    face.lineTo(left + radius, bottom)
    face.quadTo(left, bottom, left, bottom - radius)
    face.closeSubpath()

    # Restrict the stronger tint to the tab, even on very long folders.
    painter.fillPath(face, paper)
    fill = QLinearGradient(left, y, left, y + 96)
    shade = ink
    if MainWindow._zen_theme_palette['mode'] == 'dark':
        # Keep the paper's hue distinct from the pastel ink used for the icon.
        shade = QColor.fromHsv(ink.hue(), min(255, ink.saturation() + 48), ink.value())
    fill.setColorAt(0, _tint(shade, .27 if active else .18))
    fill.setColorAt(.42, _tint(shade, .16 if active else .12))
    fill.setColorAt(1, _tint(shade, .14 if active else .10))
    rim = QLinearGradient(left, y, right, y)
    rim.setColorAt(0, _tint(ink, .74 if active else .48))
    rim.setColorAt(1, _tint(ink, .52 if active else .15))
    painter.setPen(QPen(rim, 1 if active else .8))
    painter.setBrush(fill)
    painter.drawPath(face)


def _waveform(painter, rect, ink):
    x, y = rect.center().x(), rect.center().y() + .5
    painter.setPen(QPen(ink, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for dx, height in ((-6, 1), (-3, 3), (0, 5.5), (3, 2.5), (6, 4)):
        painter.drawLine(QPointF(x + dx, y - height), QPointF(x + dx, y + height))


def _stack(painter, bar, spaces, rows, left, right, cy, paper):
    # Up to three marks fit on the cover. The count still opens the full
    # four-row peek. Never walk a subtree or wake a sleeping tab for a mark.
    n = min(3, len(rows), (right - left) // 15)
    if n <= 0:
        return right
    x = right - n * 15
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(paper)
    for i in range(n):
        index = rows[i]
        tab = spaces.tabs.widget(index)
        if tab is None:  # A native close can precede the queued regroup.
            continue
        cx = x + i * 15 + 7
        painter.drawEllipse(QPointF(cx, cy), 9.5, 9.5)
        MainWindow._zen_tab_logo(tab, bar.tabIcon(index)).paint(painter, QRect(cx - 7, cy - 7, 14, 14))
    return x - 6


def _heading(painter, bar, spaces, entry, ink, paper, foreground, fonts, active, favicons):
    name, count, line = entry
    width = bar.width()
    depth = _depth(spaces, name)
    folded = spaces.is_folded(name)
    label = spaces.heading_info[name][0]
    cy = line.top() + line.height() // 2
    badge, wave, caret = _controls(bar, name, count, line)
    axis = _left(depth, width) - 7
    if active and folded:
        if depth:
            start = max(14, axis - 15)
            face = QRectF(start, cy - 17, width - start - 14, 34)
            painter.setPen(QPen(_tint(ink, .4), .8))
            painter.setBrush(_tint(ink, .17))
            painter.drawRoundedRect(face, 7, 7)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ink)
            painter.drawRoundedRect(QRectF(16 if width >= 232 else 12, cy - 9, 3, 18), 1.5, 1.5)

    if width >= 120:
        glyph = 'folder-simple-fill' if depth else _cover(name.partition('/')[0])[0]
        size = 16 if depth or width < 148 else 20
        MainWindow._zen_space_icon(glyph, ink).paint(painter, QRect(axis - size // 2, cy - size // 2, size, size))
        left = axis + (18 if width >= 232 else 14)
    else:
        left = axis + 5

    secondary = ink if active else _tint(foreground, .8)
    if caret and name != spaces.focus_root:
        glyph = 'caret-right' if folded else 'caret-down'
        MainWindow._zen_space_icon(glyph, secondary).paint(painter, QRect(caret - 6, cy - 6, 12, 12))
    painter.setPen(secondary)
    painter.setFont(fonts[2])
    painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), str(count))
    if wave is not None:
        _waveform(painter, wave, ink)
    right = (wave if wave is not None else badge).left() - (10 if width >= 232 else 3)
    painter.setFont(fonts[1 if depth else 0])
    metrics = painter.fontMetrics()
    if folded and favicons and (rows := spaces.peek_rows.get(name)):
        reserve = min(88, metrics.horizontalAdvance(label)) + 6
        right = _stack(painter, bar, spaces, rows, left + reserve, right, cy, paper)
    rect = QRect(left, line.top(), max(0, right - left), line.height())
    painter.setPen(foreground)
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                     metrics.elidedText(label, Qt.TextElideMode.ElideRight, rect.width()))


def _font(bar, size, weight):
    font = QFont(bar.font())
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def _paint(painter, bar, region, spaces, view, lines):
    roots = spaces.card_roots
    if not roots:
        return
    damage = region.boundingRect()
    # Like the headings, follow the actual drawn displacement during elastic
    # overscroll, not the clamped scrollbar thumb. Include a partially seen
    # card even if its heading is hundreds of rows above the viewport.
    offset = view._drawn
    first = max(0, bisect_right(roots, damage.top() + offset, key=view._heading_top) - 1)
    top = view._heading_top(roots[first]) - offset
    tail = view._tail + len(spaces.after) * _PITCH - view.body_shift()
    if top > damage.bottom() or tail <= damage.top():
        return

    width = bar.width()
    palette = MainWindow._zen_theme_palette
    paper = QColor(palette['background'])
    headings = lines(bar, spaces, damage.top(), damage.bottom())
    entry = next(headings, None)
    active = None
    if entry is not None:
        foreground = QColor(palette['foreground'])
        foreground = foreground.darker(120) if palette['mode'] == 'light' else foreground.lighter(132)
        fonts = (_font(bar, 14 if width >= 186 else 12, QFont.Weight.DemiBold),
                 _font(bar, 13 if width >= 186 else 12, QFont.Weight.Medium),
                 _font(bar, 12 if width >= 186 else 11, QFont.Weight.Normal))
        current = spaces.tabs.currentWidget()
        active = spaces.visible_owner.get(spaces.name_of(current)) if current is not None else None
        favicons = qconfig.get('tabs.favicons.show') != 'never'
    painter.save()
    for i in range(first, len(roots)):
        if top > damage.bottom():
            break
        name = roots[i]
        end = view._heading_top(roots[i + 1]) - offset if i + 1 < len(roots) else tail
        ink = _accent(name)
        # Keep huge offscreen coordinates out of Qt's rasterizer. Neither
        # clipped edge nor the gradient reaches the damaged area at this cap.
        _sheet(painter, width, max(top, damage.top() - 256), min(end, damage.bottom() + 64),
               spaces.heading_info[name][0], ink, paper, name == active and spaces.is_folded(name))
        x = _left(0, width) - 6.5
        branch = QPen(_tint(ink, .32), .85)
        stop = end - 22
        while entry is not None and entry[2].top() < end:
            path, _, line = entry
            if path != name:
                cy = line.top() + line.height() // 2
                tip = _left(_depth(spaces, path), width) - (18 if width >= 120 else 5)
                if tip > x:
                    elbow = QPainterPath(QPointF(x, cy - 10))
                    elbow.quadTo(x, cy, min(tip, x + 10), cy)
                    elbow.lineTo(tip, cy)
                    painter.strokePath(elbow, branch)
                    if line.bottom() + 1 == end:
                        stop = cy - 10
            if region.intersects(line):
                _heading(painter, bar, spaces, entry, ink, paper, foreground, fonts, path == active, favicons)
            entry = next(headings, None)
        if end > top + _PITCH:
            painter.setPen(branch)
            painter.drawLine(QPointF(x, max(top + _PITCH - 8, damage.top() - 1)),
                             QPointF(x, min(stop, damage.bottom() + 1)))
        top = end
    painter.restore()


class _SpaceCards:
    paint = staticmethod(_paint)
    part = staticmethod(_part)
    accent = staticmethod(_accent)

    @staticmethod
    def inset(spaces, name, width):
        return _left(_depth(spaces, name), width)


MainWindow._zen_space_cards = _SpaceCards
