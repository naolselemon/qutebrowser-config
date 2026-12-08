"""Page-anchored chrome for a live Link Glance. Never resize the source tab."""

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QEvent, Qt, QUrl
from qutebrowser.qt.gui import QColor, QFont
from qutebrowser.qt.widgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout,
)


_DEFAULT_PORTS = {'http': 80, 'https': 443, 'ws': 80, 'wss': 443, 'ftp': 21}


def _luminance(color):
    channels = QColor(color).getRgbF()[:3]
    return sum(weight * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
               for weight, v in zip((.2126, .7152, .0722), channels))


def _destination(url):
    # Use the parsed, ASCII-rendered host, never page text or a URL substring.
    # In particular, userinfo, URL paths and bidi/IDN lookalikes aren't labels.
    scheme = url.scheme()
    host = url.host(QUrl.ComponentFormattingOption.FullyEncoded)
    if ':' in host:
        host = f'[{host}]'
    if scheme == 'file' and host in ('', 'localhost'):
        return 'Local file'
    if not host:
        return f'{scheme}:' if scheme else 'No destination'
    port = url.port()
    if port != -1 and port != _DEFAULT_PORTS.get(scheme):
        host = f'{host}:{port}'
    return host if scheme in ('http', 'https') else f'{scheme}://{host}'


class _Origin(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self._full = ''
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_origin(self, text):
        if self._full != text:
            self._full = text
            self.setToolTip(text)
            self.setAccessibleName(f'Destination: {text}')
            self._fit_text()

    def _fit_text(self):
        # Keep the domain suffix (and port), not a convincing subdomain prefix.
        self.setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideLeft, self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_text()


class _Action(QPushButton):
    """One native button/hit target for both the keycap and its caption."""

    def __init__(self, parent, key, caption, key_font, callback):
        super().__init__(parent)
        self.setObjectName('zen-glance-action')
        self.setAccessibleName(f'{key} {caption}')
        self.setToolTip(f'{caption} ({key})')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        keycap = QLabel(key, self)
        keycap.setFont(key_font)
        keycap.setObjectName('zen-glance-keycap')
        label = QLabel(caption, self)
        label.setObjectName('zen-glance-caption')
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 3, 4, 3)
        row.setSpacing(6)
        for part in (keycap, label):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(part)
        self.clicked.connect(callback)

    def sizeHint(self):
        return self.layout().sizeHint()


