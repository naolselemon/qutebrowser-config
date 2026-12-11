"""Top-right cards for native qutebrowser messages, not prompts."""

from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow import messageview
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QEvent, QPoint, QPointF, QRect, QRectF, QTimer, Qt, pyqtSignal, pyqtSlot
from qutebrowser.qt.gui import QColor, QFont, QPainter, QPainterPath, QPen
from qutebrowser.qt.widgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)
from qutebrowser.utils import message, objreg, usertypes


_Level = usertypes.MessageLevel
_HISTORY = {
    'At beginning of history.': 'No earlier page',
    'At end of history.': 'No later page',
}
_TONES = {
    _Level.info: ('NOTICE', 'accent'),
    _Level.warning: ('WARNING', 'yellow'),
    _Level.error: ('ERROR', 'red'),
}
_VETO_KEYS = frozenset(('veto-command', 'veto-operation', 'veto-navigation'))
_MARGIN = 14
_GAP = 7
_WIDTH = 348
_FILING_TIMEOUT = 8000


class _ToastCard(QWidget):
    dismissed = pyqtSignal(object)

    def __init__(self, font, parent):
        super().__init__(parent)
        self.setObjectName('zen-toast-card')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.kicker = QLabel(self)
        kicker_font = QFont(font)
        kicker_font.setPixelSize(10)
        kicker_font.setWeight(QFont.Weight.Bold)
        kicker_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.1)
        self.kicker.setFont(kicker_font)

        self.close_button = QToolButton(self)
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.setFixedSize(20, 18)
        self.close_button.setText('×')
        self.close_button.setAccessibleName('Dismiss notification')
        self.close_button.clicked.connect(self._dismiss)

        self.body = QLabel(self)
        self.body.setFont(font)
        self.body.setWordWrap(True)
        self.header = QHBoxLayout()
        self.header.setContentsMargins(0, 0, 0, 0)
        self.header.addWidget(self.kicker, 1)
        self.header.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(27, 9, 13, 12)
        layout.setSpacing(3)
        layout.addLayout(self.header)
        layout.addWidget(self.body)

    def _dismiss(self):
        self.dismissed.emit(self)

    def set_info(self, info):
        self.info = info
        # Only the presentation changes; native logging, --quiet and
        # command chaining keep their usual behavior.
        history = None
        if info.level is _Level.error and not info.rich:
            history = _HISTORY.get(info.text)
        label, self._tone = ('HISTORY', 'foreground') if history else _TONES[info.level]
        self.kicker.setText(label)
        self.body.setTextFormat(Qt.TextFormat.RichText if info.rich else Qt.TextFormat.PlainText)
        self.body.setText(history or info.text)
        self.refresh_theme()

    def refresh_theme(self):
        palette = MainWindow._zen_theme_palette
        fg = palette['foreground']
        self.kicker.setStyleSheet(f'color: {palette[self._tone]}; background: transparent;')
        self.body.setStyleSheet(f'color: {fg}; background: transparent;')
        self.close_button.setStyleSheet(f'''
            QToolButton {{ color: {fg}; background: transparent; border: 0; font-size: 15px; }}
            QToolButton:hover {{ background: {palette['selection']}; border-radius: 4px; }}
        ''')
        self.update()

    def heightForWidth(self, width):
        return self.layout().totalHeightForWidth(width)

    def paintEvent(self, _event):
        palette = MainWindow._zen_theme_palette
        tone = QColor(palette[self._tone])
        outline = QColor(tone)
        outline.setAlphaF(0.40 if self._tone == 'foreground' else 0.55)
        left, top, right, bottom = 0.5, 0.5, self.width() - 0.5, self.height() - 0.5
        corner, cut = 9, 13
        face = QPainterPath(QPointF(left + corner, top))
        face.lineTo(right - cut, top)
        face.lineTo(right, top + cut)
        face.lineTo(right, bottom - corner)
        face.quadTo(right, bottom, right - corner, bottom)
        face.lineTo(left + corner, bottom)
        face.quadTo(left, bottom, left, bottom - corner)
        face.lineTo(left, top + corner)
        face.quadTo(left, top, left + corner, top)
        face.closeSubpath()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(outline))
        painter.setBrush(QColor(palette['lighter_background']))
        painter.drawPath(face)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tone)
        painter.drawRoundedRect(QRectF(12, 13, 2, 17), 1, 1)
        painter.end()


