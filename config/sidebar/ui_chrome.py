"""Pinned shelf, tab rail, tab peek, and input-transparent chrome shadows.

New windows are initialized by lifecycle.py; sourcing this file refreshes
only this feature on existing windows.
Each 10px shadow only repaints its own mouse-transparent strip; no idle timer or
WebEngine graphics effect is installed. ui_motion binds the bar's fade effect.
"""

from bisect import bisect_left, bisect_right
from collections import namedtuple
from functools import lru_cache
from html import escape
from pathlib import Path

from qutebrowser.api import cmdutils, config as qconfig
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import (
    QEasingCurve, QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, QTimer, QUrl,
    QVariantAnimation, Qt,
)
from qutebrowser.qt.gui import (
    QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPalette,
    QIcon, QPainterPath, QPen, QPixmap,
    QTextLayout, QTextOption,
)
from qutebrowser.qt.widgets import QStyle, QStyleOptionTab, QTabBar, QTabWidget, QToolButton, QToolTip, QWidget
from qutebrowser.utils import message, objreg


_VERTICAL_TAB_SHAPES = (
    QTabBar.Shape.RoundedWest, QTabBar.Shape.RoundedEast,
    QTabBar.Shape.TriangularWest, QTabBar.Shape.TriangularEast,
)

_TAB_NUMBER_PX = 9


# Keep native title, audio indicator and favicon painting; reserve the right margin for the address.
def _draw_tab_control(style, element, option, painter, widget=None):
    if (element == QStyle.ControlElement.CE_TabBarTab
            and isinstance(option.styleObject, QTabBar) and option.tabIndex >= 0
            and not option.styleObject.isTabVisible(option.tabIndex)):
        return
    if (element == QStyle.ControlElement.CE_TabBarTabLabel
            and option.shape in _VERTICAL_TAB_SHAPES and isinstance(option.styleObject, QTabBar)
            and option.tabIndex >= 0 and not option.styleObject._tab_pinned(option.tabIndex)):
        bar = option.styleObject
        end = _draw_tab_address(painter, bar, option.tabIndex, option.rect,
                                option.palette.windowText().color())
        option = QStyleOptionTab(option)
        option.rect.setRight(end)
        layouts = style._tab_layout(option)
        if layouts is not None:
            option.text = bar.fontMetrics().elidedText(
                bar.tabText(option.tabIndex), bar.elideMode(), layouts.text.width(),
                Qt.TextFlag.TextShowMnemonic)
    if element != QStyle.ControlElement.CE_TabBarTabShape:
        return _draw_tab_control._rounded_original(style, element, option, painter, widget)
    layouts = style._tab_layout(option)
    if layouts is None:
        return _draw_tab_control._rounded_original(style, element, option, painter, widget)
    if option.shape in _VERTICAL_TAB_SHAPES:
        _draw_tab_rail(option, layouts, painter)
        return
    background = option.palette.window()
    if background.color().alpha():
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(option.rect).adjusted(4, 3, -4, -3), 8, 8)
        painter.restore()
    style._draw_indicator(layouts, option, painter)


def _draw_tab_face(painter, row, notch, accent, foreground, *, selected, hovered):
    left, top, right, bottom = row.left(), row.top(), row.right(), row.bottom()
    mid = row.center().y()
    cut = min(12.0, row.height() * 0.42)
    lip = 4
    face = QPainterPath(QPointF(left + lip, top))
    face.lineTo(right - cut - 2, top)
    face.quadTo(right - cut, top, right - cut + 1, top + 1)
    face.lineTo(right - 1, top + cut - 1)
    face.quadTo(right, top + cut, right, top + cut + 2)
    face.lineTo(right, bottom - lip)
    face.quadTo(right, bottom, right - lip, bottom)
    face.lineTo(left + lip, bottom)
    face.quadTo(left, bottom, left, bottom - lip)
    if notch:
        # The left edge cups the rail node without covering the favicon.
        face.cubicTo(left, bottom - 8, left + notch, mid + 6, left + notch, mid)
        face.cubicTo(left + notch, mid - 6, left, top + 8, left, top + lip)
    else:
        face.lineTo(left, top + lip)
    face.quadTo(left, top, left + lip, top)
    face.closeSubpath()

    if selected:
        enamel = QLinearGradient(row.topLeft(), row.bottomRight())
        enamel.setColorAt(0, _tint(accent, 0.31))
        enamel.setColorAt(0.68, _tint(accent, 0.18))
        enamel.setColorAt(1, _tint(accent, 0.09))
        painter.setBrush(enamel)
        rim = QLinearGradient(row.topLeft(), row.bottomRight())
        rim.setColorAt(0, _tint(accent, 0.72))
        rim.setColorAt(1, _tint(accent, 0.28))
        painter.setPen(QPen(rim, 1))
    else:
        tint = accent if hovered else foreground
        painter.setBrush(_tint(tint, 0.14 if hovered else 0.058))
        painter.setPen(QPen(_tint(tint, 0.37 if hovered else 0.15)))
    painter.drawPath(face)

    if selected:
        # A short inset edge reveals the upper corner's bevel.
        painter.setPen(QPen(_tint(accent, 0.42)))
        painter.drawLine(QPointF(right - cut - 2, top + 3),
                         QPointF(right - 4, top + cut + 1))


def _rail_well(layouts):
    return layouts.icon if layouts.icon.isValid() else layouts.indicator


def _rail_node_at(bar, index):
    option = QStyleOptionTab()
    bar.initStyleOption(option, index)
    layouts = bar._our_style._tab_layout(option)
    if layouts is not None:
        well = _rail_well(layouts)
        if well.isValid():
            return QRectF(well).center()
    return None


def _tab_is_sleeping(tab):
    return getattr(tab, '_zen_discarded', False) or hasattr(tab, '_pinned_restore')


def _rail_trail_root(tab):
    if tab is not None and not tab.data.pinned:
        return getattr(tab, '_zen_trail_root', None)
    return None


def _backtrack_tab(bar):
    marker = getattr(bar, '_zen_backtrack_mark', None)
    return marker.tab if marker is not None else None


def _draw_backtrack_notch(painter, row, accent):
    x, y = row.right() + 1.5, row.center().y()
    notch = QPainterPath(QPointF(x, y - 3.5))
    notch.lineTo(x - 3.5, y)
    notch.lineTo(x, y + 3.5)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(_tint(accent, 0.92), 1.35, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPath(notch)


def _paired(bar, index):
    if not isinstance(bar, QTabBar) or index < 0:
        return False
    splits = getattr(bar.window(), '_zen_splits', None)
    if splits is None:
        return False
    tab = bar._tab_widget().widget(index)
    return tab is not None and splits.partner(tab) is not None


def _draw_pair_mark(painter, x, y, color):
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(color, 1.3))
    painter.drawRoundedRect(QRectF(x, y - 4, 12, 8), 1.8, 1.8)
    painter.drawLine(QPointF(x + 6, y - 3.6), QPointF(x + 6, y + 3.6))
    painter.restore()


@lru_cache(maxsize=2)
def _pin_window(left):
    """Punch the partner's pane out of the shared window; fill the representative's."""
    window = QPainterPath()
    window.addRoundedRect(QRectF(0, 0, 14, 10), 2, 2)
    window.addRoundedRect(QRectF(7 if left else 1.25, 1.25, 5.75, 7.5), .8, .8)
    return window


def _draw_split_pin(painter, row, icon, left, marked, accent):
    # Center the window beside the favicon unless a filing ticket needs the space above it.
    painter.save()
    painter.translate(row.left(), row.top())
    width = max(40, row.width())
    if row.width() < width:
        scale = row.width() / width
        painter.scale(scale, scale)
    if marked:
        _draw_filing_mark(painter, width - 16, 2, accent)
    if icon is None:
        x = (width - 14) // 2
    else:
        x = (width - 36) // 2
        icon.paint(painter, QRect(x, 5, 20, 20))
        x += 22
    painter.translate(x, 16 if marked else 10)
    painter.fillPath(_pin_window(left), accent)
    painter.restore()


