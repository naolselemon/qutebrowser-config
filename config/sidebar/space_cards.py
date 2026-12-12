"""Tabbed Space covers and their heading controls, in live rail coordinates."""

from bisect import bisect_right
from functools import lru_cache
from zlib import crc32

from qutebrowser.api import config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEvent, QPointF, QRect, QRectF, QSize, Qt
from qutebrowser.qt.gui import QColor, QCursor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from qutebrowser.qt.widgets import QGridLayout, QLabel, QToolButton, QWidget, QWidgetAction


# Save names, not RGB values: a folder should work in both theme modes.
_INKS = {
    'rose': ('#ffa8bc', '#a13455'),
    'coral': ('#ffab91', '#a34427'),
    'amber': ('#ffd091', '#86500c'),
    'fern': ('#a7db89', '#3f712c'),
    'mint': ('#77e0c3', '#006d5a'),
    'violet': ('#c6acff', '#7140a7'),
    'blue': ('#96bfff', '#265ba4'),
    'sky': ('#93ccff', '#216792'),
    'cyan': ('#97dce8', '#166676'),
    'slate': ('#b7c4de', '#475777'),
}
_COVERS = {
    'development': ('code', 'blue'),
    'design': ('pen-nib', 'violet'),
    'reading list': ('books', 'amber'),
    'music': ('headphones', 'mint'),
    'work': ('briefcase', 'sky'),
    'research': ('planet', 'cyan'),
    'personal': ('star', 'rose'),
    'archive': ('archive', 'slate'),
}
_ALIASES = {'dev': 'development', 'code': 'development', 'reading': 'reading list',
            'books': 'reading list', 'audio': 'music'}
_ICONS = ('folder-simple', 'folder-simple-fill', *(icon for icon, _ in _COVERS.values()))
_DEFAULTS = tuple(color for _, color in _COVERS.values())
_AUTO = ('', '')
_PITCH = MainWindow._zen_rail_metrics[-1]


@lru_cache(maxsize=128)
def _cover(root):
    key = root.casefold()
    entry = _COVERS.get(_ALIASES.get(key, key))
    if entry:
        return entry
    # Python's string hash changes between runs. A saved Space should not.
    return 'folder-simple', _DEFAULTS[crc32(key.encode()) % len(_DEFAULTS)]


def _color(key):
    dark, light = _INKS[key]
    return QColor(light if MainWindow._zen_theme_palette['mode'] == 'light' else dark)


def _default_color(spaces, path):
    root, sep, _ = path.partition('/')
    if sep and (color := spaces.appearance.get(root, _AUTO)[1]):
        return color
    return _cover(root)[1]


def _accent(spaces, path):
    return _color(spaces.appearance.get(path, _AUTO)[1] or _default_color(spaces, path))


def _default_icon(path, depth):
    return 'folder-simple-fill' if depth else _cover(path.partition('/')[0])[0]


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
        glyph = spaces.appearance.get(name, _AUTO)[0] or _default_icon(name, depth)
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
        ink = _accent(spaces, name)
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
                heading_ink = _accent(spaces, path) if path != name else ink
                _heading(painter, bar, spaces, entry, heading_ink, paper, foreground, fonts, path == active, favicons)
            entry = next(headings, None)
        if end > top + _PITCH:
            painter.setPen(branch)
            painter.drawLine(QPointF(x, max(top + _PITCH - 8, damage.top() - 1)),
                             QPointF(x, min(stop, damage.bottom() + 1)))
        top = end
    painter.restore()


class _Swatch(QToolButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(self.key))
        p.drawEllipse(QRectF(self.rect()).center(), 8., 8.)
        p.end()


