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
_MARGIN = 14
_GAP = 7
_WIDTH = 348


class _ToastCard(QWidget):
    dismissed = pyqtSignal(object)

    def __init__(self, info, font, parent):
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
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.kicker, 1)
        header.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(27, 9, 13, 12)
        layout.setSpacing(3)
        layout.addLayout(header)
        layout.addWidget(self.body)
        self.set_info(info)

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
        self._font = parent.status.cmd.font()
        self._content = QWidget()
        self._layout = QVBoxLayout(self._content)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(_GAP)
        self.setWidget(self._content)
        self._content.setAutoFillBackground(False)
        self._cards = []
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
        for card in self._cards:
            card.refresh_theme()

    def _reset_timer(self):
        timeout = runtime_config.val.messages.timeout
        if timeout and self._cards:
            self._timer.start(timeout * min(5, len(self._cards)))
        else:
            self._timer.stop()

    def _config_changed(self, setting):
        if setting == 'messages.timeout':
            self._reset_timer()

    @pyqtSlot(message.MessageInfo)
    def show_message(self, info):
        for index, card in enumerate(self._cards):
            if card.info == info or (info.replace is not None and card.info.replace == info.replace):
                if card.info != info:
                    card.set_info(info)
                if index:
                    self._cards.pop(index)
                    self._cards.insert(0, card)
                    self._layout.removeWidget(card)
                    self._layout.insertWidget(0, card)
                break
        else:
            card = _ToastCard(info, self._font, self._content)
            card.dismissed.connect(self._dismiss)
            self._cards.insert(0, card)
            self._layout.insertWidget(0, card)
        self.show()
        # The centered command raises itself; the native prompt does not.
        self.stackUnder(self._window._prompt_container)
        self.update_geometry.emit()
        self.verticalScrollBar().setValue(0)
        self._reset_timer()

    def _remove(self, card):
        self._layout.removeWidget(card)
        card.hide()
        card.deleteLater()

    def _dismiss(self, card):
        self._cards.remove(card)
        self._remove(card)
        if self._cards:
            self.update_geometry.emit()
        else:
            self.hide()
            self._timer.stop()

    @pyqtSlot()
    def clear_messages(self):
        for card in self._cards:
            self._remove(card)
        self._cards.clear()
        self.hide()
        self._timer.stop()

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.Resize, QEvent.Type.Move)
                and watched is getattr(self, '_page_area', None)):
            self.reposition()
        return super().eventFilter(watched, event)

    def reposition(self):
        if not self._cards:
            return
        area = QRect(self._page_area.mapTo(self._window, QPoint()), self._page_area.size())
        if area.isEmpty():
            area = self._window.rect()
        width = max(1, min(_WIDTH, area.width() - 2 * _MARGIN))
        limit = max(1, min(area.height() - 2 * _MARGIN, max(85, area.height() // 2)))
        count = len(self._cards)
        visible = min(count, 3)
        card_width = width
        if visible < count:
            card_width -= self.verticalScrollBar().sizeHint().width()
        heights = [card.heightForWidth(max(1, card_width)) for card in self._cards]
        height = sum(heights[:visible]) + _GAP * (visible - 1)
        if visible == count and height > limit:
            card_width -= self.verticalScrollBar().sizeHint().width()
            heights = [card.heightForWidth(max(1, card_width)) for card in self._cards]
            height = sum(heights) + _GAP * (count - 1)
        # Use the same wrapped heights for Qt's layout and for the scroll range.
        for card, card_height in zip(self._cards, heights):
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
        old.refresh_theme()
        return
    pending = [message.MessageInfo(card.level, card.text(), card.replace,
                                   card.textFormat() == Qt.TextFormat.RichText)
               for card in old._messages]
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