class _VetoCard(_ToastCard):
    resized = pyqtSignal()

    def __init__(self, font, parent):
        super().__init__(font, parent)
        self.kicker.setText('VETO')
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.details_button = None

    def _add_disclosure(self):
        self.details_button = QToolButton(self)
        self.details_button.setFont(self.body.font())
        self.details_button.setAccessibleName('Veto details')
        self.details_button.setCheckable(True)
        self.details_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.details_button.clicked.connect(self._toggle_details)
        self.header.insertWidget(1, self.details_button)
        self.detail = QLabel(self)
        self.detail.setFont(self.body.font())
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.layout().addWidget(self.detail)

    def set_info(self, info):
        self.info = info
        self._tone = _TONES[info.level][1]
        summary, _, detail = info.text.partition('\n')
        self.body.setText(summary)
        has_detail = bool(detail and not detail.isspace())
        if has_detail and self.details_button is None:
            self._add_disclosure()
        if self.details_button is not None:
            self.detail.hide()
            self.detail.setText(detail if has_detail else '')
            self.details_button.setChecked(False)
            self.details_button.setText('Details')
            self.details_button.setVisible(has_detail)
        self.refresh_theme()

    def _toggle_details(self, expanded):
        self.detail.setVisible(expanded)
        self.details_button.setText('Hide details' if expanded else 'Details')
        self.resized.emit()

    def refresh_theme(self):
        super().refresh_theme()
        if self.details_button is not None:
            palette = MainWindow._zen_theme_palette
            self.detail.setStyleSheet(self.body.styleSheet())
            self.details_button.setStyleSheet(f'''
                QToolButton {{ color: {palette['foreground']}; background: transparent;
                               border: 1px solid {palette['muted']}; border-radius: 4px;
                               padding: 1px 5px; }}
                QToolButton:focus {{ border-color: {palette['accent']}; }}
                QToolButton:hover {{ background: {palette['selection']}; }}
            ''')


class _FilingCard(_ToastCard):
    def __init__(self, text, callback, font, parent):
        super().__init__(font, parent)
        self._callback = callback
        self._tone = 'accent'
        self.kicker.setText('FILING')
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setText(text)
        self.undo_button = QToolButton(self)
        self.undo_button.setText('Undo')
        self.undo_button.setAccessibleName('Undo filing')
        self.undo_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_button.setFont(font)
        self.undo_button.clicked.connect(self._undo)
        self.header.insertWidget(1, self.undo_button)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)
        self.reset_timer()
        self.refresh_theme()

    def refresh_theme(self):
        super().refresh_theme()
        palette = MainWindow._zen_theme_palette
        self.undo_button.setStyleSheet(f'''
            QToolButton {{ color: {palette['accent']}; background: transparent;
                          border: 1px solid {palette['accent']}; border-radius: 4px;
                          padding: 1px 7px; }}
            QToolButton:hover, QToolButton:pressed {{ background: {palette['selection']}; }}
        ''')

    def reset_timer(self):
        timeout = runtime_config.val.messages.timeout
        if timeout:
            self._timer.start(max(_FILING_TIMEOUT, timeout))
        else:
            self._timer.stop()

    def disarm(self):
        self._callback = None
        self._timer.stop()

    def _undo(self):
        callback = self._callback
        if callback is not None:
            self._dismiss()  # Synchronously disarms this card before calling out.
            callback()