class _Picker(QWidget):
    """Stage both choices in one popup. Escape or a click away discards the draft."""

    def __init__(self, bar, path, menu):
        super().__init__()
        self.bar, self.path, self.menu = bar, path, menu
        spaces = bar._zen_spaces
        self.resume_hide = bar._auto_hide_timer.isActive()
        bar._auto_hide_timer.stop()
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        theme = MainWindow._zen_theme_palette
        menu.setStyleSheet(f'''
            QMenu {{ background: {theme['lighter_background']}; border: 1px solid {theme['muted']}; }}
            QLabel, QToolButton {{ background: transparent; color: {theme['foreground']}; }}
            QToolButton {{ border: 1px solid transparent; border-radius: 5px; }}
            QToolButton:hover, QToolButton:focus {{ background: {theme['selection']}; border-color: {theme['muted']}; }}
            QToolButton:checked, QToolButton#apply {{ border-color: {theme['accent']}; }}
            QToolButton:focus {{ border-color: {theme['foreground']}; }}
        ''')
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 8, 10, 10)
        grid.setSpacing(4)
        self.preview = QLabel(self)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.preview, 0, 0)
        title = QLabel(self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setFont(_font(bar, 13, QFont.Weight.DemiBold))
        title.setText(title.fontMetrics().elidedText(spaces.heading_info[path][0], Qt.TextElideMode.ElideRight, 138))
        title.setFixedHeight(28)
        grid.addWidget(title, 0, 1, 1, 4)

        self.buttons = []
        self.choices = [None, None]
        appearance = spaces.appearance.get(path, _AUTO)
        for group, (kind, keys) in enumerate(((QToolButton, _ICONS), (_Swatch, _INKS))):
            for i, key in enumerate(keys):
                name = key.replace('-', ' ').capitalize()
                button = kind(self)
                button.field, button.key = group, key
                button.setFixedSize(32, 30)
                button.setCheckable(True)
                if key == appearance[group]:
                    button.setChecked(True)
                    self.choices[group] = button
                if kind is QToolButton:
                    button.setIconSize(QSize(19, 19))
                    button.setIcon(MainWindow._zen_space_icon(key, QColor(theme['foreground'])))
                button.setToolTip(name)
                button.setAccessibleName(name)
                button.clicked.connect(self._pick)
                grid.addWidget(button, 1 + 2 * group + i // 5, i % 5)
                self.buttons.append(button)
        for label, col, span in (('Automatic', 0, 3), ('Apply', 3, 2)):
            button = QToolButton(self)
            button.setText(label)
            button.setAccessibleName(label)
            button.setObjectName(label.lower())
            button.setFixedSize(36 * span - 4, 30)
            button.clicked.connect(self._commit)
            grid.addWidget(button, 5, col, 1, span)
            self.buttons.append(button)
        for button in self.buttons:
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._refresh()

    def _pick(self):
        # Picking a checked option again returns just that field to Automatic.
        choice = self.sender()
        previous = self.choices[choice.field]
        if previous is not None and previous is not choice:
            previous.setChecked(False)
        self.choices[choice.field] = choice if choice.isChecked() else None
        self._refresh()

    def _refresh(self):
        spaces = self.bar._zen_spaces
        self.draft = tuple(b.key if b is not None else '' for b in self.choices)
        glyph = self.draft[0] or _default_icon(self.path, _depth(spaces, self.path))
        ink = _color(self.draft[1] or _default_color(spaces, self.path))
        self.preview.setPixmap(MainWindow._zen_space_icon(glyph, ink).pixmap(QSize(20, 20), self.devicePixelRatioF()))

    def _commit(self):
        values = _AUTO if self.sender().objectName() == 'automatic' else self.draft
        self.menu.close()
        self.bar._zen_spaces.style_folder(self.path, *values)

    def eventFilter(self, watched, event):
        # _SpaceMenu receives window keys before qutebrowser. Let Qt handle Escape.
        if event.type() == QEvent.Type.MouseButtonPress:
            self.menu.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        elif event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.RightButton:
            return True  # The press that opened this popup belonged to the heading.
        elif event.type() == QEvent.Type.KeyPress:
            key = event.key()
            current = self.menu.focusWidget()
            if current not in self.buttons:
                current = self.buttons[0]
            if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                current.click()
                return True
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                # Preserve the column even when landing on the two wide footer actions.
                grid = self.layout()
                row, col, _, span = grid.getItemPosition(grid.indexOf(current))
                delta = 1 if key == Qt.Key.Key_Down else -1
                row = 1 + (row - 1 + delta) % (grid.rowCount() - 1)
                target = grid.itemAtPosition(row, col + span // 2).widget()
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                delta = -1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Backtab) else 1
                target = self.buttons[(self.buttons.index(current) + delta) % len(self.buttons)]
            else:
                return False
            target.setFocus(Qt.FocusReason.TabFocusReason)
            return True
        return False

    def hidden(self):
        objects.qapp.removeEventFilter(self.menu)
        self.bar._zen_space_picker = None
        self.menu.deleteLater()
        hover = getattr(self.bar.window(), '_zen_hover_sidebar', None)
        if hover is not None and hover.side is not None and self.bar.isVisible():
            hover._pointer(QCursor.pos(), Qt.MouseButton.NoButton)
            if self.resume_hide and not hover.held:
                self.bar._auto_hide_timer.start()


def _dismiss(bar):
    menu = getattr(bar, '_zen_space_picker', None)
    if menu is not None:
        menu.close()


def _customize(bar, path, global_point):
    _dismiss(bar)
    menu = bar._zen_space_picker = MainWindow._zen_space_menu(bar._zen_spaces.window)
    menu.setAccessibleName('Customize Space')
    panel = _Picker(bar, path, menu)
    action = QWidgetAction(menu)
    action.setDefaultWidget(panel)
    menu.addAction(action)
    menu.aboutToHide.connect(panel.hidden)
    menu.installEventFilter(panel)
    objects.qapp.installEventFilter(menu)
    menu.popup(global_point)
    panel.buttons[0].setFocus(Qt.FocusReason.PopupFocusReason)


class _SpaceCards:
    paint = staticmethod(_paint)
    part = staticmethod(_part)
    accent = staticmethod(_accent)
    icons = _ICONS
    colors = tuple(_INKS)
    customize = staticmethod(_customize)
    dismiss = staticmethod(_dismiss)

    @staticmethod
    def inset(spaces, name, width):
        return _left(_depth(spaces, name), width)


MainWindow._zen_space_cards = _SpaceCards
