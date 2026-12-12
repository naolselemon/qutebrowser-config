"""An on-demand Aurora library backed by this window's native DownloadModel."""

from functools import partial
from html import escape
import os
import stat

from qutebrowser.api import cmdutils
from qutebrowser.browser.downloadview import DownloadView
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import (
    QEvent, QFile, QIODevice, QObject, QPoint, QRect, QRectF, QSize, QThreadPool,
    Qt, pyqtSignal, pyqtSlot,
)
from qutebrowser.qt.gui import QColor, QFont, QImage, QImageReader, QPainter, QPainterPath, QPixmap
from qutebrowser.qt.widgets import (
    QFrame, QLabel, QLineEdit, QProgressBar, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)
from qutebrowser.utils import objreg, usertypes, utils


_ACTIONS = {
    'active': ('Cancel', 'x-circle'),
    'complete': ('Open folder', 'folder-open'),
    'failed': ('Retry', 'arrow-clockwise'),
    'canceled': ('Dismiss', 'x'),
}
_STATUS = {'complete': 'check-circle', 'failed': 'warning-circle', 'canceled': 'prohibit'}
_FORMATS = {'.png': b'png', '.jpg': b'jpeg', '.jpeg': b'jpeg', '.webp': b'webp'}
_ICON = 48


def _phase(item):
    if not item.done:
        return 'active'
    if item.successful:
        return 'complete'
    return 'failed' if item.error_msg is not None else 'canceled'


def _size(n):
    size = utils.format_size(n)
    value = size.rstrip('kMGTPEZY')
    return f"{value.rstrip('0').rstrip('.')} {size[len(value):].upper()}B"


def _glyph(name, color):
    return MainWindow._zen_space_icon(name, QColor(color))


