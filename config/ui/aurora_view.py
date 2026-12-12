"""Shared Aurora frame, mode controls, keyboard hints and web results."""
from functools import lru_cache, partial

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QAbstractListModel, QModelIndex, QRect, QRectF, QSize, Qt, QUrl
from qutebrowser.qt.gui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion
from qutebrowser.qt.widgets import (
    QAbstractItemView, QFrame, QLineEdit, QListView, QStyle, QStyledItemDelegate, QToolButton, QWidget,
)


_SCOPES = (('all', 'All', 'squares-four-fill'), ('tabs', 'Open tabs', 'browsers'),
           ('bookmarks', 'Bookmarks', 'bookmark-simple'), ('history', 'History', 'clock-counter-clockwise'),
           ('commands', 'Commands', 'terminal-window'))
_ROW = 46
_HEIGHTS = {'heading': 38, 'search': 52, 'open': 52}
_NORMAL_SIZE = QSize(0, _ROW)
_SIZES = {kind: QSize(0, height) for kind, height in _HEIGHTS.items()}
_MAX_RESULTS = 320
_FOOTER = 51
_ENTER_INSET = 223
_GLYPHS = {'tab': 'browsers', 'bookmark': 'bookmark-simple', 'quickmark': 'star',
           'history': 'clock-counter-clockwise', 'recent': 'clock-counter-clockwise',
           'suggestion': 'magnifying-glass', 'search': 'magnifying-glass', 'open': 'arrow-square-out'}
_INERT = ('heading', 'empty')
_ALIGN = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


class _Ink:
    def __init__(self):
        light = MainWindow._zen_theme_palette['mode'] == 'light'
        self.top, self.base, self.foot = ('#fafbfd', '#f5f7fa', '#eef2f7') if light else ('#1b222d', '#191f29', '#151b24')
        self.text, self.quiet = ('#152137', '#526177') if light else ('#edf1f7', '#a8b4c6')
        self.accent, self.selected = ('#006c62', '#d8f2ed') if light else ('#8ae4d6', '#233e43')
        self.rim, self.rule = ('#9cafc1', '#d2dae3') if light else ('#495361', '#333c49')
        self.key, self.hover = ('#e7edf4', '#e8eef5') if light else ('#262e3a', '#242c38')
        self.edge = '#8bbdb8' if light else '#446b6c'
        self.field, self.track = ('#ffffff', '#d9e3ee') if light else ('#121a24', '#364352')
        self.danger, self.gold = ('#b43835', '#915909') if light else ('#ffaaa2', '#f4cd8d')
        self.violet = '#6548a7' if light else '#c5b1fc'


def _frame(p, rect, ink, radius=20, *, outline=True):
    bounds = QRectF(rect).adjusted(.5, .5, -.5, -.5)
    face = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
    face.setColorAt(0, QColor(ink.top))
    face.setColorAt(1, QColor(ink.base))
    clip = QPainterPath()
    clip.addRoundedRect(bounds, radius, radius)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.fillPath(clip, face)
    if outline:
        p.strokePath(clip, QPen(QColor(ink.rim)))
    return clip


_FILES = {
    ext: (symbol, tint)
    for symbol, tint, extensions in (
        ('file-zip', 'gold', 'zip 7z rar gz bz2 xz tgz tar zst'),
        ('file-pdf', 'danger', 'pdf'),
        ('file-image', 'violet', 'jpg jpeg png gif webp avif bmp tiff svg heic'),
        ('file-audio', 'accent', 'mp3 m4a aac flac wav opus ogg'),
        ('file-video', 'violet', 'mp4 mkv webm mov avi m4v'),
        ('file-code', 'accent', 'html css js json py sh xml'),
    ) for ext in extensions.split()
}


def _transfer_icon(filename, ink, size):
    symbol, tint = _FILES.get(filename.rpartition('.')[2].lower(), ('file-text', 'quiet'))
    return _badge(symbol, getattr(ink, tint), size)