class _ToastStack(QScrollArea):
    """A bounded viewport, so older messages and long details stay scrollable."""

    update_geometry = pyqtSignal()
    _zen_toasts = True

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('zen-toast-stack')
        self.setAccessibleName('Browser notifications')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.viewport().setAutoFillBackground(False)
        self._window = parent
        self._content = QWidget()
        self._layout = QVBoxLayout(self._content)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(_GAP)
        self.setWidget(self._content)
        self._content.setAutoFillBackground(False)
        self._cards = []
        self._filing = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.clear_messages)
        tabs = parent.tabbed_browser.widget
        self._page_area = tabs.findChild(QStackedWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        self._page_area.installEventFilter(self)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh_theme()
        self.hide()

    def refresh_theme(self):
        muted = MainWindow._zen_theme_palette['muted']
        self.setStyleSheet(f'''
            QScrollArea#zen-toast-stack {{ background: transparent; border: 0; }}
            QScrollBar:vertical {{ width: 6px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {muted}; min-height: 20px; border-radius: 2px; }}
            QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {{ height: 0; }}
            QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical {{ background: transparent; }}
        ''')
        for card in self._ordered_cards():
            card.refresh_theme()

    def _ordered_cards(self):
        if self._filing is not None:
            yield self._filing
        yield from self._cards

    def _reset_timer(self):
        timeout = runtime_config.val.messages.timeout
        if timeout and self._cards:
            self._timer.start(timeout * min(5, len(self._cards)))
        else:
            self._timer.stop()

    def _config_changed(self, setting):
        if setting == 'messages.timeout':
            self._reset_timer()
            if self._filing is not None:
                self._filing.reset_timer()

    @pyqtSlot(message.MessageInfo)
    def show_message(self, info):
        first_message = int(self._filing is not None)
        for index, card in enumerate(self._cards):
            if card.info == info or (info.replace is not None and card.info.replace == info.replace):
                if card.info != info or isinstance(card, _VetoCard):
                    card.set_info(info)
                if index:
                    self._cards.pop(index)
                    self._cards.insert(0, card)
                    self._layout.removeWidget(card)
                    self._layout.insertWidget(first_message, card)
                break
        else:
            font = self._window.status.cmd.font()
            if info.replace in _VETO_KEYS:
                card = _VetoCard(font, self._content)
                card.resized.connect(self.update_geometry)
            else:
                card = _ToastCard(font, self._content)
            card.set_info(info)
            card.dismissed.connect(self._dismiss)
            self._cards.insert(0, card)
            self._layout.insertWidget(first_message, card)
            card.show()
        self._show_stack()
        self._reset_timer()

    def show_filing(self, text, callback):
        """Replace only this window's action, outside the global message bridge."""
        self.clear_filing()
        card = _FilingCard(text, callback, self._window.status.cmd.font(), self._content)
        self._filing = card
        card.dismissed.connect(self._dismiss)
        self._layout.insertWidget(0, card)
        card.show()
        self._show_stack()

    def clear_filing(self):
        if self._filing is not None:
            self._filing.disarm()
            self._remove(self._filing)
            self._filing = None
            self._after_removal()

    def _show_stack(self):
        self.show()
        # The centered command raises itself; the native prompt does not.
        self.stackUnder(self._window._prompt_container)
        self.update_geometry.emit()
        self.verticalScrollBar().setValue(0)

    def _remove(self, card):
        card.dismissed.disconnect(self._dismiss)
        self._layout.removeWidget(card)
        card.hide()
        card.deleteLater()

    def _dismiss(self, card):
        if card is self._filing:
            self.clear_filing()
            return
        self._cards.remove(card)
        self._remove(card)
        if not self._cards:
            self._timer.stop()
        self._after_removal()

    def _after_removal(self):
        if self._layout.count():
            self.update_geometry.emit()
        else:
            self.hide()

    @pyqtSlot()
    def clear_messages(self):
        for card in self._cards:
            self._remove(card)
        self._cards.clear()
        self._timer.stop()
        self._after_removal()

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.Resize, QEvent.Type.Move)
                and watched is getattr(self, '_page_area', None)):
            self.reposition()
        return super().eventFilter(watched, event)

    def reposition(self):
        count = self._layout.count()
        if not count:
            return
        area = QRect(self._page_area.mapTo(self._window, QPoint()), self._page_area.size())
        if area.isEmpty():
            area = self._window.rect()
        width = max(1, min(_WIDTH, area.width() - 2 * _MARGIN))
        limit = max(1, min(area.height() - 2 * _MARGIN, max(85, area.height() // 2)))
        visible = min(count, 3)
        card_width = width
        if visible < count:
            card_width -= self.verticalScrollBar().sizeHint().width()
        heights = [card.heightForWidth(max(1, card_width)) for card in self._ordered_cards()]
        height = sum(heights[:visible]) + _GAP * (visible - 1)
        if visible == count and height > limit:
            card_width -= self.verticalScrollBar().sizeHint().width()
            heights = [card.heightForWidth(max(1, card_width)) for card in self._ordered_cards()]
            height = sum(heights) + _GAP * (count - 1)
        # Use the same wrapped heights for Qt's layout and for the scroll range.
        for card, card_height in zip(self._ordered_cards(), heights):
            card.setFixedHeight(card_height)
        self._content.setMinimumHeight(sum(heights) + _GAP * (count - 1))
        self.setGeometry(area.right() - width - _MARGIN + 1, area.top() + _MARGIN,
                         width, min(height, limit))


_original_geometry = getattr(MainWindow._update_overlay_geometry, '_zen_toast_original',
                             MainWindow._update_overlay_geometry)


def _update_overlay_geometry(window, widget, centered, padding):
    if getattr(widget, '_zen_toasts', False):
        widget.reposition()
    else:
        _original_geometry(window, widget, centered, padding)


def _install_existing(window):
    old = window._messageview
    if getattr(old, '_zen_toasts', False):
        if hasattr(old, 'clear_filing'):
            old.clear_filing()  # A callback from the previous config must not survive.
        # Toasts are newest first; show_message will prepend them again.
        pending = [card.info for card in reversed(old._cards)]
        remaining = old._timer.remainingTime()
        old._page_area.removeEventFilter(old)
        runtime_config.instance.changed.disconnect(old._config_changed)
    else:
        pending = [message.MessageInfo(card.level, card.text(), card.replace,
                                       card.textFormat() == Qt.TextFormat.RichText)
                   for card in old._messages]
        remaining = old._clear_timer.remainingTime()
    bridge = message.global_bridge
    bridge.show_message.disconnect(old.show_message)
    bridge.clear_messages.disconnect(old.clear_messages)
    window._overlays[:] = [entry for entry in window._overlays if entry[0] is not old]
    old.clear_messages()
    old.deleteLater()

    view = _ToastStack(window)
    window._messageview = view
    window._add_overlay(view, view.update_geometry)
    view.update_geometry.connect(view.reposition)
    bridge.show_message.connect(view.show_message)
    bridge.clear_messages.connect(view.clear_messages)
    for info in pending:
        view.show_message(info)
    if pending and remaining >= 0 and runtime_config.val.messages.timeout:
        view._timer.start(remaining)


def _retheme(window):
    view = window._messageview
    if getattr(view, '_zen_toasts', False):
        view.refresh_theme()


_update_overlay_geometry._zen_toast_original = _original_geometry
MainWindow._update_overlay_geometry = _update_overlay_geometry
MainWindow._zen_toast_retheme = staticmethod(_retheme)
messageview.MessageView = _ToastStack
for _window in tuple(objreg.window_registry.values()):
    _install_existing(_window)