class _GlancePanel(QFrame):
    def __init__(self, window, dismiss_callback, keep_callback, split_callback):
        # This is a floating child of the page stack, NOT one of its pages.
        # Its coordinates follow rail/statusbar moves without a window filter.
        area = window.tabbed_browser.widget.findChild(
            QStackedWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        super().__init__(area)
        self.setObjectName('zen-glance-panel')
        self.setAccessibleName('Link Glance')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)

        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        header = QFrame(self)
        header.setObjectName('zen-glance-header')
        header.setAccessibleName('Link Glance destination')
        title_row = QHBoxLayout(header)
        title_row.setContentsMargins(16, 10, 14, 10)
        title_row.setSpacing(12)
        key_font = QFont(window.status.cmd.font())
        key_font.setPixelSize(11)
        tag_font = QFont(key_font)
        tag_font.setWeight(QFont.Weight.DemiBold)
        tag_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        tag = QLabel('GLANCE', header)
        tag.setObjectName('zen-glance-tag')
        tag.setFont(tag_font)
        divider = QFrame(header)
        divider.setObjectName('zen-glance-divider')
        divider.setFixedSize(1, 16)
        self._origin = _Origin(header)
        self._origin.setObjectName('zen-glance-origin')
        title_row.addWidget(tag)
        title_row.addWidget(divider)
        title_row.addWidget(self._origin, 1)
        layout.addWidget(header)

        self._body = QVBoxLayout()
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(0)
        layout.addLayout(self._body, 1)

        footer = QFrame(self)
        footer.setObjectName('zen-glance-footer')
        footer.setAccessibleName('Link Glance actions')
        self._actions = QHBoxLayout(footer)
        self._actions.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._actions.setContentsMargins(8, 4, 8, 4)
        self._actions.setSpacing(6)
        self._dismiss = _Action(footer, 'Esc', 'Dismiss', key_font, dismiss_callback)
        self._keep = _Action(footer, 'Ctrl+Enter', 'Keep as tab', key_font, keep_callback)
        self._split = _Action(footer, 'Alt+Enter', 'Split right', key_font, split_callback)
        self._actions.addWidget(self._dismiss)
        self._actions.addWidget(self._keep)
        self._actions.addWidget(self._split)
        layout.addWidget(footer)
        self.refresh_theme()
        self.set_location(QUrl())
        area.installEventFilter(self)
        self._place()

    def mount(self, native_tab_widget):
        self._body.addWidget(native_tab_widget)
        native_tab_widget.show()

    def unmount(self):
        """Return the hidden tab to the window's ownership, outside the panel.

        It isn't inserted into the tab stack. The native owner can now promote
        or discard it, even if this panel is immediately deleted.
        """
        item = self._body.takeAt(0)
        if item is not None:
            tab = item.widget()
            tab.hide()
            tab.setParent(self.parentWidget())

    def set_location(self, url):
        self._origin.set_origin(_destination(url))

    def refresh_theme(self):
        palette = MainWindow._zen_theme_palette
        surface, base = palette['lighter_background'], palette['background']
        fg, accent, muted = palette['foreground'], palette['accent'], palette['muted']
        selection = palette['selection']
        dark, light = sorted((_luminance(surface), _luminance(accent)))
        tag = accent if (light + .05) / (dark + .05) >= 4.5 else fg
        # Restrict every selector to OUR chrome: none style the mounted tab.
        self.setStyleSheet(f'''
            QFrame#zen-glance-panel {{ background: {surface}; border: 1px solid {muted};
                                      border-radius: 8px; }}
            QFrame#zen-glance-header {{ border: 0; border-bottom: 1px solid {muted}; }}
            QFrame#zen-glance-footer {{ border: 0; border-top: 1px solid {muted}; }}
            QFrame#zen-glance-divider {{ background: {muted}; border: 0; }}
            QLabel#zen-glance-tag {{ color: {tag}; background: transparent; }}
            QLabel#zen-glance-origin {{ color: {fg}; background: transparent; font-weight: 600; }}
            QPushButton#zen-glance-action {{ background: transparent; border: 0; border-radius: 4px; }}
            QPushButton#zen-glance-action:hover {{ background: {selection}; }}
            QPushButton#zen-glance-action:pressed {{ background: {muted}; }}
            QLabel#zen-glance-keycap {{ color: {fg}; background: {base}; border: 1px solid {muted};
                                       border-radius: 4px; padding: 1px 5px; }}
            QLabel#zen-glance-caption {{ color: {fg}; background: transparent; border: 0; }}
        ''')

    def _place(self):
        area = self.parentWidget().contentsRect()
        w, h = area.width(), area.height()
        gap = min(16, w // 36, h // 28)
        # Leave a sliver of source in narrow windows; cap the reading surface on
        # ultrawides. At ordinary sizes these are the demo's 68% proportions.
        width = min(1040, w - max(2 * gap, w // 12), max(420, round(w * .68)))
        height = min(960, h - 2 * gap)
        inline = sum(button.sizeHint().width() for button in (self._dismiss, self._keep, self._split)) + 28
        self._actions.setDirection(QBoxLayout.Direction.LeftToRight if width >= inline
                                   else QBoxLayout.Direction.TopToBottom)
        self.setGeometry(area.right() + 1 - gap - width, area.y() + (h - height) // 2,
                         width, height)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.parentWidget():
            self._place()
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        self._place()
        super().showEvent(event)
        self.raise_()


MainWindow._zen_glance_panel = staticmethod(_GlancePanel)