@lru_cache(maxsize=48)
def _badge(symbol, tint, size):
    # Share the rendered type badge, never retain the user's filenames.
    pixmap = QPixmap(2 * size, 2 * size)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    fill = QColor(tint)
    fill.setAlpha(35)
    p.setBrush(fill)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(0, 0, size, size, size / 4, size / 4)
    _glyph(p, symbol, size // 2, size // 2, round(size * .64), tint)
    p.end()
    return pixmap


def _font(base, size, weight=QFont.Weight.Normal):
    font = QFont(base)
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def _glyph(p, name, x, y, size, color):
    MainWindow._zen_space_icon(name, QColor(color)).paint(p, QRect(x - size // 2, y - size // 2, size, size))


def _key(p, x, y, width, label, ink, active=False):
    p.setBrush(QColor(ink.selected if active else ink.key))
    p.setPen(QColor(ink.edge if active else ink.rule))
    rect = QRect(x, y - 11, width, 23)
    p.drawRoundedRect(rect, 5, 5)
    if label.startswith('@'):
        _glyph(p, label[1:], x + width // 2, y, 16, ink.accent if active else ink.text)
    else:
        p.setPen(QColor(ink.text))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
    return x + width


@lru_cache(maxsize=4)
def _ribbon(accent, dpr):
    # Rasterize the decorative paths once, independent of the user's text.
    image = QPixmap(round(400 * dpr), round(52 * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(-388, -144)
    lines = QPainterPath()
    for n in range(21):
        t = n / 20
        lines.moveTo(390, 185 + 24 * t)
        lines.cubicTo(455, 188 + 30 * t, 462 + 38 * t, 148 + 58 * t, 535, 171 + 14 * t)
        lines.cubicTo(633, 212 - 17 * t, 626 - 17 * t, 110 - 16 * t, 760, 191 + 65 * t)
    glint = QLinearGradient(398, 0, 737, 0)
    for pos, alpha in ((0, 0), (.19, 16), (.6, 80), (1, 0)):
        color = QColor(accent)
        color.setAlpha(alpha)
        glint.setColorAt(pos, color)
    p.setPen(QPen(glint, .7))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(lines)
    p.end()
    return image


def _wave(p, rect, accent, space):
    p.save()
    p.setClipRect(rect.adjusted(0, 1, 0, -1), Qt.ClipOperation.IntersectClip)
    p.translate(rect.right() + 15, rect.top())
    p.scale(min(1, space / 390), 1)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawPixmap(-400, 0, _ribbon(accent, p.device().devicePixelRatioF()))
    p.restore()


@lru_cache(maxsize=2)
def _plate(w, h, ink, dpr):
    # Only cache the two most recent frame sizes, never text or page content.
    image = QPixmap(round((w + 56) * dpr), round((h + 56) * dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(28, 21)
    p.setPen(Qt.PenStyle.NoPen)
    # The opaque frame covers the center. Blend the nested rounded rectangles
    # only along the exposed edges and corners, not 28 times under every row.
    p.save()
    edge = QRegion(-28, -21, w + 56, h + 56)
    if w > 44 and h > 44:
        edge -= QRegion(22, 1, w - 44, h - 2)
        edge -= QRegion(1, 22, w - 2, h - 44)
    p.setClipRegion(edge, Qt.ClipOperation.IntersectClip)
    for i in range(28, 0, -1):
        p.setBrush(QColor(2, 5, 12, 1 + (28 - i) // 3))
        p.drawRoundedRect(QRectF(-i, 7 - i, w + i * 2, h + i * 2), 23 + i, 23 + i)
    p.restore()
    clip = _frame(p, QRect(0, 0, w, h), ink, 22, outline=False)
    p.end()
    return image, clip


class _Rows(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.items = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role):
        if not index.isValid():
            return None
        row = self.items[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row.title
        if role == Qt.ItemDataRole.AccessibleDescriptionRole:
            return row.detail
        return None

    def flags(self, index):
        if not index.isValid() or self.items[index.row()].kind in _INERT:
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    @staticmethod
    def _unchanged(a, b):
        if a == b:
            return True
        # tabIcon() may return a new QIcon wrapper for the same image.
        return (a.kind == b.kind == 'tab' and a.tab is b.tab and a.title == b.title
                and a.url == b.url and a.detail == b.detail and a.icon.cacheKey() == b.icon.cacheKey())

    def replace(self, items):
        # One publication per edit. Reserve a reset (and full result
        # layout) for changes in row count, geometry or selectability.
        old = self.items
        if len(old) == len(items):
            first = None
            for row, (a, b) in enumerate(zip(old, items)):
                if self._unchanged(a, b):
                    continue
                if a.kind != b.kind and (a.kind in _INERT or b.kind in _INERT or
                                         _HEIGHTS.get(a.kind) != _HEIGHTS.get(b.kind)):
                    break
                if first is None:
                    first = row
                last = row
            else:
                self.items = items
                if first is not None:
                    self.dataChanged.emit(self.index(first), self.index(last))
                return
        self.beginResetModel()
        self.items = items
        self.endResetModel()


class _Results(QListView):
    def dataChanged(self, first, last, roles):
        # QListView schedules a full layout even for a text-only edit. _Rows
        # resets on size changes, so only the standard item repaint is needed.
        QAbstractItemView.dataChanged(self, first, last, roles)


class _ResultPainter(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.panel = view
        base = view.font()
        self.main = _font(base, 16, QFont.Weight.Medium)
        self.bold = _font(base, 17, QFont.Weight.DemiBold)
        self.regular = _font(base, 17)
        self.small = _font(base, 14)
        self.caption = _font(base, 13, QFont.Weight.DemiBold)
        self.main_metrics = QFontMetrics(self.main)
        self.regular_metrics = QFontMetrics(self.regular)

    def sizeHint(self, option, index):
        return _SIZES.get(self.panel.model.items[index.row()].kind, _NORMAL_SIZE)

    def paint(self, p, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        item = index.model().items[index.row()]
        rect = option.rect.adjusted(1, 1, -1, -1)
        ink = self.panel.ink
        if item.kind in _INERT:
            p.setFont(self.caption if item.kind == 'heading' else self.small)
            p.setPen(QColor(ink.quiet))
            p.drawText(rect.adjusted(15, 0, -10, 0), _ALIGN, item.title)
            p.restore()
            return
        selected = self.panel.highlight(p, rect, option.state)
        cy = rect.center().y()
        compact = rect.width() < 410
        left = 43 if compact else 58
        end = rect.right() - 16
        x = 22 if compact else 28
        kind = item.kind
        if kind in ('search', 'open', 'recent', 'suggestion'):
            primary = kind in ('search', 'open')
            _glyph(p, _GLYPHS[kind], x, cy, 24 if primary else 21, ink.accent if selected else ink.quiet)
            if primary:
                end -= 32
                if selected:
                    space = rect.width() - left - self.regular_metrics.horizontalAdvance(item.title)
                    if space > 256:
                        _wave(p, rect, ink.accent, space)
                    _key(p, end, cy, 32, '@arrow-elbow-down-left', ink, True)
            else:
                _glyph(p, 'arrow-up-left', end - 15, cy, 18, ink.quiet)
                end -= 32
            prefix = item.detail if not compact else ''
            tail = item.title[len(prefix):]
            p.setPen(QColor(ink.text))
            p.setFont(self.regular)
            prefix_width = self.regular_metrics.horizontalAdvance(prefix)
            if prefix and prefix_width < (end - left) * .7:
                p.drawText(QRect(left, rect.y(), end - left, rect.height()), _ALIGN, prefix)
                left += prefix_width
            else:
                tail = item.title
            p.setFont(self.bold if primary or prefix else self.main)
            text = p.fontMetrics().elidedText(tail, Qt.TextElideMode.ElideRight, end - left - 8)
            p.drawText(QRect(left, rect.y(), end - left, rect.height()), _ALIGN, text)
        else:
            url = QUrl(item.url)
            icon = item.icon or MainWindow._zen_site_logo(url)
            icon.paint(p, QRect(x - 11, cy - 11, 23, 23))
            p.setFont(self.small)
            tint = ink.accent if kind == 'tab' else ink.quiet
            p.setPen(QColor(tint))
            width = p.fontMetrics().horizontalAdvance(item.detail)
            if not compact and width < rect.width() // 3:
                end -= width
                p.drawText(QRect(end, rect.y(), width + 2, rect.height()), _ALIGN, item.detail)
                end -= 16
            else:
                end -= 8
            _glyph(p, _GLYPHS[kind], end, cy, 17, tint)
            end -= 24
            domain = url.host().removeprefix('www.') or url.scheme()
            if domain and not compact and domain not in item.title:
                domain = p.fontMetrics().elidedText(domain, Qt.TextElideMode.ElideMiddle, (end - left) // 3)
                end -= p.fontMetrics().horizontalAdvance(domain) + 14
                start = left + min(end - left, self.main_metrics.horizontalAdvance(item.title)) + 14
                p.setPen(QColor(ink.quiet))
                p.drawText(QRect(start, rect.y(), rect.right() - start, rect.height()), _ALIGN, domain)
            p.setFont(self.main)
            p.setPen(QColor(ink.text))
            title = p.fontMetrics().elidedText(item.title, Qt.TextElideMode.ElideRight, end - left)
            p.drawText(QRect(left, rect.y(), end - left, rect.height()), _ALIGN, title)
        p.restore()


class _Selector(QToolButton):
    def paintEvent(self, event):
        ink = self.panel.ink
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        compact = self.width() < 60
        cy = self.height() // 2
        if self is self.panel.engine_button:
            if self.underMouse():
                p.setBrush(QColor(ink.hover))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(self.rect(), 9, 9)
            self.icon().paint(p, QRect(4 if compact else 10, cy - 13, 26, 26))
            _glyph(p, 'caret-down', self.width() - 11, cy, 14, ink.quiet)
        else:
            p.setBrush(QColor(ink.hover if self.underMouse() else ink.key))
            p.setPen(QColor(ink.rim if self.underMouse() else ink.rule))
            p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 9, 9)
            _glyph(p, 'plus-square', 17, cy, 18, ink.text)
            if not compact:
                p.setPen(QColor(ink.text))
                p.drawText(self.rect().adjusted(35, 0, -22, 0), _ALIGN, self.text())
            _glyph(p, 'caret-down', self.width() - (12 if compact else 17), cy, 13, ink.quiet)
        p.end()


class _Palette(QWidget):
    """Common chrome. Search owns a list; commands host qute's editor and tree."""
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('aurora')
        self.host = window
        self.surface = QWidget(self)
        self.surface.setObjectName('aurora-surface')
        self.surface.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.filters = {}
        for i, (scope, label, _) in enumerate(_SCOPES):
            button = self._button(label, f'Ctrl+{i + 1}')
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setIconSize(QSize(19, 19))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setFont(_font(self.font(), 15, QFont.Weight.Medium))
            button.clicked.connect(partial(self._filter, scope))
            self.filters[scope] = button

    def _button(self, label, shortcut, kind=QToolButton):
        button = kind(self.surface)
        button.panel = self
        button.setAccessibleName(label)
        button.setToolTip(f'{label} ({shortcut})')
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def retheme(self):
        self._layout_key = None
        self._painted_hints = None
        ink = self.ink = _Ink()
        self.setStyleSheet(f'''
            QLineEdit, QToolButton, QListView, QTreeView {{ background: transparent; border: none;
                padding: 0px; color: {ink.text}; }}
            QLineEdit {{ selection-background-color: {ink.edge}; selection-color: {ink.text}; }}
            QTreeView {{ outline: 0; }}
            QToolButton {{ color: {ink.quiet}; border-radius: 7px; }}
            QToolButton:checked {{ color: {ink.accent}; }}
            QToolButton:hover {{ background: {ink.hover}; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {ink.rim}; border-radius: 2px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        ''')
        self.results.viewport().update()
        self.update()

    def highlight(self, p, rect, state):
        selected = state & QStyle.StateFlag.State_Selected
        if selected or state & QStyle.StateFlag.State_MouseOver:
            p.setPen(QColor(self.ink.edge) if selected else Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.ink.selected if selected else self.ink.hover))
            p.drawRoundedRect(rect, 11, 11)
        return selected

    def scope_key(self, event):
        if event.modifiers() != Qt.KeyboardModifier.ControlModifier or self.scope == 'find':
            return False
        index = event.key() - Qt.Key.Key_1
        if not 0 <= index < len(_SCOPES):
            return False
        self._filter(_SCOPES[index][0])
        return True

    def fit(self):
        self.setGeometry(self.host.rect())
        w = min(752, max(1, self.width() - 24))
        small = w < 540
        find = self.scope == 'find'
        top = max(6, (self.height() - 516) // 2 - 9)
        self.cy = 31 if small else 40
        self.head = self.cy * 2 + (0 if find else 36 if small else 42)
        self.foot = 0 if find or self.height() < 250 or w < 230 else _FOOTER
        room = max(1, min(_MAX_RESULTS, self.height() - top - self.head - self.foot - 30))
        height = 0 if find else self._result_height(room)
        # Most edits change only the rows. Leave the editor and controls alone
        # so they keep their caret, horizontal offset and focus while typing.
        layout_key = (self.scope, self.size(), self._trailing(), height)
        previous = self._layout_key
        if layout_key == previous:
            return
        self._layout_key = layout_key
        old = self.surface.geometry()
        h = self.head + (height + 23 if height else 0) + self.foot
        self.surface.setGeometry((self.width() - w) // 2, top, w, h)
        self.results.setGeometry(14, self.head + 12, max(1, w - 28), height)
        if previous and (previous[0] == 'find') != find:
            self.update()  # The dimming layer changes across the whole window.
        else:
            self.update(old.united(self.surface.geometry()).adjusted(-28, -21, 28, 35))
        if previous and previous[:-1] == layout_key[:-1]:
            return
        start = 74 if small else 106
        end = self._place_controls(w, small)
        self.field.setGeometry(start, self.cy - 22, max(1, end - start - 10), 44)
        self.field.setFont(_font(self.font(), 19 if small else 24, QFont.Weight.Medium))
        left = 8 if small else 19
        labels = w >= 640
        for scope, label, icon in _SCOPES:
            b = self.filters[scope]
            b.setVisible(not find)
            if find:
                continue
            active = scope == self.scope
            b.setChecked(active)
            b.setIcon(MainWindow._zen_space_icon(icon, QColor(self.ink.accent if active else self.ink.quiet)))
            b.setText(label if labels or active and w >= 340 else '')
            bw = b.fontMetrics().horizontalAdvance(label) + 46 if b.text() else min(47, (w - 16) // len(_SCOPES))
            b.setGeometry(left, self.head - 41, bw, 34)
            left += bw + (0 if small else 8)

    def update_footer(self):
        if not self.foot:
            return
        hints = self._hints()
        if hints == self._painted_hints:
            return
        rect = self.surface.geometry()
        if self._painted_hints and hints[1] == self._painted_hints[1]:
            # Only the Enter action changed, not Tab navigation or Esc.
            rect.setLeft(rect.right() - _ENTER_INSET)
        self.update(rect.left(), rect.bottom() - self.foot, rect.width(), self.foot + 1)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.scope != 'find':
            p.fillRect(event.rect(), QColor(3, 9, 20, 94))
        rect = self.surface.geometry()
        dirty = event.region()
        if not dirty.intersects(rect.adjusted(-28, -21, 28, 35)):
            p.end()
            return
        p.translate(rect.topLeft())
        ink = self.ink
        w, h = rect.width(), rect.height()
        image, clip = _plate(w, h, ink, self.devicePixelRatioF())
        p.drawPixmap(-28, -21, image)
        header = (dirty.intersects(QRect(rect.left(), rect.top(), self.field.x(), self.cy * 2))
                  or dirty.intersects(QRect(rect.left(), rect.top() + self.head - 3, w, 5)))
        footer = self.foot and dirty.intersects(QRect(rect.left(), rect.bottom() - self.foot, w, self.foot + 1))
        if header or footer:
            p.setClipPath(clip)
        if header:
            p.setPen(QColor(ink.rule))
            if self.scope != 'find':
                p.drawLine(0, self.head, w, self.head)
                b = self.filters[self.scope]
                p.fillRect(b.x() + 8, self.head - 2, b.width() - 16, 3, QColor(ink.accent))
            cy = self.cy
            if self.scope in ('commands', 'find'):
                _glyph(p, 'terminal-window' if self.scope == 'commands' else 'magnifying-glass',
                       36 if w < 540 else 48, cy, 28, ink.accent)
            x = self.field.x() - (9 if w < 540 else 19)
            p.drawLine(x, cy - 14, x, cy + 14)
        if footer:
            self._footer(p, w, h)
        if not rect.adjusted(2, 22, -2, -22).contains(event.rect()):
            p.setClipping(False)
            p.setPen(QColor(ink.rim))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip)
        p.end()

    def _footer(self, p, w, h):
        ink = self.ink
        top = h - self.foot
        p.fillRect(0, top, w, self.foot, QColor(ink.foot))
        p.setPen(QColor(ink.rule))
        p.drawLine(0, top, w, top)
        cy = top + self.foot // 2
        p.setFont(_font(self.font(), 13))

        def hint(x, name, width, action):
            end = _key(p, x, cy, width, name, ink) + 8
            p.setPen(QColor(ink.quiet))
            p.drawText(QRect(end, cy - 16, 80, 32), _ALIGN, action)
            return end + p.fontMetrics().horizontalAdvance(action) + 22

        action, choices = self._painted_hints = self._hints()
        if choices and w >= 350:
            end = hint(25, 'Tab', 36, 'Next')
            if w >= 515:
                hint(_key(p, end, cy, 24, '@arrow-fat-up', ink) + 4, 'Tab', 36, 'Previous')
        if action:
            hint(w - _ENTER_INSET, 'Enter', 45, action)
        hint(w - 105, 'Esc', 33, 'Close')


class _View(_Palette):
    def __init__(self, window):
        super().__init__(window)
        self.field = QLineEdit(self.surface)
        self.field.setAccessibleName('Search or enter an address')
        self.field.setPlaceholderText('Search or enter an address')
        self.field.setFrame(False)
        self.engine_button = self._button('Search engine', 'Alt+E', _Selector)
        self.destination_button = self._button('Open in', 'Alt+D', _Selector)
        self.results = _Results(self.surface)
        self.results.setAccessibleName('Search results')
        self.results.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.results.setFrameShape(QFrame.Shape.NoFrame)
        self.results.setMouseTracking(True)
        self.results.setCursor(Qt.CursorShape.PointingHandCursor)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.results.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        # A changed block larger than the viewport is cheaper to repaint
        # than testing Qt's default 200 indexes for visibility one by one.
        if hasattr(self.results, 'setUpdateThreshold'):  # Qt 6.9+
            self.results.setUpdateThreshold(_MAX_RESULTS // _ROW + 1)
        self.model = _Rows(self)
        self.results.setModel(self.model)
        self.painter = _ResultPainter(self)
        self.results.setItemDelegate(self.painter)
        self.results.selectionModel().currentChanged.connect(self.update_footer)
        self.retheme()

    def _result_height(self, room):
        height = 0
        for item in self.model.items:
            height += _HEIGHTS.get(item.kind, _ROW)
            if height >= room:
                return room
        return height

    def _trailing(self):
        return self.destination_button.text()

    def _place_controls(self, w, small):
        self.engine_button.setGeometry(10 if small else 18, self.cy - 20, 51 if small else 60, 40)
        self.destination_button.setFont(_font(self.font(), 14, QFont.Weight.Medium))
        dest = 48 if small else self.destination_button.fontMetrics().horizontalAdvance(self._trailing()) + 74
        self.destination_button.setGeometry(w - dest - (13 if small else 25), self.cy - 17, dest, 34)
        return self.destination_button.x()

    def _hints(self):
        item = self.selected()
        if not item:
            return '', False
        if item.kind == 'tab':
            return 'Switch', True
        return ('Search' if item.kind in ('search', 'suggestion', 'recent') else 'Open'), True

    def selected(self):
        index = self.results.currentIndex()
        return self.model.items[index.row()] if index.isValid() else None

    def select(self, row):
        index = self.model.index(row, 0)
        self.results.setCurrentIndex(index)
        self.results.scrollTo(index)


MainWindow._zen_aurora_ink = _Ink
MainWindow._zen_aurora_frame = staticmethod(_frame)
MainWindow._zen_transfer_icon = staticmethod(_transfer_icon)
MainWindow._zen_aurora_palette = _Palette
MainWindow._zen_aurora_view = _View
