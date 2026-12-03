"""Bottom-right transfer dock for qutebrowser's existing download model."""

from html import escape

from qutebrowser.api import cmdutils
from qutebrowser.browser.downloadview import DownloadView
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEvent, QPoint, QPointF, QRect, QRectF, QTimer, Qt, pyqtSlot
from qutebrowser.qt.gui import QColor, QFont, QPainter, QPainterPath, QPen
from qutebrowser.qt.widgets import (
    QFrame, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)
from qutebrowser.utils import objreg, utils


_WIDTH = 354
_GAP = 14
_ROW_HEIGHT = 60
_HEADER_HEIGHT = 25
_VERTICAL_CHROME = 10 + _HEADER_HEIGHT + 7 + 10


def _button(text, parent):
    button = QPushButton(text, parent)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class _Filename(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self._name = ''
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_filename(self, name):
        if name != self._name:
            self._name = name
            self.setAccessibleName(name)
            self.setToolTip(f'<qt>{escape(name)}</qt>')
            self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self._name, Qt.TextElideMode.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()


class _TransferRow(QFrame):
    def __init__(self, dock, item):
        super().__init__(dock._content)
        self.item = item
        self._state = None
        self.setObjectName('zen-transfer-row')
        self.setFixedHeight(_ROW_HEIGHT)
        self._filename = _Filename(self)
        self._filename.setObjectName('zen-transfer-filename')
        self._details = QLabel(self)
        self._details.setTextFormat(Qt.TextFormat.PlainText)
        self._details.setObjectName('zen-transfer-details')
        self._details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._progress = QProgressBar(self)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(3)
        self._progress.setRange(0, 1000)
        self._action = _button('', self)
        self._action.clicked.connect(self._activate)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: dock.open_menu(item, self.mapToGlobal(pos)))

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self._filename)
        text.addWidget(self._details)
        text.addWidget(self._progress)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 9, 6)
        row.setSpacing(10)
        row.addLayout(text, 1)
        row.addWidget(self._action, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh()

    def _activate(self):
        item = self.item
        if item.successful:
            item.open_file(open_dir=True)
        elif not item.done:
            item.cancel()
        elif item.error_msg:
            item.try_retry()
        else:
            item.remove()

    def refresh(self):
        item = self.item
        stats = item.stats
        state = (item.basename, item.done, item.successful, item.error_msg, stats.done, stats.total)
        if state == self._state:
            return
        previous = self._state
        self._state = state
        self._filename.set_filename(item.basename)
        if item.successful:
            if stats.total is not None:
                details = f'Complete  ·  {utils.format_size(stats.total, suffix="B")}'
            else:
                details = 'Complete'
            action, tooltip = 'Open folder', 'Open the containing folder'
        elif item.done:
            details = 'Failed' if item.error_msg else 'Canceled'
            action, tooltip = ('Retry', 'Retry download') if item.error_msg else ('Dismiss', 'Remove from list')
        else:
            if stats.done is None:
                details = 'Preparing…'
            elif stats.total is None:
                details = f'{utils.format_size(stats.done, suffix="B")} received'
            else:
                received = utils.format_size(stats.done, suffix='B')
                total = utils.format_size(stats.total, suffix='B')
                details = f'{received} / {total}  ·  {stats.done / stats.total:.0%}'
            action, tooltip = 'Cancel', 'Cancel download'
            self._progress.setValue(min(1000, round(1000 * (stats.done or 0) / stats.total)) if stats.total else 0)
        self._details.setText(details)
        if previous is None or state[1:4] != previous[1:4]:
            self._progress.setVisible(not item.done)
            self._action.setAccessibleName(action)
            self._action.setToolTip(tooltip)
            self._details.setToolTip(f'<qt>{escape(item.error_msg)}</qt>' if item.error_msg else '')
            self._fit_action()

    def _fit_action(self):
        title = self._action.accessibleName()
        self._action.setText('Folder' if title == 'Open folder' and self.width() < 238 else title)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_action()


class _DownloadDock(QFrame):
    _zen_download_dock = True

    def __init__(self, window):
        super().__init__(window)
        self.setObjectName('zen-download-dock')
        self.setAccessibleName('Download dock')
        self._window = window
        self._fullscreen = False
        self._dismissed = False
        self._show_empty = False
        self._rows = []
        self._menu = None
        self._page_area = window.tabbed_browser.widget.findChild(
            QStackedWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        self._page_area.installEventFilter(self)

        marker = QFrame(self)
        marker.setObjectName('zen-download-accent')
        marker.setFixedSize(2, 13)
        title = QLabel('Downloads', self)
        font = QFont(window.status.cmd.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        title.setFont(font)
        self._clear = _button('Clear finished', self)
        self._clear.setEnabled(False)
        self._clear.clicked.connect(self._model().download_clear)
        hide = _button('×', self)
        hide.setAccessibleName('Hide download dock')
        hide.setToolTip('Hide downloads (,d to show)')
        hide.clicked.connect(self.dismiss)
        header = QHBoxLayout()
        header.setSpacing(7)
        header.addWidget(marker, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(title, 1)
        header.addWidget(self._clear)
        header.addWidget(hide)
        bar = QWidget(self)
        bar.setFixedHeight(_HEADER_HEIGHT)
        bar.setLayout(header)
        header.setContentsMargins(1, 0, 0, 0)

        self._empty = QLabel('No downloads yet', self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setFixedHeight(38)
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName('zen-download-list')
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidgetResizable(True)
        self._content = QWidget(self._scroll)
        self._transfers = QVBoxLayout(self._content)
        self._transfers.setContentsMargins(0, 0, 0, 0)
        self._transfers.setSpacing(5)
        self._scroll.setWidget(self._content)
        self._scroll.viewport().setAutoFillBackground(False)
        self._content.setAutoFillBackground(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(7)
        layout.addWidget(bar)
        layout.addWidget(self._scroll)
        layout.addWidget(self._empty)
        model = self._model()
        for index, item in enumerate(model):
            self._insert(index, item)
        model.rowsInserted.connect(self._on_insert)
        model.rowsRemoved.connect(self._on_remove)
        model.dataChanged.connect(self._on_change)
        self.refresh_theme()
        self._update_actions()

    def _model(self):
        return self._window._download_model

    def refresh_theme(self):
        palette = MainWindow._zen_theme_palette
        fg, muted, accent = palette['foreground'], palette['muted'], palette['accent']
        base, selection = palette['background'], palette['selection']
        self._surface = QColor(palette['lighter_background'])
        self._stroke = QColor(accent)
        self._stroke.setAlphaF(.5)
        self.setStyleSheet(f'''
            QLabel {{ color: {fg}; background: transparent; }}
            QLabel#zen-transfer-filename {{ font-weight: 600; }}
            QLabel#zen-transfer-details {{ font-size: 11px; }}
            QFrame#zen-download-accent {{ background: {accent}; border-radius: 1px; }}
            QFrame#zen-transfer-row {{ background: {base}; border-radius: 6px; }}
            QScrollArea#zen-download-list {{ background: transparent; border: 0; }}
            QProgressBar {{ background: {selection}; border: 0; border-radius: 1px; }}
            QProgressBar::chunk {{ background: {accent}; border-radius: 1px; }}
            QPushButton {{ color: {fg}; background: {selection}; border: 1px solid {muted};
                          border-radius: 5px; padding: 3px 7px; font-size: 11px; }}
            QPushButton:hover {{ border-color: {accent}; }}
            QPushButton:disabled {{ color: {muted}; }}
            QScrollBar:vertical {{ width: 6px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {muted}; min-height: 20px; border-radius: 2px; }}
            QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {{ height: 0; }}
            QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical {{ background: transparent; }}
        ''')
        self.update()

    def paintEvent(self, _event):
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
        face = QPainterPath(QPointF(left + 13, top))
        face.lineTo(right - 8, top)
        face.quadTo(right, top, right, top + 8)
        face.lineTo(right, bottom - 8)
        face.quadTo(right, bottom, right - 8, bottom)
        face.lineTo(left + 8, bottom)
        face.quadTo(left, bottom, left, bottom - 8)
        face.lineTo(left, top + 13)
        face.closeSubpath()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self._stroke))
        painter.setBrush(self._surface)
        painter.drawPath(face)
        painter.end()

    def _insert(self, index, item):
        row = _TransferRow(self, item)
        self._rows.insert(index, row)
        self._transfers.insertWidget(0, row)

    def _on_insert(self, _parent, first, last):
        for index in range(first, last + 1):
            self._insert(index, self._model()[index])
        self._dismissed = False
        self._show_empty = False
        self.reposition()
        self._scroll.verticalScrollBar().setValue(0)

    def _on_remove(self, _parent, first, last):
        if self._menu is not None:
            self._menu.close()
        for row in self._rows[first:last + 1]:
            self._transfers.removeWidget(row)
            row.hide()
            row.deleteLater()
        del self._rows[first:last + 1]
        self._update_actions()
        self.reposition()

    def _on_change(self, first, last, _roles):
        if first.isValid() and last.isValid():
            for index in range(first.row(), last.row() + 1):
                self._rows[index].refresh()
        self._update_actions()

    def _update_actions(self):
        self._clear.setEnabled(any(row.item.done for row in self._rows))

    def open_menu(self, item, position):
        if self._menu is not None:
            self._menu.close()
        menu = QMenu(self)
        self._menu = menu
        for label, handler in DownloadView._get_menu_actions(self, item):
            if label is None:
                menu.addSeparator()
            else:
                menu.addAction(label).triggered.connect(lambda _checked, call=handler: call())
        menu.aboutToHide.connect(self._close_menu)
        menu.popup(position)

    def _close_menu(self):
        self._menu.deleteLater()
        self._menu = None

    def dismiss(self):
        self._dismissed = True
        self._show_empty = False
        self.hide()

    def toggle(self):
        if self.isHidden():
            self._dismissed = False
            self._show_empty = not self._rows
            self.reposition()
        else:
            self.dismiss()

    @pyqtSlot(bool)
    def on_fullscreen_requested(self, fullscreen):
        self._fullscreen = fullscreen
        self.reposition()

    def eventFilter(self, watched, event):
        if (watched is getattr(self, '_page_area', None) and event.type() in
                (QEvent.Type.Resize, QEvent.Type.Move)):
            self.reposition()
        return super().eventFilter(watched, event)

    def reposition(self):
        if self._fullscreen or self._dismissed or not (self._rows or self._show_empty):
            self.hide()
            return
        area = QRect(self._page_area.mapTo(self._window, QPoint()), self._page_area.size())
        if area.isEmpty():
            area = self._window.rect()
        width = min(_WIDTH, area.width() - 2 * _GAP)
        limit = min(area.height() - 2 * _GAP, max(_VERTICAL_CHROME + _ROW_HEIGHT, area.height() * 2 // 5))
        if width < 128 or limit < _VERTICAL_CHROME + 30:
            self.hide()
            return
        self._clear.setVisible(width >= 242)
        self._empty.setVisible(not self._rows)
        self._scroll.setVisible(bool(self._rows))
        visible = min(3, len(self._rows))
        if visible:
            content = min(visible * _ROW_HEIGHT + (visible - 1) * 5, limit - _VERTICAL_CHROME)
            self._scroll.setFixedHeight(content)
        else:
            content = self._empty.height()
        height = _VERTICAL_CHROME + content
        self.setGeometry(area.right() - width - _GAP + 1, area.bottom() - height - _GAP + 1,
                         width, height)
        if self.isHidden():
            self.show()
            self.stackUnder(self._window._prompt_container)


_native_add_widgets = getattr(MainWindow._add_widgets, '_zen_dock_original', MainWindow._add_widgets)


def _add_widgets(window):
    _native_add_widgets(window)
    if getattr(window._downloadview, '_zen_download_dock', False):
        # Status-bar settings can re-run the native layout builder.
        window._vbox.removeWidget(window._downloadview)
        window._downloadview.reposition()


def _install(window):
    old = window._downloadview
    if getattr(old, '_zen_download_dock', False):
        old.refresh_theme()
        return
    if not hasattr(window, '_prompt_container'):
        # The deck initializes before MainWindow connects fullscreen signals.
        QTimer.singleShot(0, lambda: _install(window))
        return
    fullscreen = window.tabbed_browser.cur_fullscreen_requested
    fullscreen.disconnect(old.on_fullscreen_requested)
    window._vbox.removeWidget(old)
    window._downloadview = dock = _DownloadDock(window)
    fullscreen.connect(dock.on_fullscreen_requested)
    dock.on_fullscreen_requested(old.isHidden())
    old.hide()
    old.deleteLater()


def _retheme(window):
    if getattr(window._downloadview, '_zen_download_dock', False):
        window._downloadview.refresh_theme()


objects.commands.pop('zen-toggle-downloads', None)


@cmdutils.register(name='zen-toggle-downloads')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def toggle_download_dock(win_id):
    """Show or hide the download dock without interrupting transfers."""
    window = objreg.window_registry[win_id]
    if not getattr(window._downloadview, '_zen_download_dock', False):
        _install(window)
    window._downloadview.toggle()


_add_widgets._zen_dock_original = _native_add_widgets
MainWindow._add_widgets = _add_widgets
MainWindow._zen_download_install = staticmethod(_install)
MainWindow._zen_download_retheme = staticmethod(_retheme)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