def _button(parent, name, handler, tooltip=None):
    button = QToolButton(parent)
    button.setAccessibleName(name)
    button.setToolTip(tooltip or name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    button.setIconSize(QSize(21, 21))
    button.clicked.connect(handler)
    return button


class _Preview(QObject):
    """Read only bounded regular files, off the GUI thread, with an explicit raster codec."""

    ready = pyqtSignal(QImage)

    def load(self, path, codec):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                source = QFile()
                if (not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024 or
                        not source.open(fd, QIODevice.OpenModeFlag.ReadOnly)):
                    return
                reader = QImageReader(source, codec)
                reader.setAutoDetectImageFormat(False)
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isEmpty() or size.width() * size.height() > 12_000_000:
                    return
                if min(size.width(), size.height()) > 2 * _ICON:
                    reader.setScaledSize(size.scaled(2 * _ICON, 2 * _ICON,
                                                    Qt.AspectRatioMode.KeepAspectRatioByExpanding))
                image = reader.read()
                if not image.isNull():
                    self.ready.emit(image)
            finally:
                os.close(fd)
        except OSError:
            # The file might have been moved or deleted since the download.
            return


class _Literal(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._full = ''

    def display(self, text):
        if text != self._full:
            self._full = text
            self.setAccessibleName(text)
            self.setToolTip(f'<qt>{escape(text)}</qt>' if text else '')
            self._elide()

    def _elide(self):
        text = self._full.replace('\n', ' ').replace('\r', ' ')
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        self._elide()


class _TransferRow(QWidget):
    def __init__(self, panel, item):
        super().__init__(panel._content)
        self.panel = panel
        self.item = item
        self._state = None
        self._preview = self._thumbnail = None
        self._icon = QLabel(self)
        self._filename = _Literal(self)
        self._filename.setObjectName('zen-transfer-filename')
        self._host = _Literal(self)
        url = item.url()
        self.source = url.host() or ('Local file' if url.isLocalFile() else url.scheme())
        self._host.display(self.source)
        self._details = _Literal(self)
        self._status = QLabel(self)
        self._badge = QLabel(self)
        self._percent = QLabel(self)
        self._percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._percent.setObjectName('zen-transfer-percent')
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 1000)
        self._progress.setTextVisible(False)
        self._progress.setAccessibleName('Download progress')
        self._action = _button(self, '', self._activate)
        self._action.setObjectName('zen-transfer-action')
        self._more = _button(self, 'More actions', self._show_menu)
        self.refresh()

    def _show_menu(self):
        self.panel.open_menu(self.item, self._more.mapToGlobal(QPoint(0, self._more.height())))

    def contextMenuEvent(self, event):
        self.panel.open_menu(self.item, event.globalPos())

    def _activate(self):
        item = self.item
        # WebEngine can finish just before the next model update.
        if _phase(item) != self.phase:
            self.panel._sync()
        elif self.phase == 'complete':
            item.open_file(open_dir=True)
        elif self.phase == 'active':
            item.cancel()
        elif self.phase == 'failed':
            item.try_retry()
        else:
            item.remove()

    def refresh(self):
        item = self.item
        stats = item.stats
        phase = _phase(item)
        state = (phase, item.basename, stats.done, stats.total, item.error_msg)
        if state == self._state:
            return False
        changed = self._state is None or self.phase != phase or self._state[1] != item.basename
        self._state = state
        if changed:
            self.phase = phase
            self._filename.display(item.basename)
            self._preview = self._thumbnail = None
            label, _ = _ACTIONS[phase]
            self._action.setAccessibleName(label)
            self._action.setToolTip(label)
            self._status.setText(phase.capitalize())
            self._status.setVisible(item.done)
            self._badge.setVisible(item.done)
            self._progress.setVisible(not item.done)
            self._percent.setVisible(not item.done)
            self.retheme()
            self._place()
            self.update()
        if phase == 'active':
            done, total = stats.done, stats.total
            known = done is not None and bool(total)
            value = min(1000, done * 1000 // total) if known else 0
            self._progress.setValue(value)
            self._percent.setText(f'{value / 10:g}%' if known else '')
            if done is None:
                detail = 'Preparing…'
            elif not total:
                detail = f'{_size(done)} received'
            else:
                detail = f'{_size(done)} / {_size(total)}'
        elif phase == 'complete':
            size = stats.total if stats.total is not None else stats.done
            detail = _size(size) if size is not None else ''
        else:
            detail = item.error_msg or ''
            # Qt embeds the entire request URL before the server's reason.
            if '://' in detail:
                detail = detail.rpartition(': ')[2]
        self._details.display(detail)
        return changed

    def retheme(self):
        ink = self.panel.ink
        self._icon.setPixmap(self._thumbnail or MainWindow._zen_transfer_icon(
            self.item.basename, ink, _ICON))
        self._more.setIcon(_glyph('dots-three', ink.quiet))
        self._action.setIcon(_glyph(_ACTIONS[self.phase][1], ink.text))
        self._details.setStyleSheet(f'color: {ink.text if self.phase == "active" else ink.quiet}')
        if self.phase != 'active':
            color = {'complete': ink.accent, 'failed': ink.danger, 'canceled': ink.quiet}[self.phase]
            self._status.setStyleSheet(f'color: {color}; font-weight: 500; font-size: 15px')
            self._badge.setPixmap(_glyph(_STATUS[self.phase], color).pixmap(19, 19))

    @pyqtSlot(QImage)
    def _set_thumbnail(self, image):
        if not self._preview or self.sender() is not self._preview:
            return
        side = min(image.width(), image.height())
        crop = QRect((image.width() - side) // 2, (image.height() - side) // 2, side, side)
        pixmap = QPixmap(_ICON * 2, _ICON * 2)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        mask = QPainterPath()
        mask.addRoundedRect(QRectF(0, 0, _ICON, _ICON), 11, 11)
        p.setClipPath(mask)
        p.drawImage(QRect(0, 0, _ICON, _ICON), image, crop)
        p.end()
        self._thumbnail = pixmap
        self._icon.setPixmap(pixmap)

    def paintEvent(self, event):
        if self.y():
            p = QPainter(self)
            p.setPen(QColor(self.panel.ink.rule))
            p.drawLine(0, 0, self.width() - 1, 0)
            p.end()
        # Only request a preview when the row actually scrolls into view.
        if self.phase == 'complete' and self._preview is None:
            path = self.item._get_open_filename()
            self._preview = False
            if isinstance(path, str) and os.path.isabs(path):
                codec = _FORMATS.get(os.path.splitext(path)[1].lower())
                if codec:
                    self._preview = _Preview()
                    self._preview.ready.connect(self._set_thumbnail, Qt.ConnectionType.QueuedConnection)
                    self.panel.previews.start(partial(self._preview.load, path, codec))

    def resizeEvent(self, event):
        self._place()

    def _place(self):
        w, cy = self.width(), self.height() // 2
        compact = self.panel.compact
        self._icon.setGeometry(0, 12 if compact else cy - 24, _ICON, _ICON)
        self._action.setGeometry(w - 77, cy - 19, 39, 38)
        self._more.setGeometry(w - 35, cy - 19, 35, 38)
        x = 60 if compact else 65
        status = x if compact else w - min(345, w // 2 + 30)
        right = w - (85 if compact else 102)
        name_width = (right if compact else status - 18) - x
        top = 12 if compact else cy - 24
        self._filename.setGeometry(x, top, name_width, 24)
        self._host.setGeometry(x, top + 25, name_width, 21)
        y = 62 if compact else cy - 24
        if self.phase == 'active':
            self._details.setGeometry(status, y, right - status - 53, 23)
            self._percent.setGeometry(right - 53, y, 53, 23)
            self._progress.setGeometry(status, y + 33, right - status, 5)
        else:
            self._badge.setGeometry(status, y + 2, 20, 20)
            self._status.setGeometry(status + 26, y, right - status - 26, 23)
            self._details.setGeometry(status, y + 25, right - status, 21)


class _Filter(QToolButton):
    def __init__(self, panel, scope):
        super().__init__(panel.surface)
        self.panel = panel
        self.count = 0
        self.setText(scope.capitalize())
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(partial(panel._filter, scope))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = self.panel.ink
        selected = self.isChecked()
        color = QColor(ink.accent if selected or self.hasFocus() else ink.text if self.underMouse() else ink.quiet)
        number = str(self.count)
        width = max(23, p.fontMetrics().horizontalAdvance(number) + 10)
        label = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width() - width - 6)
        x = p.fontMetrics().horizontalAdvance(label) + 6
        cy = self.height() // 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ink.selected if selected else ink.key))
        p.drawRoundedRect(x, cy - 10, width, 20, 6, 6)
        p.setPen(color)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        p.drawText(QRect(x, cy - 10, width, 20), Qt.AlignmentFlag.AlignCenter, number)
        if selected:
            p.fillRect(0, self.height() - 3, x + width, 3, QColor(ink.accent))
        p.end()


class _Library(QWidget):
    _zen_download_library = True

    def __init__(self, window, fullscreen):
        super().__init__(window)
        self.hide()
        self.setObjectName('zen-download-library')
        self.setAccessibleName('Downloads')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._window = window
        self._fullscreen = fullscreen
        self._open = self._comma = self.compact = False
        self._menu = None
        self._rows = []
        self.previews = QThreadPool(self)
        self.previews.setMaxThreadCount(2)
        self.surface = QWidget(self)
        self.surface.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self._title = QLabel('Downloads', self.surface)
        self._title.setObjectName('zen-download-title')
        self._logo = QLabel(self.surface)
        model = self._model()
        self._clear = _button(self.surface, 'Clear finished', model.download_clear)
        self._close = _button(self.surface, 'Close downloads', self.dismiss, 'Close downloads (Esc)')
        self._search = _button(self.surface, 'Search downloads', self._toggle_search, 'Search downloads (Ctrl+F)')
        self.field = QLineEdit(self.surface)
        self.field.setAccessibleName('Search downloads')
        self.field.setPlaceholderText('Search by file or site')
        self.field.hide()
        self.field.textChanged.connect(self._filter_rows)
        self.scope = 'all'
        self.filters = {scope: _Filter(self, scope) for scope in ('all', 'active', 'complete', 'failed')}
        self.filters['all'].setChecked(True)
        self._empty = QLabel(self.surface)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll = QScrollArea(self.surface)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidgetResizable(True)
        self._content = QWidget()
        self._transfers = QVBoxLayout(self._content)
        self._transfers.setContentsMargins(0, 0, 0, 0)
        self._transfers.setSpacing(0)
        self._transfers.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._scroll.setWidget(self._content)
        self._scroll.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        self.refresh_theme()
        for index, item in enumerate(model):
            self._insert(index, item)
        self._filter_rows()
        model.rowsInserted.connect(self._on_insert)
        model.rowsRemoved.connect(self._on_remove)
        model.dataChanged.connect(self._sync)
        modeman.instance(window.win_id).entered.connect(self._entered)

    def _model(self):
        return self._window._download_model

    def refresh_theme(self):
        ink = self.ink = MainWindow._zen_aurora_ink()
        self.setFont(QFont('Adwaita Sans'))
        self.setStyleSheet(f'''
            QLabel, QToolButton, QLineEdit {{ background: transparent; color: {ink.quiet};
                font-size: 14px; border: none; padding: 0; }}
            QLabel#zen-download-title {{ color: {ink.text}; font-size: 24px; font-weight: 600; }}
            QLabel#zen-transfer-filename {{ color: {ink.text}; font-size: 17px; font-weight: 600; }}
            QLabel#zen-transfer-percent {{ color: {ink.accent}; font-weight: 500; }}
            QToolButton {{ font-size: 15px; border-radius: 9px; }}
            QToolButton#zen-transfer-action {{ background: {ink.key}; border: 1px solid {ink.rule}; }}
            QToolButton:hover, QToolButton:focus {{ background: {ink.hover}; }}
            QToolButton#zen-transfer-action:hover, QToolButton:focus {{ border: 1px solid {ink.edge}; }}
            QLineEdit {{ background: {ink.field}; border: 1px solid {ink.edge}; border-radius: 9px;
                color: {ink.text}; padding: 0 10px; selection-background-color: {ink.selected};
                selection-color: {ink.text}; }}
            QProgressBar {{ border: none; background: {ink.track}; border-radius: 2px; }}
            QProgressBar::chunk {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {ink.edge}, stop:1 {ink.accent}); border-radius: 2px; }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {ink.rim}; min-height: 20px; border-radius: 2px; }}
            QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {{ height: 0; }}
            QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical {{ background: transparent; }}
        ''')
        self._logo.setPixmap(_glyph('download', ink.accent).pixmap(26, 26))
        self._clear.setIcon(_glyph('broom', ink.quiet))
        self._close.setIcon(_glyph('x', ink.quiet))
        self._search.setIcon(_glyph('magnifying-glass', ink.quiet))
        for row in self._rows:
            row.retheme()
        self.update()

    def _insert(self, index, item):
        row = _TransferRow(self, item)
        row.setFixedHeight(120 if self.compact else 86)
        # The model groups the two managers; a network row may insert in the middle.
        self._transfers.insertWidget(len(self._rows) - index, row)
        self._rows.insert(index, row)

    def _on_insert(self, _parent, first, last):
        for index in range(first, last + 1):
            self._insert(index, self._model()[index])
        self._filter_rows()
        self._scroll.verticalScrollBar().setValue(0)

    def _on_remove(self, _parent, first, last):
        if self._menu:
            self._menu.close()
        for row in self._rows[first:last + 1]:
            self._transfers.removeWidget(row)
            row.hide()
            row.deleteLater()
        del self._rows[first:last + 1]
        self._filter_rows()

    @pyqtSlot()
    def _sync(self):
        # The native model also emits periodic whole-list updates when idle.
        # _show catches up before painting, including after fullscreen.
        if not self._open or self._fullscreen:
            return
        changed = False
        for row in self._rows:
            changed |= row.refresh()
        if changed:
            if self._menu:
                self._menu.close()
            self._filter_rows()

    def _filter(self, scope):
        self.scope = scope
        self._filter_rows()
        self._scroll.verticalScrollBar().setValue(0)

    def _filter_rows(self):
        query = self.field.text().strip().casefold()
        counts = dict.fromkeys(self.filters, 0)
        finished = False
        for row in self._rows:
            finished |= row.item.done
            matches = not query or query in row.item.basename.casefold() or query in row.source.casefold()
            if matches:
                counts['all'] += 1
                if row.phase in counts:
                    counts[row.phase] += 1
            row.setVisible(matches and self.scope in ('all', row.phase))
        for key, button in self.filters.items():
            button.count = counts[key]
            button.setAccessibleName(f'{button.text()} ({button.count})')
            button.update()
        self._clear.setEnabled(finished)
        empty = not counts[self.scope]
        self._scroll.setVisible(not empty)
        self._empty.setVisible(empty)
        self._empty.setText('No matching downloads' if query else 'No downloads yet' if not self._rows
                            else f'No {self.scope} downloads')
        self.reposition()

    def open_menu(self, item, position):
        if self._menu:
            self._menu.close()
        menu = self._menu = MainWindow._zen_space_menu(self._window)
        menu.setAccessibleName('Download actions')
        ink = self.ink
        menu.setStyleSheet(f'''
            QMenu {{ background: {ink.base}; color: {ink.text}; border: 1px solid {ink.rule}; padding: 5px; }}
            QMenu::item {{ padding: 6px 12px; border-radius: 5px; }}
            QMenu::item:selected {{ background: {ink.selected}; }}
        ''')
        phase = _phase(item)
        for label, handler in DownloadView._get_menu_actions(self, item):
            if label is None:
                menu.addSeparator()
            else:
                menu.addAction(label).triggered.connect(partial(self._invoke, item, phase, handler))
        menu.aboutToHide.connect(self._close_menu)
        objects.qapp.installEventFilter(menu)
        menu.popup(position)

    def _invoke(self, item, phase, handler):
        # Do not dispatch a stale Cancel to an item which has just finished.
        if _phase(item) == phase:
            handler()
        else:
            self._sync()

    def _close_menu(self):
        objects.qapp.removeEventFilter(self._menu)
        self._menu.deleteLater()
        self._menu = None

    def _toggle_search(self):
        if self.field.isHidden():
            self._focus_search()
        else:
            self.field.hide()
            self.field.clear()
            self.setFocus()
            self.reposition()

    def _focus_search(self):
        self.field.show()
        self.reposition()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.field.selectAll()

    def _entered(self, mode, _win_id):
        if self._open and mode not in (usertypes.KeyMode.normal, usertypes.KeyMode.insert):
            self.dismiss()

    def dismiss(self):
        self._open = False
        self._hide()
        self.field.hide()
        self.field.clear()
        self.filters['all'].setChecked(True)
        self._filter('all')

    def _hide(self):
        objects.qapp.removeEventFilter(self)
        if self._menu:
            self._menu.close()
        browser = self._window.tabbed_browser
        if self.focusWidget() and self.focusWidget().hasFocus() and not browser.is_shutting_down:
            current = browser.widget.currentWidget()
            if current is not None:
                current.setFocus(Qt.FocusReason.OtherFocusReason)
        self.hide()

    def toggle(self):
        if self._open:
            self.dismiss()
            return
        if previous := getattr(self._window, '_zen_aurora', None):
            previous.dismiss()
        if modeman.instance(self._window.win_id).mode not in (usertypes.KeyMode.normal, usertypes.KeyMode.insert):
            raise cmdutils.CommandError('Leave the current mode before opening Downloads.')
        self._open = True
        self._show()

    def _show(self):
        if self._fullscreen:
            return
        self._comma = False
        self._sync()
        self.reposition()
        self.show()
        self.stackUnder(self._window._prompt_container)
        target = self if self.field.isHidden() else self.field
        target.setFocus(Qt.FocusReason.ShortcutFocusReason)
        objects.qapp.installEventFilter(self)

    @pyqtSlot(bool)
    def on_fullscreen_requested(self, fullscreen):
        self._fullscreen = fullscreen
        if self._open:
            if fullscreen:
                self._hide()
            elif self.isHidden():
                self._show()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self._window:
            if kind == QEvent.Type.Resize:
                self.reposition()
            elif kind == QEvent.Type.Hide:
                self.dismiss()
        elif kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if objects.qapp.activePopupWidget():
                return False
            target = self.focusWidget() or self
            if watched is self._window.windowHandle():
                # Route keys before qutebrowser's window-level key parser.
                objects.qapp.sendEvent(target, event)
                return True
            if kind == QEvent.Type.KeyPress and watched is target:
                key, mods = event.key(), event.modifiers()
                comma = self._comma
                self._comma = False
                if key == Qt.Key.Key_Escape:
                    self.dismiss()
                    return True
                if mods == Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_F:
                    self._focus_search()
                    return True
                if watched is not self.field and not mods:
                    self._comma = key == Qt.Key.Key_Comma
                    if comma and key == Qt.Key.Key_D:
                        self.dismiss()
                        return True
        return False

    def mouseReleaseEvent(self, event):
        if not self.surface.geometry().contains(event.position().toPoint()):
            self.dismiss()

    def reposition(self):
        if not self._open or self._fullscreen:
            return
        self.setGeometry(self._window.rect())
        w = min(684, max(1, self.width() - 24))
        small = w < 640
        if self.compact != small:
            self.compact = small
            for row in self._rows:
                row.setFixedHeight(120 if small else 86)
        margin = 14 if small else 28
        narrow = w < 442
        self._head = 142 if narrow else 118
        rows = min(5, max(1, len(self._rows)))
        h = min(self._head + rows * (120 if small else 86) + 10, max(1, self.height() - 24))
        self.surface.setGeometry((self.width() - w) // 2, (self.height() - h) // 2, w, h)
        title = not small or self.field.isHidden()
        self._title.setVisible(title)
        self._logo.setVisible(title)
        self._logo.setGeometry(margin, 22, 28, 28)
        self._title.setGeometry(margin + 38, 15, 170, 41)
        self._clear.setGeometry(w - margin - 67, 17, 37, 37)
        self._close.setGeometry(w - margin - 28, 17, 37, 37)
        left = 240 if title else margin
        self.field.setGeometry(left, 17, max(1, w - margin - 76 - left), 37)
        self._search.setGeometry(w - margin - 28, self._head - 48, 37, 37)
        available = w - 2 * margin - 32
        x = margin
        for i, button in enumerate(self.filters.values()):
            if narrow:
                cell = available // 2
                button.setGeometry(margin + (i % 2) * cell, 62 + (i // 2) * 40, cell - 4, 40)
            else:
                cell = min(462, available) * (17, 25, 32, 26)[i] // 100
                button.setGeometry(x, 61, cell - 4, 57)
                x += cell
        body = QRect(margin, self._head, w - 2 * margin, max(1, h - self._head - 10))
        self._scroll.setGeometry(body)
        self._empty.setGeometry(body)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(event.rect(), QColor(3, 9, 20, 94))
        rect = self.surface.geometry()
        p.setPen(Qt.PenStyle.NoPen)
        for spread in range(22, 0, -2):
            p.setBrush(QColor(2, 5, 12, 2 + (22 - spread) // 2))
            p.drawRoundedRect(rect.adjusted(-spread, 6 - spread, spread, 6 + spread),
                              20 + spread, 20 + spread)
        MainWindow._zen_aurora_frame(p, rect, self.ink)
        p.setPen(QColor(self.ink.rule))
        p.drawLine(rect.left() + 1, rect.top() + self._head, rect.right() - 1, rect.top() + self._head)
        p.end()


_native_add_widgets = getattr(MainWindow._add_widgets, '_zen_dock_original', MainWindow._add_widgets)


def _add_widgets(window):
    _native_add_widgets(window)
    if getattr(window._downloadview, '_zen_download_library', False):
        # Native status-bar settings can re-run the layout builder.
        window._vbox.removeWidget(window._downloadview)
        window._downloadview.reposition()


def _install(window):
    old = window._downloadview
    if getattr(old, '_zen_download_library', False):
        old.refresh_theme()
        return
    fullscreen = window.tabbed_browser.cur_fullscreen_requested
    fullscreen.disconnect(old.on_fullscreen_requested)
    window._vbox.removeWidget(old)
    # A hidden legacy dock is not evidence of a fullscreen page.
    active = getattr(old, '_fullscreen', old.isHidden())
    if getattr(old, '_zen_download_dock', False):
        old._page_area.removeEventFilter(old)
        if old._menu:
            old._menu.close()
        old.on_fullscreen_requested(True)
    old.hide()
    old.deleteLater()
    window._downloadview = _Library(window, active)
    fullscreen.connect(window._downloadview.on_fullscreen_requested)


def _retheme(window):
    if getattr(window._downloadview, '_zen_download_library', False):
        window._downloadview.refresh_theme()


objects.commands.pop('zen-toggle-downloads', None)


@cmdutils.register(name='zen-toggle-downloads')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def toggle_downloads(win_id):
    """Show or hide the Downloads library without interrupting transfers."""
    window = objreg.window_registry[win_id]
    window._downloadview.toggle()


_add_widgets._zen_dock_original = _native_add_widgets
MainWindow._add_widgets = _add_widgets
MainWindow._zen_download_install = staticmethod(_install)
MainWindow._zen_download_retheme = staticmethod(_retheme)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