def _draw_filing_mark(painter, x, y, accent):
    """A checked ticket; leave the native number, split mark and site icon visible."""
    painter.save()
    painter.translate(x, y)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(accent)
    painter.drawRoundedRect(QRectF(0, 0, 13, 12), 3, 3)
    painter.setPen(QPen(QColor(MainWindow._zen_theme_palette['background']), 1.55,
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(QPointF(3.2, 6.2), QPointF(5.5, 8.4))
    painter.drawLine(QPointF(5.5, 8.4), QPointF(9.8, 3.7))
    painter.restore()


def _draw_tab_address(painter, bar, index, rect, foreground):
    """The command takes the native position, including folded tabs and split mates."""
    painter.save()
    font = QFont(bar.font())
    font.setPixelSize(_TAB_NUMBER_PX)
    font.setWeight(QFont.Weight.Medium)
    painter.setFont(font)
    text = f'{index + 1:02d}'
    width = painter.fontMetrics().horizontalAdvance(text) + 2
    right, cy = rect.right() - 20, rect.center().y()
    label = QRect(right - width + 1, cy - 9, width, 19)
    painter.setPen(_tint(foreground, .94 if index == bar.currentIndex() else .83))
    painter.drawText(label, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), text)
    edge = label.left() - 5
    if _paired(bar, index):
        _draw_pair_mark(painter, edge - 12, cy, foreground)
        edge -= 17
    batch = getattr(bar, '_zen_batch', None)
    if batch is not None and batch.is_marked(bar._tab_widget().widget(index)):
        _draw_filing_mark(painter, edge - 13, cy - 6, QColor(MainWindow._zen_theme_palette['accent']))
        edge -= 17
    painter.restore()
    return edge


def _draw_tab_rail(option, layouts, painter):
    palette = MainWindow._zen_theme_palette
    accent = QColor(palette['accent'])
    foreground = QColor(palette['foreground'])
    selected = bool(option.state & QStyle.StateFlag.State_Selected)
    hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
    bar = option.styleObject
    tabs = bar._tab_widget() if isinstance(bar, QTabBar) else None
    tab = tabs.widget(option.tabIndex) if tabs is not None else None
    rect = QRectF(option.rect)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    row = rect.adjusted(6.5, 3.5, -5.5, -3.5)
    well = _rail_well(layouts)
    center = QRectF(well).center() if well.isValid() else None
    notch = 0
    if center is not None:
        row.setLeft(max(row.left(), center.x() - 5.5))
        notch = min(12.0, max(0, layouts.text.left() - row.left() - 4))
    _draw_tab_face(painter, row, notch, accent, foreground,
                   selected=selected, hovered=hovered)

    if center is not None:
        has_icon = not option.icon.isNull()
        radius = 3.5
        if has_icon:
            radius = min(max(well.width(), well.height()) / 2 + 2, rect.height() / 2 - 2)
        rail = _tint(foreground, 0.27)
        root = _rail_trail_root(tab)
        related = root is not None and root == _rail_trail_root(tabs.currentWidget())
        above = related and root == _rail_trail_root(tabs.widget(option.tabIndex - 1))
        below = related and root == _rail_trail_root(tabs.widget(option.tabIndex + 1))
        position = QStyleOptionTab.TabPosition
        upper = center.y() - radius - 1
        lower = center.y() + radius + 1
        if upper > rect.top() and option.position not in (position.Beginning, position.OnlyOneTab):
            w = 2 if above else 1
            painter.fillRect(QRectF(center.x() - w / 2, rect.top(), w, upper - rect.top()),
                             _tint(accent, 0.8) if above else rail)
        if lower < rect.bottom() and option.position not in (position.End, position.OnlyOneTab):
            w = 2 if below else 1
            painter.fillRect(QRectF(center.x() - w / 2, lower, w, rect.bottom() - lower),
                             _tint(accent, 0.8) if below else rail)

        # Carry the native load/error color on the rail instead of drawing a second marker.
        indicator = option.palette.base().color()
        if not layouts.indicator.isValid() or not indicator.isValid():
            indicator = accent if selected else foreground
        sleeping = _tab_is_sleeping(tab)
        if sleeping:
            pen = QPen(_tint(foreground, 0.78), 1.25)
            pen.setDashPattern([1.0, 2.4])
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        else:
            pen = QPen(_tint(indicator, 0.98 if selected else 0.48), 1.4 if selected else 1)
        painter.setPen(pen)
        painter.setBrush(accent if selected and not has_icon and not sleeping
                         else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(center, radius, radius)
        if related and not selected:
            # Leave the sleep/error ring intact. A crescent still identifies
            # related tabs when unrelated rows separate them on the rail.
            outer = radius + 2.5
            painter.setPen(QPen(accent, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(QRectF(center.x() - outer, center.y() - outer,
                                   outer * 2, outer * 2), 120 * 16, 120 * 16)
    if not selected and tab is not None and _backtrack_tab(bar) is tab:
        _draw_backtrack_notch(painter, row, accent)
    painter.restore()


(_LOOSE_TOP, _SHELF_TAIL, _PIN_GAP, _PIN_HEIGHT,
 _SPACES_HEADER, _FOLDER_HEADER) = MainWindow._zen_rail_metrics
_PIN_PITCH = _PIN_HEIGHT + _PIN_GAP


def _shelf_padding(bar, index):
    spaces = getattr(bar, '_zen_spaces', None)
    if spaces is None:
        if not bar._tab_pinned(index):
            return 0, 0
        return (_LOOSE_TOP if index == 0 else 0,
                _SHELF_TAIL if index + 1 == bar.count() or not bar._tab_pinned(index + 1) else 0)
    # Folder headers borrow native row padding, never tab indexes.
    first_folder = next(iter(spaces.before), -1)
    top = _LOOSE_TOP if index == spaces.first and spaces.loose_total else 0
    if getattr(spaces, 'section_collapsed', False):
        # The closed cabinet needs only its title, after the last loose pin
        # or above the first native band when there are no loose tiles.
        header = _SPACES_HEADER if index == spaces.last else 0
        return (top, header) if spaces.shelf_has_pins else (header, 0)
    if index == first_folder:
        top += _SPACES_HEADER
    top += _FOLDER_HEADER * len(spaces.before.get(index, ()))
    bottom = _SHELF_TAIL + _FOLDER_HEADER * len(spaces.after) if index == spaces.last else 0
    if index == spaces.last and spaces.after and not spaces.before:
        bottom += _SPACES_HEADER  # All folders are empty, below the last loose pin.
    if not getattr(spaces, 'shelf_has_pins', spaces.pin_total):  # A padding host carries the empty shelf.
        return top + bottom, 0
    return top, bottom


def _pin_size(bar, index, size):
    if not bar.vertical or not 0 <= index < bar.count():
        return size
    top, bottom = _shelf_padding(bar, index)
    spaces = getattr(bar, '_zen_spaces', None)
    if (index in getattr(spaces, 'folded_rows', ()) or
            (getattr(spaces, 'focus_root', None) and spaces.outside_focus(index))):
        # setTabVisible(False) switches away from the active page in Qt.
        # Remove only the row height; keep its folder and shelf padding.
        return QSize(size.width(), top + bottom)
    if bar._tab_pinned(index):
        row = getattr(spaces, 'grid', {}).get(index)
        # Each member keeps a native band for scrolling/keyboard focus. The
        # bands sum to exactly one painted row, including a partial final row.
        height = _PIN_PITCH
        if row:
            col = row.index(index)
            height = (_PIN_PITCH * (col + 1)) // len(row) - (_PIN_PITCH * col) // len(row)
        return QSize(size.width(), top + bottom + height)
    delta = top + bottom
    # The native minimumTabSizeHint returns an LRU-cached QSize shared by rows.
    return QSize(size.width(), size.height() + delta) if delta else size


def _tab_size(bar, index):
    return _pin_size(bar, index, _tab_size._rounded_original(bar, index))


def _min_tab_size(bar, index, ellipsis=True):
    return _pin_size(bar, index, _min_tab_size._rounded_original(bar, index, ellipsis))


def _pin_cell(band, y, col, columns):
    inset = 14
    span = band.width() - 2 * inset + _PIN_GAP
    x = span * col // columns
    width = span * (col + 1) // columns - x - _PIN_GAP
    return QRect(band.left() + inset + x, y, max(0, width), _PIN_HEIGHT)


def _viewport(bar):
    if bar.vertical and hasattr(getattr(bar, '_zen_spaces', None), 'visible_indices'):
        return getattr(bar, '_zen_rail_viewport', None)


def _body_band(view, index):
    return view.band(index).translated(0, -view.body_shift())


def _rail_row(bar, index):
    if not 0 <= index < bar.count() or not bar.isTabVisible(index):
        return QRect()
    if not bar.vertical:
        return bar.tabRect(index)
    view = _viewport(bar)
    spaces = getattr(bar, '_zen_spaces', None)
    if getattr(spaces, 'focus_root', None) and spaces.outside_focus(index):
        return QRect()  # A focused folder can borrow a hidden tab's band for headings only.
    if bar._tab_pinned(index):
        if index in getattr(spaces, 'folded_rows', ()):
            return QRect()
        row = getattr(spaces, 'grid', {}).get(index)
        anchor, col = (row[0], row.index(index)) if row else (index, 0)
        if view is None:
            band = bar.tabRect(anchor)
        elif anchor < spaces.loose_total:
            if not view.loose_visible(anchor):
                return QRect()
            band = view.band(anchor).translated(0, -view.loose_shift())
        else:
            band = _body_band(view, anchor)
        return _pin_cell(band, band.top() + _shelf_padding(bar, anchor)[0] + 2,
                         col, getattr(spaces, 'columns', 3))
    top, bottom = _shelf_padding(bar, index)
    band = _body_band(view, index) if view else bar.tabRect(index)
    return band.adjusted(0, top, 0, -bottom)


def _band_at(bar, pos):
    view = _viewport(bar)
    if view is None:
        return bar.tabAt(pos)
    if not bar.rect().contains(pos):
        return -1
    fixed = pos.y() < view.boundary()
    y = pos.y() + (view.loose_shift() if fixed else view.body_shift())
    indices = bar._zen_spaces.visible_indices
    n = bisect_left(indices, y, key=lambda i: view.band(i).bottom())
    if n < len(indices) and view.band(indices[n]).top() <= y:
        return indices[n]
    return -1


def _rail_index(bar, pos):
    """Resolve a point to a tab, never to the native band behind a gutter."""
    native = _band_at(bar, pos)
    if native < 0 or not bar.vertical:
        return native
    spaces = getattr(bar, '_zen_spaces', None)
    view = _viewport(bar)
    if view and (native < spaces.loose_total) != (pos.y() < view.boundary()):
        return -1
    for index in getattr(spaces, 'grid', {}).get(native, (native,)):
        if _rail_row(bar, index).contains(pos):
            return index
    return -1


def _mark_rail_range(bar, batch, end):
    """Add exposed folder rows, not the hidden contents behind their headings."""
    spaces = bar._zen_spaces
    tabs = spaces.tabs
    for tab in (batch.anchor, tabs.currentWidget()):
        if tab is not None and not sip.isdeleted(tab):
            start = tabs.indexOf(tab)
            if not _rail_row(bar, start).isEmpty():
                break
    else:
        start = end
    lo, hi = sorted((start, end))
    indices = spaces.visible_indices
    view = _viewport(bar)
    batch.mark_many(tabs.widget(i) for n in range(bisect_left(indices, lo), bisect_right(indices, hi))
                    if (i := indices[n]) not in spaces.folded_rows and not spaces.outside_focus(i)
                    and (i >= spaces.loose_total or view is None or view.loose_visible(i)))


_PLATFORM_MARKS = {path.stem: path for path in Path(__file__).with_name('tab-logos').glob('*.png')}
_HOST_ALIASES = {'youtu.be': 'youtube.com', 'gist.github.com': 'github.com',
                 'docs.github.com': 'github.com', 'discord.gg': 'discord.com'}
_HOSTED_PLATFORMS = frozenset(('slack.com', 'atlassian.net', 'penpot.app', 'wikipedia.org', 'youtube.com'))


@lru_cache(maxsize=None)
def _platform_mark(name):
    return QIcon(str(_PLATFORM_MARKS[name]))


@lru_cache(maxsize=8)
def _neutral_mark(local_file, ink):
    """A document or globe, never an invented brand or a title initial."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(ink), 4, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if local_file:
        page = QPainterPath(QPointF(14, 6))
        for x, y in ((37, 6), (50, 19), (50, 57), (14, 57)):
            page.lineTo(x, y)
        page.closeSubpath()
        p.drawPath(page)
        p.drawLine(36, 7, 36, 21)
        p.drawLine(36, 21, 49, 21)
        p.drawLine(22, 34, 41, 34)
        p.drawLine(22, 43, 36, 43)
    else:
        p.drawEllipse(QRectF(7, 7, 50, 50))
        p.drawEllipse(QRectF(21, 7, 22, 50))
        p.drawLine(9, 32, 55, 32)
    p.end()
    return QIcon(pixmap)


def _tab_logo(tab, native):
    if not native.isNull():
        return native
    url = _tab_restore_url(tab)
    if url is None:
        url = tab.url()
    scheme = url.scheme()
    if scheme in ('qute', 'about') or url.isEmpty():
        return QGuiApplication.windowIcon()
    if scheme in ('http', 'https'):
        host = url.host().lower().rstrip('.').removeprefix('www.')
        if host == 'qutebrowser.org':
            return QGuiApplication.windowIcon()
        name = _HOST_ALIASES.get(host, host)
        if name not in _PLATFORM_MARKS:
            # Only explicitly hosted platforms inherit a parent mark. Never
            # treat unrelated sites or arbitrary multi-tenant hosts as a brand.
            parent = '.'.join(host.rsplit('.', 2)[-2:])
            if parent in _HOSTED_PLATFORMS:
                name = parent
        if name in _PLATFORM_MARKS:
            return _platform_mark(name)
    return _neutral_mark(url.isLocalFile(), MainWindow._zen_theme_palette['foreground'])


def _tab_style_option(bar, option, index):
    _tab_style_option._rounded_original(bar, option, index)
    if option.icon.isNull() and index >= 0:
        tab = bar._tab_widget().widget(index)
        if tab is not None and tab.data.should_show_icon():
            option.icon = _tab_logo(tab, option.icon)
    if index >= 0 and _viewport(bar) and not bar._tab_pinned(index):
        option.rect = _rail_row(bar, index)


def _tint(color, alpha):
    tint = QColor(color)
    tint.setAlphaF(alpha)
    return tint


def _folder_lines(bar, spaces, top, bottom):
    """Only headers intersecting this vertical interval, in live bar coordinates."""
    view = _viewport(bar)
    if view is None:
        return
    top = max(top, view.boundary())
    if top > bottom:
        return
    def lines(entries, rect, y):
        first = max(0, (top - y) // _FOLDER_HEADER)
        stop = min(len(entries), (bottom - y) // _FOLDER_HEADER + 1)
        for offset in range(first, stop):
            name, count = entries[offset]
            yield name, count, QRect(rect.left() + 9, y + offset * _FOLDER_HEADER,
                                     max(0, rect.width() - 18), _FOLDER_HEADER)

    anchors = spaces.header_anchors
    start = view.heading_strip_top

    def end(index):
        return start(index, _body_band(view, index)) + _FOLDER_HEADER * len(spaces.before[index])

    for n in range(bisect_right(anchors, top, key=end), len(anchors)):
        index = anchors[n]
        rect = _body_band(view, index)
        y = start(index, rect)
        if y > bottom:
            break
        yield from lines(spaces.before[index], rect, y)
    if spaces.after and spaces.last >= 0:
        rect = _body_band(view, spaces.last)
        yield from lines(spaces.after, rect, start(None, rect))


def _folder_hit(bar, pos):
    spaces = getattr(bar, '_zen_spaces', None)
    if bar.vertical and spaces is not None:
        return next((entry for entry in _folder_lines(bar, spaces, pos.y(), pos.y())
                     if entry[2].contains(pos)), None)


def _folder_at(bar, pos):
    hit = _folder_hit(bar, pos)
    return hit[0] if hit else None


def _draw_folder_icon(painter, x, y, accent, paper, folded):
    """A tabbed back, paper edge and projecting lip; a shut file has a flat face."""
    painter.save()
    painter.translate(x, y)
    pen = QPen(accent, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    back = QPainterPath(QPointF(1, 13))
    back.lineTo(1, 1)
    back.quadTo(1, 0, 2, 0)
    back.lineTo(7, 0)
    back.lineTo(9, 2)
    back.lineTo(17, 2)
    back.quadTo(18, 2, 18, 3)
    back.lineTo(18, 13)
    back.closeSubpath()
    painter.setBrush(_tint(accent, .19))
    painter.drawPath(back)
    if not folded:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(paper)
        painter.drawRoundedRect(QRectF(3.5, 3.5, 12.5, 6), 1, 1)
    lip = QPainterPath(QPointF(1.5, 13))
    lip.lineTo(3 if folded else 4.5, 4.5 if folded else 7)
    lip.lineTo(18 if folded else 20, 4.5 if folded else 7)
    lip.lineTo(17.5, 13)
    lip.closeSubpath()
    painter.setPen(pen)
    painter.setBrush(accent)
    painter.drawPath(lip)
    painter.restore()


def _folder_font(base):
    font = QFont(base)
    font.setWeight(QFont.Weight.DemiBold)
    font.setPixelSize(12)
    return font


def _folder_badge(line, number, metrics):
    width = max(16, metrics.horizontalAdvance(number) + 7)
    compact = line.width() < width + 84
    return QRect(line.right() - width - (5 if compact else 20), line.center().y() - 8, width, 16), compact


def _folder_speaker(bar, name, badge, folded):
    sound = getattr(bar, '_zen_sound', None)
    if folded and sound is not None and sound.has_sound(name):
        return QRect(badge.left() - 18, badge.top(), 16, badge.height())


def _draw_folder_speaker(painter, rect, accent):
    painter.save()
    painter.translate(rect.topLeft())
    horn = QPainterPath(QPointF(2, 6))
    horn.lineTo(5, 6)
    horn.lineTo(9, 3)
    horn.lineTo(9, 13)
    horn.lineTo(5, 10)
    horn.lineTo(2, 10)
    horn.closeSubpath()
    painter.fillPath(horn, accent)
    wave = QPainterPath(QPointF(11.5, 4.5))
    wave.quadTo(15.5, 8, 11.5, 11.5)
    painter.strokePath(wave, QPen(accent, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.restore()


def _folder_part(bar, hit, pos):
    name, count, line = hit
    if bar._zen_spaces.is_folded(name):
        badge, _ = _folder_badge(line, str(count), QFontMetrics(_folder_font(bar.font()), bar))
        if badge.contains(pos):
            return 'count', badge
        speaker = _folder_speaker(bar, name, badge, True)
        if speaker is not None and speaker.contains(pos):
            return 'sound', speaker
    return 'heading', line


def _closed_badge_at(bar, pos):
    hit = _folder_hit(bar, pos)
    if hit is not None and _folder_part(bar, hit, pos)[0] == 'count':
        return hit[0]


def _folder_click_target(bar, pos):
    hit = _folder_hit(bar, pos)
    if hit is not None:
        return hit[0], _folder_part(bar, hit, pos)[0] == 'sound'


def _paint_folders(painter, bar, region, spaces, accent, foreground, small_font):
    painter.save()
    painter.setFont(_folder_font(small_font))
    metrics = painter.fontMetrics()

    current = spaces.tabs.currentWidget()
    active = spaces.visible_owner.get(spaces.name_of(current)) if current is not None else None
    focus = getattr(spaces, 'focus_root', None)
    base_depth = spaces.heading_info[focus][1] if focus else 0
    damage = region.boundingRect()
    for name, count, line in _folder_lines(bar, spaces, damage.top(), damage.bottom()):
        if not region.intersects(line):
            continue
        folded = spaces.is_folded(name)
        if name == active:
            painter.setBrush(_tint(accent, 0.17 if folded else 0.11))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(line.adjusted(3, 2, -3, -2)), 5, 5)
        label, depth = spaces.heading_info[name]
        depth -= base_depth
        number = str(count)
        badge, compact = _folder_badge(line, number, metrics)
        speaker = _folder_speaker(bar, name, badge, folded)
        # Keep the badge and a readable label even in a deep tree. The whole
        # row remains clickable; neither nesting nor narrow mode shrinks tiles.
        text_left = 30 if compact else 36
        text_right = badge.width() + (9 if compact else 24)
        if speaker is not None:
            text_right = line.right() - speaker.left() + 4
        indent = min(11 * depth, max(0, line.width() - text_left - text_right - 32))
        x = line.left() + (6 if compact else 8) + indent
        cy = line.center().y()
        icon_fits = speaker is None or x + 19 < speaker.left()
        if depth and icon_fits:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_tint(accent, .48), 1))
            branch = QPainterPath(QPointF(x - 5, cy - 7))
            branch.lineTo(x - 5, cy - 2)
            branch.quadTo(x - 5, cy, x - 3, cy)
            branch.lineTo(x - 1, cy)
            painter.drawPath(branch)
        if icon_fits:
            _draw_folder_icon(painter, x, cy - 6.5, accent, foreground, folded)
        if speaker is not None:
            _draw_folder_speaker(painter, speaker, accent)
        x = line.right() - (0 if compact else 15)
        if not compact and name != focus:
            ink = QPen(accent, 1.35, Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(ink)
            chevron = QPainterPath()
            if folded:
                chevron.moveTo(x + 1, cy - 3)
                chevron.lineTo(x + 4, cy)
                chevron.lineTo(x + 1, cy + 3)
            else:
                chevron.moveTo(x, cy - 2)
                chevron.lineTo(x + 3, cy + 1)
                chevron.lineTo(x + 6, cy - 2)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(chevron)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint(accent, .10))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(foreground)
        painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), number)
        text = line.adjusted(text_left + indent, 0, -text_right, 0)
        painter.drawText(text, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         metrics.elidedText(label, Qt.TextElideMode.ElideRight, max(0, text.width())))
    painter.restore()


_Stop = namedtuple('_Stop', 'path label x width')
_DISCLOSURE_PITCH = 14  # Space between station labels and the trailing fold chevron.


def _station_layout(width, count, path, font, headings, focus):
    """Keep the leaf and the fitting suffix of its ancestors, with their original paths."""
    root_font = QFont(font)
    root_font.setPixelSize(13)
    root_font.setWeight(QFont.Weight.DemiBold)
    label_font = QFont(font)
    label_font.setPixelSize(11)
    root_fm, fm = QFontMetrics(root_font), QFontMetrics(label_font)
    # Spend surplus width on the paper margins, not the compact leaf's text.
    left = min(22, max(14, (width - 88) // 2))
    right = width - left - _DISCLOSURE_PITCH
    span = max(0, right - left)
    root = '‹ Spaces' if focus else 'Spaces'
    root_width = root_fm.horizontalAdvance(root) + 1
    tally = '' if path else f'{count:02d}'
    if not path:
        root = root_fm.elidedText(root, Qt.TextElideMode.ElideRight,
                                  max(0, span - fm.horizontalAdvance(tally) - 6))
    elif span - root_width - 8 < min(27, fm.horizontalAdvance(headings[path][0])):
        root = '‹' if focus else ''  # Keep the way out even on a narrow rail.
    root_width = max(9, root_fm.horizontalAdvance(root) + 1)
    stops = [_Stop('/' if focus else '', root, left, root_width)]
    room = span - root_width - 8
    if path and room >= 9:
        leaf = fm.elidedText(headings[path][0], Qt.TextElideMode.ElideMiddle, room)
        labels = [(path, leaf, max(9, fm.horizontalAdvance(leaf) + 1))]
        used = labels[0][2]
        while path != focus and (parent := path.rpartition('/')[0]):
            label = headings[parent][0]
            w = max(9, fm.horizontalAdvance(label) + 1)
            if used + 8 + w > room:
                break
            labels.append((parent, label, w))
            path = parent
            used += 8 + w
        gap = 8 + min(30, max(0, room - used) / len(labels))
        x = left + root_width
        for path, label, w in reversed(labels):
            x += gap
            stops.append(_Stop(path, label, x, w))
            x += w
    return root_font, label_font, stops, tally


class _StationButton(QToolButton):
    """Accessible target over the shared painted name and dot, not over the track."""

    def __init__(self, stations):
        super().__init__(stations.view.bar)
        self.stations = stations
        self.path = None
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # A pointer click leaves keyboard focus alone.
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.installEventFilter(stations.view)  # Wheel remains rail scrolling even over a station.
        self.clicked.connect(self._activate)

    def _activate(self):
        if self.path == '/':
            self.stations.view.bar._zen_spaces.leave_focus()
        else:
            self.stations.view.scroll_to_station(self.path)

    def mousePressEvent(self, event):
        self.stations.cancel_press()
        if event.button() == event.buttons() == Qt.MouseButton.LeftButton:
            self.stations.pressed = self
            self._origin = event.position().toPoint()
            self.setDown(True)
        event.accept()  # Never propagate a non-left press into the native tab behind us.

    def mouseDoubleClickEvent(self, event):
        self.stations.cancel_press()
        event.accept()

    def _inside_click(self, event):
        pos = event.position().toPoint()
        return (self.rect().contains(pos) and
                (pos - self._origin).manhattanLength() < QGuiApplication.styleHints().startDragDistance())

    def mouseMoveEvent(self, event):
        if self.stations.pressed is self and not self._inside_click(event):
            self.stations.cancel_press()
        event.accept()

    def mouseReleaseEvent(self, event):
        activate = (self.stations.pressed is self and event.button() == Qt.MouseButton.LeftButton
                    and self._inside_click(event))
        self.stations.cancel_press()
        event.accept()
        if activate:
            self.click()

    def event(self, event):
        if (event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate, QEvent.Type.Hide)
                and self.stations.pressed is self):
            self.stations.cancel_press()
        return super().event(event)

    def paintEvent(self, _event):
        if self.underMouse() or self.hasFocus() or self.isDown():
            accent = QColor(MainWindow._zen_theme_palette['accent'])
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(_tint(accent, .20 if self.isDown() else .09))
            p.setPen(QPen(_tint(accent, .85 if self.hasFocus() else .50), 1))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 4, 4)
            p.end()


class _SectionDisclosure(_StationButton):
    def _activate(self):
        self.stations.view.bar._zen_spaces.toggle_section()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(MainWindow._zen_theme_palette['accent']), 1.6,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.translate(self.width() - 8., self.height() / 2.)
        if self.isChecked():
            p.rotate(-90)  # Closed points into the section; open points down.
        tip = QPainterPath(QPointF(-3.5, -1.5))
        tip.lineTo(0, 2.)
        tip.lineTo(3.5, -1.5)
        p.drawPath(tip)
        p.end()


class _StationControls:
    """Pool just the visible stops. Re-layout on route/geometry changes, not animation frames."""

    label_top = 16
    label_height = 17
    track_y = 39.5

    def __init__(self, view):
        self.view = view
        self.buttons = []
        self.pressed = self.face = self._key = None
        self.disclosure = _SectionDisclosure(self)
        self.disclosure.setCheckable(True)
        self.disclosure.hide()
        self.place()

    def cancel_press(self):
        if self.pressed is not None:
            self.pressed.setDown(False)
            self.pressed = None

    def place(self):
        view, bar = self.view, self.view.bar
        spaces = getattr(bar, '_zen_spaces', None)
        shown = bar.vertical and spaces is not None and spaces.names and 0 <= spaces.last < bar.count()
        focus = getattr(spaces, 'focus_root', None)
        route = view.route
        if focus and route != focus and not route.startswith(focus + '/'):
            route = focus
        collapsed = getattr(spaces, 'section_collapsed', False)
        key = (bar.width(), len(spaces.names), route, bar.font(), view.cabinet_top(), focus, collapsed) if shown else None
        if key == self._key:
            return
        self._key = key
        self.cancel_press()
        stops = ()
        if key is not None:
            self.face = _station_layout(*key[:4], spaces.heading_info, focus)
            stops = self.face[2]
            _, font, _, tally = self.face
            right = bar.width() - stops[0].x + 3
            width = _DISCLOSURE_PITCH + 6 + (QFontMetrics(font).horizontalAdvance(tally) + 3 if tally else 0)
            self.disclosure.setGeometry(right - width, view.cabinet_top() + self.label_top - 3,
                                        width, self.label_height + 6)
            self.disclosure.setChecked(collapsed)
            action = 'Expand Spaces' if collapsed else 'Collapse Spaces'
            self.disclosure.setAccessibleName(action)
            self.disclosure.setToolTip(action + ' (:space-toggle)')
            self.disclosure.show()
        else:
            self.face = None
            self.disclosure.hide()
        for i, stop in enumerate(stops):
            if i == len(self.buttons):
                self.buttons.append(_StationButton(self))
            button = self.buttons[i]
            if stop.path != button.path:
                button.path = stop.path
                exiting = stop.path == '/'
                name = ('Exit folder focus' if exiting else 'Scroll to ' +
                        (spaces.heading_info[stop.path][0] if stop.path else 'top of rail'))
                button.setAccessibleName(name)
                button.setAccessibleDescription('Restore the full sidebar' if exiting else stop.path)
                button.setToolTip('Return to all spaces (Esc)' if exiting else '')
            hit_top = self.label_top - 2 if stop.label else int(self.track_y) - 4
            button.setGeometry(round(stop.x) - 2, view.cabinet_top() + hit_top,
                               stop.width + 4, int(self.track_y) + 5 - hit_top)
            button.show()
        for button in self.buttons[len(stops):]:
            button.hide()

    def dispose(self):
        self.cancel_press()
        self.disclosure.hide()
        self.disclosure.deleteLater()
        for button in self.buttons:
            button.hide()
            button.deleteLater()


@lru_cache(maxsize=256)
def _folder_leaf(l, r, shoulder, floor, flex):
    """The cut edge bows towards the index tab; the foot stays in its dock."""
    width = r - l
    radius = min(3.5, width * .055)
    shoulder -= 1.05 * flex
    rise = min(6. + .65 * flex, width * .075)
    shoulder_end = l + min(78. + 2.4 * flex, width * .36 + flex)
    y = shoulder - rise
    path = QPainterPath(QPointF(l, floor))
    path.lineTo(l, y + radius)
    path.quadTo(l, y, l + radius, y)
    path.lineTo(shoulder_end - radius, y)
    path.cubicTo(shoulder_end + 1, y, shoulder_end + rise, shoulder, shoulder_end + rise + radius, shoulder)
    path.lineTo(r - radius, shoulder)
    path.quadTo(r, shoulder, r, shoulder + radius)
    path.lineTo(r, floor)
    return path  # Brush closes the foot; the pen leaves it to the dock.


def _back_pages(p, l, r, front, depth, flex, paper, edge):
    # One permanent flyleaf. Each passed row slips a sheet in at the front;
    # beyond four exposed edges the oldest slips out at the back. No history,
    # timer or extra layout height, even thousands of tabs into the rail.
    depth += 1
    whole = int(depth)
    p.setBrush(paper)
    for i in range(max(0, whole - 4), whole + bool(depth > whole)):
        age = depth - i
        fade = min(1., 5. - age)
        if fade <= 0:
            continue
        # Spacing contracts into the distance. The nearest sheet takes up
        # the cover's bend; the others are held flatter by the stack.
        inset = age * (3.05 - .09 * age)
        x, end = l + inset, r - inset
        if end - x < 14:
            continue
        y = front - age * (2.1 - .065 * age)
        page = _folder_leaf(x, end, y, front + 4, flex / (1. + age))
        if fade < 1.:
            p.setOpacity(fade)  # Fade the paper itself as well as its rim.
        p.setPen(QPen(_tint(edge, .63 - age * .064), .85))
        p.drawPath(page)
        if fade < 1.:
            p.setOpacity(1.)


def _draw_switchyard(p, bar, view, count, palette, accent, foreground):
    """Draw the shared station track under the individual native click targets."""
    width, top = bar.width(), view.cabinet_top()
    l, r, front = 7.5, width - 7.5, top + 14.
    if r <= l or view.stations is None or view.stations.face is None:
        return
    root_font, label_font, stops, tally = view.stations.face
    paper = QColor(palette['lighter_background'])
    p.save()
    # Geometry, not a clock: reversing a row retraces its bend. In reduced
    # motion depth is integral, so the face never flexes between sheets.
    phase = view.stack_depth % 1.
    flex = (4. * phase * (1. - phase)) ** 2
    _back_pages(p, l, r, front, view.stack_depth, flex, paper.darker(108), foreground)
    cover = _folder_leaf(l, r, front, view.boundary() - 3, flex)
    p.strokePath(cover, QPen(_tint(QColor(palette['background']).darker(135), .50), 2.25))
    p.setBrush(paper)
    p.setPen(QPen(_tint(foreground, .40), .9))
    p.drawPath(cover)

    inset = stops[0].x
    left, right = inset + 4.5, max(inset + 4.5, width - inset)
    y = top + view.stations.track_y
    label_top = top + view.stations.label_top
    label_height = view.stations.label_height
    p.setPen(QPen(_tint(foreground, .44), 1.))
    p.drawLine(QPointF(left - 3, y), QPointF(right, y))
    if not tally:
        p.setPen(QPen(accent, 1.35))
        p.drawLine(QPointF(left, y), QPointF(min(stops[-1].x + 4.5, right), y))
    align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    for i, (_, label, x, w) in enumerate(stops):
        current = i == len(stops) - 1
        p.setFont(label_font if i else root_font)
        p.setPen(foreground if current or not i else _tint(foreground, .84))
        if label:
            p.drawText(QRectF(x, label_top, w + 1, label_height), align, label)
        p.setPen(QPen(accent, 1.2))
        p.setBrush(accent if current else paper)
        p.drawEllipse(QPointF(min(x + 4.5, right), y), 2.6, 2.6)
    if tally:
        p.setFont(label_font)
        p.setPen(foreground)
        p.drawText(QRectF(inset, label_top, right - inset - _DISCLOSURE_PITCH, label_height),
                   int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), tally)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_tint(accent, .80))
        # Count stays exact even when only a handful of dots fit.
        dots = min(count, 5, max(0, int((right - left - stops[0].width) // 9)))
        for i in range(dots):
            p.drawEllipse(QPointF(right - 1.5 - 9 * i, y), 1.35, 1.35)
    p.restore()


def _damage_tiles(bar, spaces, view, damage, start, stop, shift):
    """Binary search one monotone slice: loose pins or the scrollable folder tiles."""
    rows = spaces.paint_rows

    def tile_top(entry):
        anchor = entry[0][0]
        return view.band(anchor).top() + _shelf_padding(bar, anchor)[0] + 2 - shift

    start = bisect_left(rows, damage.top() - _PIN_HEIGHT + 1, start, stop, key=tile_top)
    for n in range(start, stop):
        members, ordinal = rows[n]
        y = tile_top(rows[n])
        if y > damage.bottom():
            break
        band = view.band(members[0])
        for col, index in enumerate(members):
            yield index, ordinal + col, _pin_cell(band, y, col, spaces.columns)


def _first_body_item(bar):
    """First painted heading, grid row or regular tab touching the scrollable area."""
    view, spaces = _viewport(bar), bar._zen_spaces
    top, end = view.boundary(), bar.height() - 1
    heading = next(_folder_lines(bar, spaces, top, end), None)
    if heading is not None:
        end = heading[2].top() - 1  # Only look for tabs above this heading.
    if top <= end:
        damage = QRect(0, top, bar.width(), end - top + 1)
        tile = next(_damage_tiles(bar, spaces, view, damage, spaces.loose_rows,
                                  len(spaces.paint_rows), view.body_shift()), None)
        if tile is not None:
            return spaces.tabs.widget(tile[0]), tile[2].top() - top
        indices = spaces.visible_indices
        n = bisect_left(indices, top + view.body_shift(), bisect_left(indices, spaces.pin_total),
                        key=lambda i: view.band(i).bottom())
        if n < len(indices):
            rect = _rail_row(bar, indices[n])
            if not rect.isEmpty() and rect.top() <= end:
                return spaces.tabs.widget(indices[n]), rect.top() - top
    if heading is not None:
        return heading[0], heading[2].top() - top


def _smooth(t):
    t = max(0., min(1., t))
    return t * t * (3 - 2 * t)


def _return_phase(rect, boundary):
    # Progress belongs to the card straddling the divider, not to a timer.
    return (boundary - rect.top()) / rect.height()


def _draw_return_card(painter, bar, opt, phase):
    t = _smooth(phase)
    rect = opt.rect
    center = QRectF(rect).center()
    layout = bar._our_style._tab_layout(opt)
    well = _rail_well(layout) if layout is not None else QRect()
    x = QRectF(well).center().x() if well.isValid() else center.x()
    sy = 1 - .94 * t
    # Foreshorten the native face, number, title and icon together. Its
    # transformed bounds stay inside the original hit, drag and damage band.
    painter.save()
    painter.translate(x, center.y() + (1 - sy) * min(9., rect.height() * .26))
    painter.scale(1 - .06 * t, sy)
    painter.translate(-x, -center.y())
    painter.setOpacity(1 - .98 * _smooth((phase - .14) / .62))
    bar._our_style.drawControl(QStyle.ControlElement.CE_TabBarTab, opt, painter, bar)
    painter.restore()


@lru_cache(maxsize=12)
def _thread_track(dx):
    # Start on the actual tab spine (which moves when favicons are hidden).
    # Finish vertically inside the inlet, directly under the Spaces station.
    path = QPainterPath(QPointF(dx, 10))
    path.cubicTo(dx, 4, 0, 1, 0, -5)
    path.lineTo(0, -15)
    return path


_LIP_STEPS = 64  # About an eighth of a logical pixel per step at the crest.


@lru_cache(maxsize=2 * (_LIP_STEPS + 1))
def _lip_paths(width, port, pose):
    """Flat when shut; two curved lips part only where a row enters the rail."""
    l, r = 7.5, width - 7.5
    corner = min(5., (r - l) / 8)
    t = pose / _LIP_STEPS
    # Tension spreads sideways from the spine as the paper lifts; the
    # rest of the edge stays on its sill, right down to the last frame.
    a = max(l + corner, port - (12. + 7. * t))
    b = min(r - corner, port + (19. + 13. * t))
    reach = min(1., (port - a) / 12, (b - port) / 18)
    sill = -.5

    def leaf(y, half_width):
        left = port - half_width * reach
        right = port + half_width * reach
        path = QPainterPath(QPointF(a, sill))
        path.cubicTo(a + (left - a) * .57, sill, left - (left - a) * .38, y, left, y)
        path.lineTo(right, y)
        path.cubicTo(right + (b - right) * .38, y, b - (b - right) * .57, sill, b, sill)
        return path

    front = leaf(sill - 7.9 * reach * t, 1.3 * t)
    back = pocket = None
    if pose:
        back = leaf(sill + 2. * reach * t, 3. + 2. * t)
        pocket = QPainterPath(front)
        pocket.connectPath(back.toReversed())
        pocket.closeSubpath()
    rim = QPainterPath(QPointF(l, sill - corner))
    rim.quadTo(l, sill, l + corner, sill)
    rim.connectPath(front)
    rim.lineTo(r - corner, sill)
    rim.quadTo(r, sill, r, sill - corner)
    face = QPainterPath(rim)
    face.lineTo(r, -9)
    face.lineTo(l, -9)
    face.closeSubpath()
    opening = QPainterPath(rim)
    opening.lineTo(r, 24)
    opening.lineTo(l, 24)
    opening.closeSubpath()
    return rim, face, opening, pocket, back


@lru_cache(maxsize=8)
def _inlet_ink(background, foreground, accent, port):
    shadow = QLinearGradient(0, -6, 0, 4.5)
    shade = QColor(background).darker(145)
    shadow.setColorAt(0, _tint(shade, .46))
    shadow.setColorAt(.62, _tint(shade, .18))
    shadow.setColorAt(1, _tint(shade, 0))
    glint = QLinearGradient(port - 14, 0, port + 14, 0)
    edge = _tint(QColor(foreground), .33)
    light = QColor(accent)
    glint.setColorAt(0, _tint(light, 0))
    glint.setColorAt(.5, _tint(light, .76))
    glint.setColorAt(1, _tint(light, 0))
    lining = QLinearGradient(0, -8, 0, 4.5)
    lining.setColorAt(0, shade)
    lining.setColorAt(1, QColor(background))
    return shadow, QPen(glint, 1.), lining, QPen(_tint(QColor(accent), .50), .9), QPen(edge, 1.)


def _draw_return(painter, bar, spaces, view, accent, animated):
    width = bar.width()
    stations = view.stations
    if width <= 15 or stations is None or not stations.face:
        return
    boundary = view.boundary()
    x, phase, height = 0., 0., 0
    if animated and not getattr(spaces, 'focus_root', None):
        indices = spaces.visible_indices
        first = bisect_left(indices, spaces.pin_total)
        stop = len(indices)
        if stop and indices[-1] >= bar.count():
            stop = bisect_left(indices, bar.count(), first)
        n = bisect_left(indices, boundary + view.body_shift(), first, stop,
                        key=lambda i: view.band(i).bottom())
        if n < stop:
            index = indices[n]
            rect = _rail_row(bar, index)
            if rect.top() < boundary <= rect.bottom():
                node = _rail_node_at(bar, index)
                if node is not None:
                    x, phase, height = node.x(), _return_phase(rect, boundary), rect.height()
    # Anchor the receiver to the fixed origin dot, not the scrolled row. Its
    # sides still fit when the rail retracts or the text gives way to dots.
    inset = 7.5 + min(5., (width - 15) / 8)
    port = max(inset, min(stations.face[2][0].x + 4.5, width - inset))
    # Geometry owns the folded card and backing. Only the mouth settles shut
    # at rest, even if that same card is still halfway through the seam.
    progress = view.stack_depth % 1 if animated else 0.
    lift = _smooth((progress - .02) / .47) * _smooth((1. - progress) / .40)
    pose = round(_LIP_STEPS * view.inlet_activity * lift)
    rim, face, opening, pocket, back = _lip_paths(width, port, pose)
    paper = MainWindow._zen_theme_palette
    shadow, rim_pen, lining, back_pen, shut_pen = _inlet_ink(
        paper['background'], paper['foreground'], paper['accent'], port)
    painter.save()
    painter.translate(0, boundary)
    painter.fillPath(face, QColor(paper['lighter_background']))
    painter.save()
    painter.setClipPath(opening, Qt.ClipOperation.IntersectClip)
    painter.fillRect(QRectF(7.5, -9, width - 15, 9), QColor(paper['background']))
    painter.fillRect(QRectF(7.5, -9, width - 15, 13.5), shadow)
    if pocket is not None:
        painter.fillPath(pocket, lining)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(back_pen)
        painter.drawPath(back)
    if 0 < phase < 1:
        u = max(0., min(1., (phase - .24) / .76))
        painter.translate(port, 0)
        turn = _smooth(u * 4)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if turn < 1:
            ink = _smooth(phase / .32) * (1 - turn)
            center = QPointF(x - port, (.5 - phase) * height + min(9., height * .26) * .94 * _smooth(phase))
            painter.setPen(QPen(_tint(accent, ink), 1.35))
            painter.drawEllipse(center, 8 - 4 * _smooth(phase / .38), 7 - 6 * _smooth(phase / .38))
        if u:
            # The same opening that reveals the card masks the travelling thread.
            track = _thread_track(x - port)
            tail = u - (.09 + .18 * turn)
            start = track.pointAtPercent(tail) if tail >= 0 else QPointF(x - port, 10 - 24 * tail)
            thread = QPainterPath(start)
            thread.quadTo(track.pointAtPercent(max(0., (tail + u) / 2)), track.pointAtPercent(u))
            painter.setPen(QPen(_tint(accent, min(1., turn * 1.4)), 1.65,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(thread)
    painter.restore()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(shut_pen)
    painter.drawPath(rim)
    if pose:
        # A grazing highlight follows the curled edge, not the whole track.
        painter.setOpacity(pose / _LIP_STEPS)
        painter.setPen(rim_pen)
        painter.drawPath(rim)
    painter.restore()


def _paint_regular(painter, bar, spaces, view, region, hover_tab, animated):
    indices = spaces.visible_indices
    damage = region.boundingRect()
    shift = view.body_shift()
    # Hidden split partners have no band. Start at the first damaged regular
    # band rather than walking the entire tab list on each animation frame.
    start = bisect_left(indices, spaces.pin_total)
    start = bisect_left(indices, damage.top() + shift, start, key=lambda i: view.band(i).bottom())
    for n in range(start, len(indices)):
        i = indices[n]
        if not 0 <= i < bar.count():
            break  # Qt removed a row ahead of the queued regroup.
        rect = _rail_row(bar, i)
        if rect.top() > damage.bottom():
            break
        if rect.isEmpty() or not region.intersects(rect) or bar._tab_pinned(i):
            continue
        opt = QStyleOptionTab()
        bar.initStyleOption(opt, i)
        opt.state &= ~QStyle.StateFlag.State_MouseOver
        if hover_tab is not None and spaces.tabs.widget(i) is hover_tab:
            opt.state |= QStyle.StateFlag.State_MouseOver
        key = 'colors.tabs.' + ('selected.' if i == bar.currentIndex() else '')
        key += 'odd' if (i + 1) % 2 else 'even'
        opt.palette.setColor(QPalette.ColorRole.Window, runtime_config.cache[key + '.bg'])
        opt.palette.setColor(QPalette.ColorRole.WindowText, runtime_config.cache[key + '.fg'])
        opt.palette.setColor(QPalette.ColorRole.Base, bar.tab_indicator_color(i))
        if animated and rect.top() < view.boundary() <= rect.bottom():
            _draw_return_card(painter, bar, opt, _return_phase(rect, view.boundary()))
        else:
            bar._our_style.drawControl(QStyle.ControlElement.CE_TabBarTab, opt, painter, bar)


def _paint_tabs(bar, event):
    view = _viewport(bar)
    if view is None:
        _paint_tabs._rounded_original(bar, event)
        return
    spaces = bar._zen_spaces
    region = event.region()
    boundary = view.boundary()
    body = region.intersected(QRect(0, boundary, bar.width(), max(0, bar.height() - boundary)))
    fixed = region.intersected(QRect(0, 0, bar.width(), boundary))
    palette = MainWindow._zen_theme_palette
    accent, foreground = QColor(palette['accent']), QColor(palette['foreground'])
    painter = QPainter(bar)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    hover_tab = getattr(getattr(bar, '_zen_tab_peek', None), 'hover_tab', None)
    cabinet_visible = bool(spaces.names and 0 <= spaces.last < bar.count())
    animated = cabinet_visible and view._drawn > 0 and view._preference and view._preference.enabled
    if cabinet_visible:
        top = view.cabinet_top()
        if not body.isEmpty():
            last = _body_band(view, spaces.last)
            end = (last.bottom() + 1 if getattr(spaces, 'shelf_has_pins', spaces.pin_total) else
                   last.top() + _shelf_padding(bar, spaces.last)[0])
            if end > boundary:
                # Only the header changes identity; keep the original folder
                # tray and its rounded foot underneath the scrollable tiles.
                painter.save()
                painter.setClipRegion(body)
                painter.setPen(QPen(_tint(accent, .49)))
                painter.setBrush(QColor(palette['lighter_background']))
                painter.drawRoundedRect(QRectF(7.5, boundary - 8, max(0, bar.width() - 15),
                                               max(0, end - boundary - .5)), 7, 7)
                painter.restore()
            focus = getattr(spaces, 'focus_root', None)
            if focus and not spaces.counts[focus] and len(spaces.heading_slots) == 1:
                hint = QRect(22, end + 4, max(0, bar.width() - 44), 22)
                if body.intersects(hint):
                    painter.setPen(_tint(foreground, .78))
                    painter.drawText(hint, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                     painter.fontMetrics().elidedText('No pins in this folder',
                                                                      Qt.TextElideMode.ElideRight, hint.width()))
        header = QRect(0, top, bar.width(), boundary - top)
        if fixed.intersects(header):
            painter.save()
            painter.setClipRect(header)
            _draw_switchyard(painter, bar, view, len(spaces.names), palette, accent, foreground)
            painter.restore()
    if not body.isEmpty():
        painter.setClipRegion(body)
        if not getattr(spaces, 'focus_root', None):
            _paint_regular(painter, bar, spaces, view, body, hover_tab, animated)
        if spaces.names:
            small_font = QFont(bar.font())
            small_font.setPixelSize(11)
            _paint_folders(painter, bar, body, spaces, accent, foreground, small_font)
        _paint_tiles(painter, bar, spaces, view, body, hover_tab, accent, foreground,
                     spaces.loose_rows, len(spaces.paint_rows), view.body_shift())
    if not fixed.isEmpty():
        painter.setClipRegion(fixed)
        _paint_tiles(painter, bar, spaces, view, fixed, hover_tab, accent, foreground,
                     *view.loose_range(), view.loose_shift())
    if cabinet_visible and region.intersects(QRect(0, view.fold_top(), bar.width(), boundary + 24 - view.fold_top())):
        painter.setClipRegion(region)
        _draw_return(painter, bar, spaces, view, accent, animated)
    painter.end()


def _paint_tiles(painter, bar, spaces, view, region, hover_tab, accent, foreground, start, stop, shift):
    if start >= stop:
        return
    icons = qconfig.get('tabs.favicons.show') != 'never'
    target = _backtrack_tab(bar)
    if target is not None and not target.data.pinned:
        target = None
    tabs = bar._tab_widget()
    splits = getattr(bar.window(), '_zen_splits', None)
    batch = getattr(bar, '_zen_batch', None)
    current = bar.currentIndex()
    guide = getattr(bar, '_zen_rail_drop_guide', None)
    lifted = guide._tab if guide is not None and guide._dragging and guide._pinned_drag else None
    number_font = QFont(bar.font())
    number_font.setPixelSize(_TAB_NUMBER_PX)
    number_font.setWeight(QFont.Weight.Medium)
    painter.setFont(number_font)
    for index, ordinal_index, row in _damage_tiles(bar, spaces, view, region.boundingRect(), start, stop, shift):
        previous = target is not None and tabs.widget(index) is target and index != current
        # The backtrack notch projects just past the tile's right edge.
        if not region.intersects(row.adjusted(0, 0, 3, 0) if previous else row):
            continue
        if index >= bar.count() or not bar.isTabVisible(index) or not bar._tab_pinned(index):
            continue  # A native move/removal can precede the queued layout refresh.
        tab = tabs.widget(index)
        dimmed = lifted is not None and tab is lifted
        if dimmed:
            painter.save()
            painter.setOpacity(.38)
        selected = index == current
        hovered = hover_tab is not None and tab is hover_tab
        face = QRectF(row)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint(accent if selected or hovered else foreground,
                               .23 if selected else .15 if hovered else .085))
        painter.drawRoundedRect(face, 10, 10)

        pair = splits.by_tab.get(tab) if splits is not None else None
        marked = batch is not None and batch.is_marked(tab)
        icon = _tab_logo(tab, bar.tabIcon(index)) if icons else None
        if pair is not None:
            _draw_split_pin(painter, row, icon, tab is pair.tabs[0], marked, accent)
        else:
            if icon is not None:
                side = min(20, row.width() - 6)
                logo = QRect(row.left() + (row.width() - side) // 2, row.top() + 5, side, side)
                icon.paint(painter, logo)
            if marked:
                _draw_filing_mark(painter, row.right() - 15, row.top() + 2, accent)
        painter.setPen(accent if selected or hovered else _tint(foreground, .84))
        painter.drawText(row.adjusted(1, 0, -1, -4),
                         int(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter), f'{ordinal_index:02}')
        if selected:
            painter.fillRect(QRectF(face.center().x() - 4, row.bottom() - 2, 8, 1.5), accent)
        if previous:
            _draw_backtrack_notch(painter, row, accent)
        if dimmed:
            painter.restore()


def _tab_removed(bar, index):
    _tab_removed._rounded_original(bar, index)
    spaces = getattr(bar, '_zen_spaces', None)
    if spaces is not None:
        spaces.schedule_layout()
    marker = getattr(bar, '_zen_backtrack_mark', None)
    if marker is not None:
        marker.refresh()


def _set_rail_icon(tabs, index, icon):
    if icon.isNull() and (tab := tabs.widget(index)) is not None:
        # The empty native WebView can report a null icon while its saved page sleeps.
        if hasattr(tab, '_pinned_restore') and tab.data.should_show_icon():
            return
    _set_rail_icon._rounded_original(tabs, index, icon)
    bar = tabs.tab_bar()
    if bar.vertical and 0 <= index < bar.count():
        bar.update(_rail_row(bar, index))
        view = _viewport(bar)
        if view and view._direction and index == bar.currentIndex():
            view._sync_compass(force=True)
        if (peek := getattr(bar, '_zen_tab_peek', None)) is not None:
            peek.folder_changed(index)


def _set_rail_data(bar, index, key, value):
    _set_rail_data._rounded_original(bar, index, key, value)
    view = _viewport(bar)
    if view and key in ('page-title', 'indicator-color'):
        bar.update(_rail_row(bar, index))
        if key == 'page-title' and (peek := getattr(bar, '_zen_tab_peek', None)) is not None:
            peek.folder_changed(index)
        if key == 'page-title' and index == bar.currentIndex() and view._direction:
            view._sync_compass(force=True)


def _install_tab_style(bar):
    # qutebrowser discards modules first imported inside config.source().
    # Patch the live tab classes, not a temporary import made during startup.
    type(bar)._zen_rail_rect = _rail_row
    type(bar)._zen_rail_index = _rail_index
    type(bar)._zen_first_body_item = _first_body_item
    for owner, name, method in (
        (type(bar._tab_widget()), 'setTabIcon', _set_rail_icon),
        (type(bar._our_style), 'drawControl', _draw_tab_control),
        (type(bar), 'initStyleOption', _tab_style_option),
        (type(bar), 'paintEvent', _paint_tabs),
        (type(bar), 'set_tab_data', _set_rail_data),
        (type(bar), 'tabSizeHint', _tab_size),
        (type(bar), 'minimumTabSizeHint', _min_tab_size),
        (type(bar), 'tabRemoved', _tab_removed),
    ):
        previous = getattr(owner, name)
        if previous is not method:
            method._rounded_original = getattr(previous, '_rounded_original', previous)
            setattr(owner, name, method)


class _BacktrackMark(QObject):
    """A read-only view of the tab that native last-tab navigation will select."""

    def __init__(self, browser):
        bar = browser.widget.tab_bar()
        super().__init__(bar)
        self._browser = browser
        self._bar = bar
        self._target = None
        browser.current_tab_changed.connect(self.refresh)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh()

    @property
    def tab(self):
        return self._target() if self._target is not None else None

    def _find_target(self):
        current = self._browser.widget.currentWidget()
        if current is None:
            return None
        history = self._browser.tab_deque
        # TabDeque.last() tries the forward stack first. Its navigation methods
        # consume entries, so inspect the same weak references without popping.
        for stack in (history._stack_deleted, history._stack):
            for ref in reversed(stack):
                tab = ref()
                if tab is not None and tab is not current and not tab.pending_removal:
                    return ref
        return None

    def refresh(self):
        if self._browser.is_shutting_down:
            return
        previous = self.tab
        self._target = self._find_target()
        target = self.tab
        if previous is not target:
            for tab in (previous, target):
                if tab is not None and not sip.isdeleted(tab):
                    index = self._browser.widget.indexOf(tab)
                    if index >= 0:
                        self._bar.update(_rail_row(self._bar, index).adjusted(-2, -1, 2, 1))

    def _config_changed(self, key):
        if key == 'tabs.focus_stack_size':
            self.refresh()

    def dispose(self):
        self._browser.current_tab_changed.disconnect(self.refresh)
        runtime_config.instance.changed.disconnect(self._config_changed)
        self.deleteLater()


_PinDrop = namedtuple('_PinDrop', 'path neighbor after mark rect')
_SPRING_MS = 650


class _PinDragChip(QWidget):
    """Carry the existing site icon without making a copy of the page or the tile."""

    def __init__(self, guide):
        super().__init__(guide._bar)
        self._guide = guide
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFixedSize(40, 28)
        self.hide()

    def eventFilter(self, watched, event):
        # qutebrowser consumes window key events at application scope. Catch
        # only this gesture's Escape there, without taking focus from the page.
        if watched is self._guide._drag_window:
            kind = event.type()
            if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and event.key() == Qt.Key.Key_Escape:
                event.accept()
                if kind == QEvent.Type.KeyPress:
                    self._guide._clear()
                    self._guide._blocked_press = True
                return True
            if kind in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
                self._guide._clear()
                self._guide._blocked_press = True
        return False

    def follow(self, point):
        bar = self.parentWidget()
        if not bar.rect().contains(point):
            self.hide()
            return
        x = point.x() + 10
        if x + self.width() > bar.width():
            x = point.x() - self.width() - 6
        self.move(max(0, x), min(point.y() + 8, bar.height() - self.height()))
        if not self.isVisible():
            self.show()
        self.raise_()

    def paintEvent(self, _event):
        colors = MainWindow._zen_theme_palette
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(colors['accent']), 1))
        p.setBrush(QColor(colors['selection']))
        p.drawRoundedRect(QRectF(.5, .5, self.width() - 1, self.height() - 1), 8, 8)
        self.icon.paint(p, QRect(6, 5, 18, 18))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colors['foreground']))
        for y in (10, 14, 18):
            p.drawEllipse(QPointF(31, y), 1, 1)
        p.end()


class _RailDropGuide(QWidget):
    """Preview legal rail slots; only commit a move on a valid release."""

    def __init__(self, tabs):
        bar = tabs.tab_bar()
        super().__init__(bar)
        self.setObjectName('zen-rail-drop-guide')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(43, 9)
        self._bar = bar
        self._tabs = tabs
        self._tab = None
        self._dragging = False
        self._pinned_drag = False
        self._resume_hide = False
        self._blocked_press = False
        self._pressed_folder = None
        self._candidate = self._pin_mark = self._chip = self._drag_window = None
        self._hover_clock = QElapsedTimer()
        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.timeout.connect(self._tick_dwell)
        self._scroll = QTimer(self)
        self._scroll.setInterval(145)
        self._scroll.timeout.connect(self._scroll_shelf)
        self._layout = QTimer(self)
        self._layout.setSingleShot(True)
        self._layout.timeout.connect(self._place)
        bar.installEventFilter(self)
        bar.tabMoved.connect(self._schedule)
        self.hide()

    def _schedule(self):
        if self._dragging and not self._layout.isActive():
            self._layout.start(0)

    def _clear(self):
        self._layout.stop()
        self._scroll.stop()
        self._disarm()
        self._pin_mark = None
        if self._drag_window is not None:
            QGuiApplication.instance().removeEventFilter(self._chip)
            self._drag_window = None
        if self._chip is not None:
            self._chip.hide()
        spaces = getattr(self._bar, '_zen_spaces', None)
        if spaces is not None and spaces.previewed:
            spaces.preview_folders(())
        if self._pinned_drag and self._dragging and self._tab is not None and not sip.isdeleted(self._tab):
            self._bar.update(_rail_row(self._bar, self._tabs.indexOf(self._tab)))
        if self._tab is not None:
            self._bar.drag_in_progress = False
            if self._resume_hide and self._bar.isVisible() and qconfig.get('tabs.show') == 'switching':
                self._bar._auto_hide_timer.start()
        self._resume_hide = False
        self._blocked_press = False
        self._mark_press = None
        self._pressed_folder = None
        self._pinned_drag = False
        self._tab = None
        self._dragging = False
        self.hide()

    def eventFilter(self, watched, event):
        kind = event.type()
        bar = self._bar
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self._clear()
            pos = event.position().toPoint()
            if not bar.vertical:
                return False
            # Tab insertion can deliver a press before the queued regroup runs.
            # Resolve that press against the new bands; never hand a stale miss
            # to QTabBar's movable-tab gesture.
            spaces = getattr(bar, '_zen_spaces', None)
            if spaces is not None and spaces._layout_timer.isActive():
                spaces._layout_timer.stop()
                spaces.regroup()
            index = _rail_index(bar, pos)
            if (event.button() == Qt.MouseButton.LeftButton and spaces is not None
                    and event.modifiers() in (Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier)
                    and hasattr(MainWindow, '_zen_batch_for')):
                self._blocked_press = True
                if index >= 0 and kind == QEvent.Type.MouseButtonPress:
                    self._mark_press = self._tabs.widget(index), event.modifiers()
                    self._press_position = pos
                return True  # Mark on a matching release, never hand this gesture to QTabBar.
            if index < 0:
                # The true empty bar keeps its configured empty-bar actions.
                # A shelf heading, padding or unused grid cell is not a tab.
                view = _viewport(bar)
                self._blocked_press = (bool(getattr(spaces, 'focus_root', None)) or _band_at(bar, pos) >= 0
                                       or bool(view and pos.y() < view.boundary()))
                if (self._blocked_press and event.button() == Qt.MouseButton.LeftButton
                        and kind == QEvent.Type.MouseButtonPress):
                    self._press_position = pos
                    self._pressed_folder = _folder_click_target(bar, pos)
                return self._blocked_press
            self._press_position = self._drag_position = pos
            if bar._tab_pinned(index) or _viewport(bar):
                button = event.button()
                peek = getattr(bar, '_zen_tab_peek', None)
                if peek is not None:
                    peek._dismiss()
                if button != Qt.MouseButton.LeftButton:
                    self._blocked_press = True
                    if kind == QEvent.Type.MouseButtonDblClick:
                        tab = self._tabs.widget(index)
                        bar.tabBarDoubleClicked.emit(index)
                        index = -1 if sip.isdeleted(tab) else self._tabs.indexOf(tab)
                        if index < 0:
                            return True
                    close = qconfig.get('tabs.close_mouse_button')
                    if ((button == Qt.MouseButton.RightButton and close == 'right') or
                            (button == Qt.MouseButton.MiddleButton and close == 'middle')):
                        bar.tabCloseRequested.emit(index)
                    else:
                        bar.tabBarClicked.emit(index)
                        event.ignore()  # Native non-left presses propagate to the parent.
                    return True
            elif event.button() != Qt.MouseButton.LeftButton or not bar.isMovable():
                return False
            # Own the gesture from press through release. Giving Qt the press
            # lets its native movable-tab overlay cross the shelf before drop.
            self._tab = self._tabs.widget(index)
            self._pinned_drag = self._tab.data.pinned
            self._resume_hide = bar._auto_hide_timer.isActive()
            bar._auto_hide_timer.stop()
            bar.drag_in_progress = True
            if kind == QEvent.Type.MouseButtonDblClick:
                bar.tabBarDoubleClicked.emit(index)
            return True
        elif kind == QEvent.Type.MouseMove and self._pressed_folder is not None:
            pos = event.position().toPoint()
            if ((pos - self._press_position).manhattanLength() >= QGuiApplication.styleHints().startDragDistance()
                    or self._pressed_folder != _folder_click_target(bar, pos)):
                self._pressed_folder = None  # Still consume the release, even if the pointer comes back.
            return True
        elif kind == QEvent.Type.MouseMove and getattr(self, '_mark_press', None) is not None:
            if ((event.position().toPoint() - self._press_position).manhattanLength()
                    >= QGuiApplication.styleHints().startDragDistance()):
                self._mark_press = None
            return True
        elif kind == QEvent.Type.MouseMove and self._blocked_press:
            return True
        elif kind == QEvent.Type.MouseMove and self._tab is not None:
            if event.buttons() != Qt.MouseButton.LeftButton:
                self._clear()
            else:
                self._drag_position = event.position().toPoint()
                if not self._dragging:
                    distance = (self._drag_position - self._press_position).manhattanLength()
                    self._dragging = distance > QGuiApplication.styleHints().startDragDistance()
                    if self._dragging and self._pinned_drag and bar.isMovable():
                        self._begin_pin_drag()
                if self._dragging and bar.isMovable():
                    self._schedule()
                    self._update_scroll()
            return True
        elif kind == QEvent.Type.MouseButtonRelease and getattr(self, '_blocked_press', False):
            folder = self._pressed_folder
            marked, modifier = self._mark_press or (None, None)
            self._clear()
            pos = event.position().toPoint()
            if (marked is not None and not sip.isdeleted(marked) and event.button() == Qt.MouseButton.LeftButton
                    and (pos - self._press_position).manhattanLength() < QGuiApplication.styleHints().startDragDistance()
                    and (index := _rail_index(bar, pos)) >= 0 and self._tabs.widget(index) is marked):
                batch = MainWindow._zen_batch_for(bar._zen_spaces)
                try:
                    if modifier == Qt.KeyboardModifier.ShiftModifier:
                        _mark_rail_range(bar, batch, index)
                    else:
                        batch.toggle(marked)
                except cmdutils.CommandError as exc:
                    message.error(str(exc))
            elif (folder is not None and event.button() == Qt.MouseButton.LeftButton
                    and (pos - self._press_position).manhattanLength() < QGuiApplication.styleHints().startDragDistance()
                    and folder == _folder_click_target(bar, pos)):
                name, speaker = folder
                if speaker:
                    bar._zen_sound.open_menu(name, bar.mapToGlobal(pos))
                elif name != getattr(bar._zen_spaces, 'focus_root', None):
                    bar._zen_spaces.toggle(name)
            return True
        elif kind == QEvent.Type.ContextMenu and bar.vertical:
            if (_rail_index(bar, event.pos()) < 0 and
                    (getattr(getattr(bar, '_zen_spaces', None), 'focus_root', None) or _band_at(bar, event.pos()) >= 0)):
                return True
        elif kind == QEvent.Type.MouseButtonRelease and self._tab is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                self._finish(event.position().toPoint())
                return True
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse, QEvent.Type.Wheel):
            self._clear()
        elif kind == QEvent.Type.Hide:
            self._clear()
        elif kind == QEvent.Type.Resize:
            self._schedule()
        return False

    def _edge_delta(self):
        bar = self._bar
        view = _viewport(bar)
        pos = self._drag_position
        if not view or not bar.rect().contains(pos) or self._tab is None:
            return 0
        y, top = pos.y(), view.boundary()
        if y < top or top + 18 <= y < bar.height() - 18:
            return 0
        if self._pinned_drag and _folder_at(bar, pos) is not None:
            return 0  # A folder at the edge must stay still long enough to open.
        return -_PIN_PITCH if y < top + 18 else _PIN_PITCH

    def _update_scroll(self):
        if not self._edge_delta():
            self._scroll.stop()
        elif not self._scroll.isActive():
            self._scroll.start()

    def _scroll_shelf(self):
        delta = self._edge_delta()
        if not delta:
            self._scroll.stop()
        else:
            self._bar._zen_rail_viewport.scroll_by(delta)
            self._schedule()

    def _begin_pin_drag(self):
        index = self._tabs.indexOf(self._tab)
        if index < 0:
            return
        if self._chip is None:
            self._chip = _PinDragChip(self)
        self._chip.icon = _tab_logo(self._tab, self._bar.tabIcon(index))
        self._bar.update(_rail_row(self._bar, index))
        self._drag_window = self._bar.window().windowHandle()
        if self._drag_window is not None:
            QGuiApplication.instance().installEventFilter(self._chip)

    def _disarm(self):
        self._candidate = None
        self._dwell.stop()

    def _tick_dwell(self):
        name = self._candidate
        if name is None:
            return
        bar = self._bar
        if self._tab is None or sip.isdeleted(self._tab) or self._tab.pending_removal:
            self._clear()
            return
        remaining = _SPRING_MS - self._hover_clock.elapsed()
        if remaining > 0:
            preference = bar._zen_rail_viewport._preference
            moving = preference and preference.enabled
            if moving:
                self.update()
            self._dwell.start(min(32, remaining) if moving else remaining)
            return
        self._disarm()
        spaces = bar._zen_spaces
        if (bar.isMovable() and self._tab.data.pinned and name in spaces.names and spaces.is_folded(name)
                and _folder_at(bar, self._drag_position) == name):
            spaces.preview_folders((*spaces.previewed, name))
        self._place()

    def _pin_slot(self, pos):
        bar = self._bar
        spaces = bar._zen_spaces
        view = _viewport(bar)
        if not view or not bar.isMovable() or not bar.rect().contains(pos):
            return None
        fixed = pos.y() < view.boundary()
        clip = QRect(0, 0, bar.width(), view.boundary()) if fixed else QRect(
            0, view.boundary(), bar.width(), bar.height() - view.boundary())
        if not fixed and (heading := _folder_hit(bar, pos)) is not None:
            name, _, rect = heading
            mark = 'dwell' if spaces.is_folded(name) else 'folder'
            return _PinDrop(name, None, False, mark, rect.intersected(clip))
        index = _band_at(bar, pos)
        row = spaces.grid.get(index)
        if not row or fixed != (row[0] < spaces.loose_total) or row[-1] >= bar.count():
            return None
        # At most three cells. The row includes the narrow gutters so a peek
        # stays open while crossing from its heading to its first tile.
        cell = _rail_row(bar, row[0])
        if cell.isEmpty() or not cell.top() - 2 <= pos.y() < cell.top() - 2 + _PIN_PITCH:
            return None
        for index in row:
            cell = _rail_row(bar, index)
            if pos.x() <= cell.right() + _PIN_GAP // 2:
                break
        neighbor = self._tabs.widget(index)
        after = pos.x() > cell.center().x()
        name = spaces.name_of(neighbor)
        if after and index == row[-1] and len(row) < spaces.columns:
            slot = _pin_cell(bar.rect(), cell.y(), len(row), spaces.columns)
            return _PinDrop(name, neighbor, True, 'cell', slot.intersected(clip))
        x = cell.right() + 2 if after else cell.left() - 2
        return _PinDrop(name, neighbor, after, 'edge', QRect(x - 3, cell.center().y() - 9, 7, 19).intersected(clip))

    def _place_pin(self):
        pos = self._drag_position
        spaces = self._bar._zen_spaces
        slot = self._pin_slot(pos)
        paths = spaces.previewed
        if paths:
            path = slot.path if slot is not None else None
            while paths and not (path and (path == paths[-1] or path.startswith(paths[-1] + '/'))):
                paths = paths[:-1]
            if paths != spaces.previewed:
                spaces.preview_folders(paths)
                slot = self._pin_slot(pos)  # Closing a peek can move a sibling beneath the cursor.
        candidate = slot.path if slot is not None and slot.mark == 'dwell' else None
        if candidate != self._candidate:
            self._disarm()
            if candidate is not None:
                self._candidate = candidate
                self._hover_clock.start()
                self._tick_dwell()
        if slot is None or slot.rect.isEmpty():
            self.hide()
        else:
            self._pin_mark = slot.mark
            self.setFixedSize(slot.rect.size())
            self.move(slot.rect.topLeft())
            self.show()
            self.raise_()
            self.update()
        if self._chip is not None:
            self._chip.follow(pos)

    def _insertion_target(self, source, index, after):
        bar = self._bar
        splits = getattr(bar.window(), '_zen_splits', None)
        partner = splits.group_partner(self._tabs.widget(index)) if splits is not None else None
        other = self._tabs.indexOf(partner) if partner is not None else index
        slot = max(index, other) + 1 if after else min(index, other)
        return source if index == source else slot - (slot > source)

    def _regular_slot(self, source, pos):
        bar = self._bar
        if source < 0 or bar._tab_pinned(source) or not bar.isMovable() or not bar.rect().contains(pos):
            return None
        view = _viewport(bar)
        if view and pos.y() < view.boundary():
            return None
        index = _rail_index(bar, pos)
        if index < 0 and _band_at(bar, pos) < 0:
            # The unused bar below the last visible regular row is an end slot.
            index = next((i for i in reversed(range(bar.count())) if bar.isTabVisible(i)), -1)
            if index < 0 or pos.y() <= _rail_row(bar, index).bottom():
                return None
        if index < 0 or bar._tab_pinned(index):
            return None  # Includes headers borrowing space from the first regular row.
        row = _rail_row(bar, index)
        after = pos.y() > row.center().y() or (pos.y() == row.center().y() and index > source)
        return self._insertion_target(source, index, after), index, row.bottom() - 3 if after else row.top() + 4

    def _finish(self, position):
        tab = self._tab
        source = self._tabs.indexOf(tab) if not sip.isdeleted(tab) else -1
        dragging = self._dragging
        if dragging and self._pinned_drag:
            target = self._pin_slot(position) if source >= 0 and tab.data.pinned else None
            if target is not None and target.mark != 'dwell':
                # Let native pin/split ordering observe the committed tabMoved signals.
                self._bar.drag_in_progress = False
                self._bar._zen_spaces.drop_pin(tab, target.path, target.neighbor, target.after)
            self._clear()
            return
        slot = self._regular_slot(source, position) if dragging else None
        self._clear()
        if slot is not None and slot[0] != source:
            self._bar.moveTab(source, slot[0])
        elif not dragging and source >= 0:
            if _rail_index(self._bar, position) == source:
                self._bar.tabBarClicked.emit(source)
                if not sip.isdeleted(tab) and self._tabs.indexOf(tab) >= 0:
                    self._tabs.setCurrentWidget(tab)

    def _place(self):
        bar = self._bar
        tab = self._tab
        if tab is None or sip.isdeleted(tab) or not bar.isVisible() or not bar.vertical:
            self._clear()
            return
        if not self._dragging:
            return
        if tab.pending_removal or self._pinned_drag != tab.data.pinned:
            self._clear()
            return
        if self._pinned_drag:
            self._place_pin()
            return

        slot = self._regular_slot(self._tabs.indexOf(tab), self._drag_position)
        if slot is None:
            self.hide()
            return
        _target, dest, y = slot
        node = _rail_node_at(bar, dest)
        if node is None:
            self.hide()
            return
        self.setFixedSize(43, 9)
        self._show_slot(round(node.x() - 5), y)

    def _show_slot(self, x, y):
        view = _viewport(self._bar)
        if not 0 <= y < self._bar.height() or (view and y < view.boundary()):
            self.hide()
            return
        self.move(x, max(0, y - self.height() // 2))
        self.show()
        self.raise_()

    def paintEvent(self, _event):
        accent = QColor(MainWindow._zen_theme_palette['green' if self._pin_mark == 'cell' else 'accent'])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(accent, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if self._pin_mark in ('folder', 'cell', 'dwell'):
            box = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            ink = QPen(_tint(accent, .85), 1.25)
            if self._pin_mark == 'cell':
                ink.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(ink)
            painter.setBrush(_tint(accent, .10))
            painter.drawRoundedRect(box, 7, 7)
            if self._pin_mark == 'dwell':
                pref = self._bar._zen_rail_viewport._preference
                progress = min(1., self._hover_clock.elapsed() / _SPRING_MS) if pref and pref.enabled else 1.
                x = min(34., box.width() / 4)
                y = box.bottom() - 2
                painter.setPen(QPen(accent, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(x, y), QPointF(x + (box.right() - x - 8) * progress, y))
            painter.end()
            return
        if self._pinned_drag:
            start, end = QPointF(3.5, 3), QPointF(3.5, self.height() - 3)
        else:
            start, end = QPointF(5, 4.5), QPointF(40, 4.5)
        painter.drawLine(start, end)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(start, 2.5, 2.5)
        painter.end()

    def dispose(self):
        self._clear()
        self._bar.removeEventFilter(self)
        self._bar.tabMoved.disconnect(self._schedule)
        if self._chip is not None:
            self._chip.deleteLater()
        self.deleteLater()


class _RailSpark(QWidget):
    """A short, input-transparent pulse that repaints only its own strip."""

    def __init__(self, tabs, preference):
        bar = tabs.tab_bar()
        super().__init__(bar)
        self.setObjectName('zen-rail-spark')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(12, 42)
        self._tabs = tabs
        self._bar = bar
        self._preference = preference
        self._previous = tabs.currentWidget()
        self._pending_source = None
        self._after_layout = QTimer(self)
        self._after_layout.setSingleShot(True)
        self._after_layout.timeout.connect(self._play_pending)
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(155)
        self._motion.setStartValue(0.0)
        self._motion.setEndValue(1.0)
        self._motion.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._motion.valueChanged.connect(self._advance)
        self._motion.finished.connect(self._stop)
        bar.currentChanged.connect(self._switch)
        bar.tabMoved.connect(self._cancel)
        bar.installEventFilter(self)
        preference.changed.connect(self._preference_changed)
        self.hide()

    def _node(self, index):
        if index < 0 or self._bar._tab_pinned(index):
            return None
        point = _rail_node_at(self._bar, index)
        if point is None or not self._bar.rect().contains(point.toPoint()):
            return None
        view = _viewport(self._bar)
        return point if not view or point.y() - self.height() / 2 >= view.boundary() else None

    def _switch(self, index):
        current = self._tabs.widget(index)
        previous, self._previous = self._previous, current
        if current is previous:
            return
        self._pending_source = None
        if not (self._preference.enabled and self._bar.vertical and self._bar.isVisible()
                and previous is not None and not previous.pending_removal):
            self._stop()
            return
        if self._bar.size().isEmpty():
            # Compact mode shows the bar before its first layout assigns a size.
            self._pending_source = previous
            return
        self._play(previous, index)

    def _play_pending(self):
        previous, self._pending_source = self._pending_source, None
        if previous is not None:
            self._play(previous, self._bar.currentIndex())

    def _play(self, previous, index):
        start = self._node(self._tabs.indexOf(previous))
        end = self._node(index)
        if start is None or end is None:
            self._stop()
            return
        self._start = self._point if self.isVisible() else start
        self._end = end
        self._motion.stop()
        self._advance(0.0)
        self.show()
        self.raise_()
        self._motion.start()

    def _advance(self, progress):
        self._point = self._start + (self._end - self._start) * progress
        self._opacity = min(1.0, progress * 8, (1 - progress) * 4)
        self.move(round(self._point.x() - self.width() / 2),
                  round(self._point.y() - self.height() / 2))
        self.update()

    def paintEvent(self, _event):
        accent = QColor(MainWindow._zen_theme_palette['accent'])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        center = QPointF(self.width() / 2, self.height() / 2)
        dy = self._point.y() - self._start.y()
        if dy:
            tail = center.y() - max(-16, min(16, dy))
            gradient = QLinearGradient(center.x(), tail, center.x(), center.y())
            gradient.setColorAt(0, _tint(accent, 0))
            gradient.setColorAt(1, _tint(accent, 0.70 * self._opacity))
            p.fillRect(QRectF(center.x() - 1, min(tail, center.y()), 2,
                              abs(tail - center.y())), gradient)
        for radius, opacity in ((5.5, 0.18), (3.5, 0.36), (2, 1)):
            p.setBrush(_tint(accent, opacity * self._opacity))
            p.drawEllipse(center, radius, radius)
        p.end()

    def _stop(self):
        self._motion.stop()
        self.hide()

    def _cancel(self):
        self._pending_source = None
        self._after_layout.stop()
        self._stop()

    def _preference_changed(self, enabled):
        if not enabled:
            self._cancel()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Hide, QEvent.Type.Wheel):
            self._cancel()
        elif event.type() == QEvent.Type.Resize:
            self._stop()
            if self._pending_source is not None:
                self._after_layout.start(0)
        return False

    def dispose(self):
        self._cancel()
        self._bar.currentChanged.disconnect(self._switch)
        self._bar.tabMoved.disconnect(self._cancel)
        self._bar.removeEventFilter(self)
        self._preference.changed.disconnect(self._preference_changed)
        self.deleteLater()


def _tab_restore_url(tab):
    saved = getattr(tab, '_pinned_restore', None)
    if saved is None:
        return None
    # A lazily restored page does not have a live URL until it is selected.
    return QUrl(next((entry['url'] for entry in saved['history'] if entry.get('active')), ''))


def _peek_location(tab):
    url = _tab_restore_url(tab)
    if url is None:
        url = tab.url()
    if host := url.host():
        return host
    if url.isLocalFile():
        return 'Local file'
    return 'Browser page' if url.scheme() else 'No address'


class _PeekInterrupt(QObject):
    """Observe input before qutebrowser or a drag control consumes it; never accept it."""

    def eventFilter(self, watched, event):
        kind = event.type()
        if (kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                     QEvent.Type.Wheel, QEvent.Type.DragEnter)
                or (kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                    and event.key() == Qt.Key.Key_Escape)):
            self.parent()._dismiss()
        return False


class _TabPeek(QWidget):
    """Render tab metadata beside the hovered row without activating it."""

    _PAD = 14
    _TITLE_TOP = 37

    def __init__(self, window, tabs):
        super().__init__(window)
        self.setObjectName('zen-tab-peek')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._window = window
        self._tabs = tabs
        self._bar = tabs.tab_bar()
        self._target = None
        self._folder = None
        self._interrupt = _PeekInterrupt(self)
        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self._reveal)
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(440)
        self._delay.timeout.connect(self._reveal)
        self._bar.installEventFilter(self)
        self._bar.currentChanged.connect(self._dismiss)
        self._bar.tabMoved.connect(self._tab_moved)
        self.hover_tab = None
        self._paused_at = None
        self._hover_idle = QTimer(self)
        self._hover_idle.setSingleShot(True)
        self._hover_idle.setInterval(75)  # Includes pixel wheels with no ScrollEnd.
        self._hover_idle.timeout.connect(self._settle_hover)
        self._hover_cell = QRect()
        window.installEventFilter(self)
        self.hide()

    def _tab_at(self, pos):
        index = _rail_index(self._bar, pos)
        return self._tabs.widget(index) if index >= 0 else None

    def _set_hover(self, tab, cell):
        if tab is not self.hover_tab or cell != self._hover_cell:
            self.hover_tab = tab
            if not self._hover_cell.isEmpty():
                self._bar.update(self._hover_cell)
            self._hover_cell = cell
            if not cell.isEmpty():
                self._bar.update(cell)

    def _hover_row(self, pos):
        index = _rail_index(self._bar, pos)
        tab = self._tabs.widget(index) if index >= 0 else None
        self._set_hover(tab, _rail_row(self._bar, index) if tab is not None else QRect())
        return tab

    def _settle_hover(self):
        # Restore the visual hover only. A stationary pointer must not acquire
        # keyboard focus, select a page, or start the preview dwell timer.
        point = self._paused_at
        if point is None or not self._bar.isVisible() or QGuiApplication.mouseButtons():
            return
        view = _viewport(self._bar)
        if view is None or view._touching:
            return  # A phased touch gesture will send its own release.
        if view._motion.isActive() or view._release.isActive():
            self._hover_idle.start()
            return
        pos = self._bar.mapFromGlobal(point)
        if self._bar.rect().contains(pos) and self._bar.childAt(pos) is None and QCursor.pos() == point:
            self._hover_row(pos)

    def pause_hover(self, global_pos, *, held):
        # Scrolling moves the list, not the pointer. Qt can synthesize hover
        # events at the same position when a child (e.g. the compass) moves.
        if held:
            self._hover_idle.stop()
        else:
            self._hover_idle.start()
        if self._paused_at != global_pos or self.hover_tab is not None:
            self._paused_at = global_pos
            self._set_hover(None, QRect())
            self._dismiss()
            if QToolTip.isVisible():
                QToolTip.hideText()

    def _dismiss(self):
        self._delay.stop()
        self._refresh.stop()
        if self._folder is not None:
            QGuiApplication.instance().removeEventFilter(self._interrupt)
            self._folder = None
        self._target = None
        self.hide()

    def _tab_moved(self):
        # A tab peek follows a particular slot. A folder follows its name;
        # the regroup after this native move publishes its new first rows.
        if self._folder is None:
            self._dismiss()

    def folder_changed(self, index=None):
        if self._folder is not None and self.isVisible() and not self._refresh.isActive():
            if index is None or index in self._bar._zen_spaces.peek_rows.get(self._folder, ()):
                self._refresh.start(0)

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self._bar:
            if kind in (QEvent.Type.HoverLeave, QEvent.Type.Hide, QEvent.Type.Resize):
                self._dismiss()
                self._set_hover(None, QRect())
                if kind == QEvent.Type.Hide or (kind == QEvent.Type.HoverLeave and
                        self._paused_at is not None and QCursor.pos() != self._paused_at):
                    self._paused_at = None
                    self._hover_idle.stop()
            elif kind == QEvent.Type.MouseButtonPress:
                self._dismiss()
            elif not self._bar.vertical:
                return False
            elif kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove):
                self._pos = event.position().toPoint()
                if self._paused_at is not None and self._paused_at == self._bar.mapToGlobal(self._pos):
                    return False
                if QGuiApplication.mouseButtons() or self._bar.childAt(self._pos) is not None:
                    self._dismiss()
                    self._set_hover(None, QRect())
                    return False
                self._paused_at = None
                hovered = self._hover_row(self._pos)
                enabled = qconfig.get('tabs.tooltips') and not self._bar.drag_in_progress
                tab = hovered if enabled else None
                folder = _closed_badge_at(self._bar, self._pos) if enabled and hovered is None else None
                if tab is not self._target or folder != self._folder:
                    self._dismiss()
                    self._target = tab
                    if folder is not None:
                        self._folder = folder
                        self._scroll_at_hover = _viewport(self._bar).body_shift()
                        QGuiApplication.instance().installEventFilter(self._interrupt)
                        if QToolTip.isVisible():
                            QToolTip.hideText()
                    if tab is not None or folder is not None:
                        self._delay.start()
            elif kind == QEvent.Type.ToolTip:
                # A folder shows its command path; a tab uses the custom peek.
                if self._paused_at is None and qconfig.get('tabs.tooltips') and not self._bar.drag_in_progress:
                    hit = _folder_hit(self._bar, event.pos())
                    if hit is not None:
                        part, rect = _folder_part(self._bar, hit, event.pos())
                        if part != 'count':
                            tip = 'Show sounding tabs' if part == 'sound' else '<qt>' + escape(hit[0]) + '</qt>'
                            QToolTip.showText(event.globalPos(), tip, self._bar, rect)
                return True
            elif kind == QEvent.Type.Paint and self._folder is not None:
                if _viewport(self._bar).body_shift() != self._scroll_at_hover:
                    self._dismiss()
            elif kind == QEvent.Type.Paint and self.isVisible():
                if self._target is not self._tab_at(self._pos):
                    self._dismiss()
                else:
                    self._sync_sleep_state()
        elif watched is self._window and kind in (QEvent.Type.WindowDeactivate,
                                                   QEvent.Type.Hide, QEvent.Type.Resize):
            self._hover_idle.stop()
            self._dismiss()
        return False

    def _reveal(self):
        if (not self._bar.isVisible() or not self._bar.vertical or self._bar.drag_in_progress
                or not qconfig.get('tabs.tooltips')):
            self._dismiss()
            return
        area = self._window.rect().adjusted(9, 9, -9, -9)
        bar = QRect(self._bar.mapTo(self._window, QPoint()), self._bar.size())
        on_right = self._tabs.tabPosition() == QTabWidget.TabPosition.East
        edge = bar.left() - 12 if on_right else bar.right() + 13
        room = edge - area.left() if on_right else area.right() - edge + 1
        width = min(326, room if room >= 208 else area.width())
        if self._folder is not None:
            if (_closed_badge_at(self._bar, self._pos) != self._folder
                    or _viewport(self._bar).body_shift() != self._scroll_at_hover
                    or width < 100 or area.height() < 66):
                self._dismiss()
                return
            height = self._prepare_folder(area.height())
            center = self._pos.y()
        else:
            tab = self._target
            if tab is None or tab.pending_removal or tab is not self._tab_at(self._pos):
                self._dismiss()
                return
            index = self._tabs.indexOf(tab)
            center = _rail_row(self._bar, index).center().y()
            self._location = _peek_location(tab)
            self._sleeping = _tab_is_sleeping(tab)
            title = ' '.join(self._tabs.page_title(index).split()) or 'Untitled tab'
            self.setAccessibleName(title)
            self._set_description()
            height = self._prepare_title(title, width, area)
            if not height:
                return
        x = edge - width if on_right else edge
        y = bar.top() + center - height // 2
        self.setGeometry(max(area.left(), min(x, area.right() - width + 1)),
                         max(area.top(), min(y, area.bottom() - height + 1)), width, height)
        self.show()
        self.raise_()
        self.update()

    def _prepare_folder(self, available):
        spaces = self._bar._zen_spaces
        count = spaces.counts[self._folder]
        self._label = spaces.heading_info[self._folder][0]
        indices = spaces.peek_rows.get(self._folder, ())
        capacity = (available - 42) // 24
        limit = min(len(indices), capacity - (count > capacity))
        rows = []
        for n in range(limit):
            index = indices[n]
            tab = self._tabs.widget(index)
            if tab is not None and not tab.pending_removal:
                title = ' '.join(self._tabs.page_title(index).split()) or 'Untitled tab'
                rows.append((title, _tab_logo(tab, self._tabs.tabIcon(index))))
        self._rows = rows
        self._footer = f'+{count - len(rows)} more' if count > len(rows) else ('' if count else 'No tabs yet')
        self.setAccessibleName(self._label)
        self.setAccessibleDescription('\n'.join([*(title for title, _ in rows), self._footer]).rstrip())
        return 42 + 24 * (len(rows) + bool(self._footer))

    def _prepare_title(self, title, width, area):
        title_limit = area.height() - self._TITLE_TOP - 12
        if width < 100 or title_limit < 25:
            return

        font = QFont(self._bar.font())
        font.setWeight(QFont.Weight.DemiBold)
        layout = QTextLayout(title, font, self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = 0
        while y < title_limit:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width - 2 * self._PAD)
            line.setPosition(QPointF(0, y))
            y += line.height()
        layout.endLayout()
        self._title = layout

        return round(min(y, title_limit)) + self._TITLE_TOP + 12

    def _set_description(self):
        state = 'Sleeping' if self._sleeping else 'Awake'
        self.setAccessibleDescription(f'{self._location}. {state}.')

    def _sync_sleep_state(self):
        sleeping = _tab_is_sleeping(self._target)
        if sleeping != self._sleeping:
            self._sleeping = sleeping
            self._set_description()
            self.update()

    def _paint_folder(self, p, foreground, accent):
        align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        def text(value, x, y, height):
            rect = QRect(x, y, self.width() - self._PAD - x, height)
            p.drawText(rect, align, p.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, rect.width()))

        p.setFont(_folder_font(self._bar.font()))
        p.setPen(foreground)
        _draw_folder_icon(p, self._PAD, 12, accent, foreground, True)
        text(self._label, self._PAD + 23, 6, 24)
        p.setPen(QPen(_tint(accent, .25)))
        p.drawLine(self._PAD, 33, self.width() - self._PAD, 33)
        p.setFont(self._bar.font())
        p.setPen(foreground)
        y = 37
        for title, icon in self._rows:
            icon.paint(p, QRect(self._PAD, y + 4, 16, 16))
            text(title, self._PAD + 24, y, 24)
            y += 24
        if self._footer:
            p.setPen(accent)
            text(self._footer, self._PAD, y, 24)

    def paintEvent(self, _event):
        palette = MainWindow._zen_theme_palette
        foreground = QColor(palette['foreground'])
        accent = QColor(palette['accent'])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(palette['lighter_background']))
        p.setPen(QPen(_tint(accent, 0.48)))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        if self._folder is not None:
            self._paint_folder(p, foreground, accent)
            p.end()
            return

        font = QFont(self._bar.font())
        font.setPixelSize(11)
        p.setFont(font)
        metrics = p.fontMetrics()
        state = 'Sleeping' if self._sleeping else 'Awake'
        pill_width = metrics.horizontalAdvance(state) + 26
        pill = QRectF(self.width() - self._PAD - pill_width, 11, pill_width, 19)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_tint(accent if self._sleeping else foreground, 0.13))
        p.drawRoundedRect(pill, 6, 6)
        p.setPen(foreground)
        p.drawText(pill.adjusted(17, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter), state)

        pen = QPen(accent, 1.2)
        if self._sleeping:
            pen.setDashPattern([1.0, 1.8])
            p.setBrush(Qt.BrushStyle.NoBrush)
        else:
            p.setBrush(accent)
        p.setPen(pen)
        p.drawEllipse(QPointF(pill.left() + 9, pill.center().y()), 3, 3)
        p.setPen(foreground)
        domain = QRect(self._PAD, 11, int(pill.left()) - self._PAD - 9, 19)
        p.drawText(domain, int(Qt.AlignmentFlag.AlignVCenter),
                   metrics.elidedText(self._location, Qt.TextElideMode.ElideRight, domain.width()))
        p.setClipRect(QRectF(self._PAD, self._TITLE_TOP, self.width() - 2 * self._PAD,
                             self.height() - self._TITLE_TOP - 12))
        self._title.draw(p, QPointF(self._PAD, self._TITLE_TOP))
        p.end()

    def dispose(self):
        self._hover_idle.stop()
        self._dismiss()
        self._bar.removeEventFilter(self)
        self._window.removeEventFilter(self)
        self._bar.currentChanged.disconnect(self._dismiss)
        self._bar.tabMoved.disconnect(self._tab_moved)
        self.deleteLater()


class ChromeEdgeShadow(QWidget):
    """An input-transparent gradient outside one native bar's content edge."""

    def __init__(self, window, bar, *, sidebar):
        super().__init__(window)
        self.setObjectName('zen-sidebar-shadow' if sidebar else 'zen-status-shadow')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self._window = window
        self._bar = bar
        self._sidebar = sidebar
        self._effect = None
        self._opacity = 1.0
        self._edge = 'right'
        self._color = QColor(qconfig.get('colors.statusbar.command.bg')).darker(180)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._sync_geometry)
        self._watched = (bar, window.tabbed_browser.widget, window)
        for widget in self._watched:
            widget.installEventFilter(self)
        self.hide()
        self.bind_effect(bar.graphicsEffect())
        self._schedule()

    def _schedule(self):
        if not self._timer.isActive():
            self._timer.start(0)

    def bind_effect(self, effect):
        """Connect once, also when a running window gains its first fade."""
        if effect is not self._effect:
            if self._effect is not None and not sip.isdeleted(self._effect):
                self._effect.opacityChanged.disconnect(self._sync_opacity)
                self._effect.enabledChanged.disconnect(self._sync_opacity)
            self._effect = effect
            if effect is not None:
                effect.opacityChanged.connect(self._sync_opacity)
                effect.enabledChanged.connect(self._sync_opacity)
        self._sync_opacity()

    def _sync_opacity(self, *_args):
        effect = self._effect
        opacity = (effect.opacity() if effect is not None
                   and not sip.isdeleted(effect) and effect.isEnabled() else 1.0)
        if self._opacity != opacity:
            self._opacity = opacity
            self.update()

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.Hide and watched in (self._bar, self._window):
            self.hide()
        if kind in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move,
                    QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self._schedule()
        return False

    def _sync_geometry(self):
        bar = self._bar
        if not bar.isVisible() or not self._window.isVisible():
            self.hide()
            return
        position = bar.mapTo(self._window, QPoint(0, 0))
        rect = QRect(position, bar.size())
        depth = 10
        if self._sidebar:
            edge = {
                QTabWidget.TabPosition.West: 'right',
                QTabWidget.TabPosition.East: 'left',
                QTabWidget.TabPosition.North: 'bottom',
                QTabWidget.TabPosition.South: 'top',
            }[self._window.tabbed_browser.widget.tabPosition()]
        else:
            edge = 'bottom' if qconfig.get('statusbar.position') == 'top' else 'top'
        if edge == 'right':
            geometry = QRect(rect.right() + 1, rect.top(), depth, rect.height())
        elif edge == 'left':
            geometry = QRect(rect.left() - depth, rect.top(), depth, rect.height())
        elif edge == 'bottom':
            geometry = QRect(rect.left(), rect.bottom() + 1, rect.width(), depth)
        else:
            geometry = QRect(rect.left(), rect.top() - depth, rect.width(), depth)
        if self._edge != edge:
            self._edge = edge
            self.update()
        self.setGeometry(geometry)
        self.show()
        self.raise_()
        # Keep command entry, completion, prompts, and messages above the strips.
        overlays = [item[0] for item in self._window._overlays]
        overlays.append(self._window.findChild(QWidget, 'centered-command-panel'))
        for child in self._window.children():
            if child in overlays:
                self.stackUnder(child)
                break

    def paintEvent(self, _event):
        if self._opacity <= 0:
            return
        if self._edge == 'right':
            gradient = QLinearGradient(0, 0, self.width(), 0)
        elif self._edge == 'left':
            gradient = QLinearGradient(self.width(), 0, 0, 0)
        elif self._edge == 'bottom':
            gradient = QLinearGradient(0, 0, 0, self.height())
        else:
            gradient = QLinearGradient(0, self.height(), 0, 0)
        for stop, alpha in ((0.0, 0.24), (0.25, 0.14), (0.6, 0.045), (1.0, 0.0)):
            color = QColor(self._color)
            color.setAlphaF(alpha * self._opacity)
            gradient.setColorAt(stop, color)
        painter = QPainter(self)
        painter.fillRect(self.rect(), gradient)
        painter.end()

    def dispose(self):
        self._timer.stop()
        for widget in self._watched:
            widget.removeEventFilter(self)
        self.bind_effect(None)
        self.hide()
        self.setParent(None)
        self.deleteLater()


def _install(window):
    # Relayout the shelf on config-source and clear the old container QSS.
    tabs = window.tabbed_browser.widget
    sidebar_bar = tabs.tab_bar()
    preference = MainWindow._zen_desktop_animations()
    view = MainWindow._zen_rail_viewport_install(sidebar_bar, preference)
    _install_tab_style(sidebar_bar)
    view.stations = _StationControls(view)
    tabs.setStyleSheet('')
    # Ask Qt to send the events that keep its per-tab hover state current.
    sidebar_bar.setAttribute(Qt.WidgetAttribute.WA_Hover)
    sidebar_bar.refresh()
    previous_mark = getattr(sidebar_bar, '_zen_backtrack_mark', None)
    if previous_mark is not None:
        previous_mark.dispose()
    sidebar_bar._zen_backtrack_mark = _BacktrackMark(window.tabbed_browser)
    previous_peek = getattr(sidebar_bar, '_zen_tab_peek', None)
    if previous_peek is not None:
        previous_peek.dispose()
    sidebar_bar._zen_tab_peek = _TabPeek(window, tabs)
    previous_spark = getattr(sidebar_bar, '_zen_rail_spark', None)
    if previous_spark is not None:
        previous_spark.dispose()
    sidebar_bar._zen_rail_spark = _RailSpark(tabs, preference)
    previous_guide = getattr(sidebar_bar, '_zen_rail_drop_guide', None)
    if previous_guide is not None:
        previous_guide.dispose()
    sidebar_bar._zen_rail_drop_guide = _RailDropGuide(tabs)
    # When only chrome is re-sourced, keep the hover observer ahead of the
    # new drop guide: Qt delivers to the last-installed filter first.
    if (hover := getattr(window, '_zen_hover_sidebar', None)) is not None:
        sidebar_bar.installEventFilter(hover)
    for sidebar, bar in ((True, sidebar_bar), (False, window.status)):
        previous = getattr(bar, '_zen_edge_shadow', None)
        if previous is not None and not sip.isdeleted(previous):
            previous.dispose()
        bar._zen_edge_shadow = ChromeEdgeShadow(window, bar, sidebar=sidebar)


def _retheme(window):
    bar = window.tabbed_browser.widget.tab_bar()
    bar.update()
    if (view := _viewport(bar)) and view._direction:
        view._sync_compass(force=True)
    bar._zen_tab_peek.update()
    bar._zen_tab_peek.folder_changed()
    bar._zen_rail_drop_guide.update()
    for bar in (window.tabbed_browser.widget.tabBar(), window.status):
        shadow = bar._zen_edge_shadow
        shadow._color = QColor(qconfig.get('colors.statusbar.command.bg')).darker(180)
        shadow.update()


MainWindow._zen_chrome_retheme = staticmethod(_retheme)
MainWindow._zen_tab_restore_url = staticmethod(_tab_restore_url)
MainWindow._zen_tab_logo = staticmethod(_tab_logo)
MainWindow._zen_tab_is_sleeping = staticmethod(_tab_is_sleeping)


MainWindow._zen_chrome_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
