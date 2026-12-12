"""Aurora's path bar, inside qute's per-window native download prompt."""
import os
import re

from qutebrowser.browser import downloads
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow import prompt
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import (
    QEvent, QObject, QRect, QRectF, QRegularExpression, QSize, QSortFilterProxyModel,
    QStringListModel, Qt, QThreadPool, pyqtSignal, pyqtSlot,
)
from qutebrowser.qt.gui import QColor, QFont, QPainter, QPainterPath
from qutebrowser.qt.widgets import (
    QGraphicsDropShadowEffect, QListView, QStyle, QStyledItemDelegate, QToolButton, QWidget,
)
from qutebrowser.utils import utils


_native_question = getattr(downloads.get_filename_question, '_zen_native', downloads.get_filename_question)
_SHADOW = 22
_NativePrompt = getattr(prompt.DownloadFilenamePrompt, '_zen_native', prompt.DownloadFilenamePrompt)
_ALIGN = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_UNSAFE = re.compile(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]')


def _question(*, suggested_filename, url, parent=None):
    # With suggestion=path, the native question retains only the directory.
    question = _native_question(suggested_filename=suggested_filename, url=url, parent=parent)
    question._zen_filename = utils.sanitize_filename(suggested_filename)
    question._zen_host = url.host()
    return question


def _length(text):
    # QLineEdit indexes UTF-16 code units, including in selection ranges.
    return len(text.encode('utf-16-le', 'surrogatepass')) // 2


def _font(size):
    font = QFont('Adwaita Sans')
    font.setPixelSize(size)
    return font


def _icon(p, name, color, x, y, size):
    MainWindow._zen_space_icon(name, QColor(color)).paint(p, QRect(x, y, size, size))


class _Folders(QObject):
    """One scan per directory, never per keystroke. No prompt references on the worker."""
    ready = pyqtSignal(str, object)

    def __init__(self, path, receive):
        super().__init__()
        self.path = path
        self.ready.connect(receive)

    def scan(self):
        names = []
        try:
            with os.scandir(self.path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir() and not _UNSAFE.search(entry.name):
                            names.append(entry.name)
                    except OSError:
                        continue  # Unreadable symlink or a disappearing entry.
        except OSError:
            pass  # Missing parents can still be created by qute after Enter.
        names.sort(key=str.casefold)
        self.ready.emit(self.path, names)


class _Name(prompt.LineEdit):
    def paintEvent(self, event):
        if self.hasFocus():
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.setPen(QColor(self.parentWidget().ink.text))
        p.drawText(self.rect(), _ALIGN, self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideMiddle, self.width()))
        p.end()


class _Path(prompt.LineEdit):
    ghost = ''

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.ghost or not self.hasFocus() or self.hasSelectedText() or self.cursorPosition() != _length(self.text()):
            return
        p = QPainter(self)
        p.setPen(QColor(self.parentWidget().ink.quiet))
        room = self.rect().adjusted(self.cursorRect().center().x() + 2, 0, -2, 0)
        if room.width() > 0:
            p.drawText(room, _ALIGN, self.fontMetrics().elidedText(self.ghost, Qt.TextElideMode.ElideRight, room.width()))
        p.end()


class _FolderRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(1, 37)

    def paint(self, p, option, index):
        ink = self.parent().parentWidget().ink
        rect = option.rect.adjusted(1, 1, -1, -1)
        selected = option.state & QStyle.StateFlag.State_Selected
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or option.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(QColor(ink.edge) if selected else Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.selected if selected else ink.hover))
            p.drawRoundedRect(rect, 7, 7)
        y = rect.center().y()
        _icon(p, 'folder', ink.accent if selected else ink.quiet, 15, y - 9, 19)
        if selected:
            _icon(p, 'arrow-up-left', ink.accent, rect.right() - 30, y - 8, 16)
        p.setFont(_font(15))
        p.setPen(QColor(ink.text))
        text = rect.adjusted(46, 0, -36, 0)
        p.drawText(text, _ALIGN, p.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideMiddle, text.width()))
        p.restore()


class _Save(_NativePrompt):
    _zen_native = _NativePrompt

    def __init__(self, question, parent=None):
        # Keep DownloadFilenamePrompt's command/target protocol and FilenamePrompt
        # identity (external picker), without constructing its second file browser.
        prompt._BasePrompt.__init__(self, question, parent)
        self._vbox.setContentsMargins(0, 0, 0, 0)
        self.setAccessibleName('Save download')
        # Own the effect on this prompt, not the shared container: Qt iterates
        # the container's child list while dismissing and swapping questions.
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setColor(QColor(2, 7, 16, 135))
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        self.setGraphicsEffect(shadow)
        self._host = getattr(question, '_zen_host', '')
        self.setAccessibleDescription(self._host)
        self._base = os.path.dirname(question.default or '') or downloads.download_dir()
        self._browser = runtime_config.val.prompt.filebrowser
        self._directory = None
        self._filling = self._cycling = self._loading = False
        self._error = ''

        self.filename = _Name(self)
        self.filename.setObjectName('save-name')
        self.filename.setAccessibleName('Filename')
        self.filename.setText(getattr(question, '_zen_filename', os.path.basename(question.default or '')))
        self.filename.textChanged.connect(self._name_changed)
        self.rename = QToolButton(self)
        self.rename.setAccessibleName('Rename file')
        self.rename.setToolTip('Rename file (F2)')
        self.rename.setIconSize(QSize(16, 16))
        self.rename.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rename.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rename.clicked.connect(self._rename)

        self._lineedit = _Path(self)
        self._lineedit.setAccessibleName('Destination folder')
        self._lineedit.setAccessibleDescription('Tab to complete, F2 to rename, Enter to save, Escape to cancel')
        self.setFocusProxy(self._lineedit)
        for edit in (self.filename, self._lineedit):
            edit.setStyleSheet('')
            edit.installEventFilter(self)

        self._folders = QStringListModel(self)
        self._matches = QSortFilterProxyModel(self)
        self._matches.setSourceModel(self._folders)
        self.suggestions = QListView(self)
        self.suggestions.setAccessibleName('Matching folders')
        self.suggestions.setModel(self._matches)
        self.suggestions.setItemDelegate(_FolderRow(self.suggestions))
        self.suggestions.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.suggestions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.suggestions.setUniformItemSizes(True)
        self.suggestions.setMouseTracking(True)
        self.suggestions.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.suggestions.clicked.connect(self._enter_folder)
        self.suggestions.setVisible(self._browser)
        self.retheme()

        folder = os.path.join(self._base, '')
        home = os.path.expanduser('~/')
        if folder.startswith(home):
            folder = '~/' + folder[len(home):]
        self._lineedit.textChanged.connect(self._changed)
        self._lineedit.setText(folder)

    def _rename(self):
        self.filename.setFocus()
        self.filename.setSelection(0, _length(os.path.splitext(self.filename.text())[0]))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F2 and not event.modifiers():
            if self.filename.hasFocus():
                self._lineedit.setFocus()
            else:
                self._rename()
        else:
            super().keyPressEvent(event)

    def _name_changed(self):
        self._show_error('')
        self._layout_header()
        self.update()

    def _resolve(self, path):
        if _UNSAFE.search(path):
            return None
        expanded = os.path.expanduser(path)
        if expanded.startswith('~'):
            return None
        return os.path.join(self._base, expanded)

    def _changed(self, text):
        if self._filling:
            return
        self._show_error('')
        self._cycling = False
        parent, slash, leaf = text.rpartition('/')
        self._prefix = parent + slash
        directory = self._resolve(self._prefix)
        if directory != self._directory:
            self._directory = directory
            self._folders.setStringList([])
            self._loading = directory is not None
            if self._loading:
                job = _Folders(directory, self._loaded)
                QThreadPool.globalInstance().start(job.scan)
        self._matches.setFilterRegularExpression('^' + (QRegularExpression.escape(leaf) if leaf else '[^.]'))
        self._select_first()

    @pyqtSlot(str, object)
    def _loaded(self, directory, names):
        if directory == self._directory:
            self._loading = False
            self._folders.setStringList(names)
            self._select_first()

    def _select_first(self):
        first = self._matches.index(0, 0)
        self.suggestions.setCurrentIndex(first)
        text = self._lineedit.text()
        suggestion = self._prefix + first.data() + '/' if first.isValid() else ''
        self._lineedit.ghost = suggestion[len(text):] if text != self._prefix else ''
        self._lineedit.update()
        self.update()

    def _enter_folder(self, index):
        self._lineedit.setFocus()
        path = self._prefix + index.data() + '/'
        if path == self._lineedit.text():
            self._changed(path)  # Descend into a previously tabbed suggestion.
        else:
            self._lineedit.setText(path)

    def item_focus(self, which):
        # qute maps Tab/Down and Backtab/Up to the same two commands. Cycle
        # siblings until the next edit, keeping the original prefix intact.
        if self.filename.hasFocus():
            self._lineedit.setFocus()
            return
        edit = self._lineedit
        if os.path.basename(edit.text()) in ('~', '.', '..'):
            edit.setText(edit.text() + '/')
            return
        count = self._matches.rowCount()
        if not count:
            return
        self._show_error('')
        step = 1 if which == 'next' else -1
        row = self.suggestions.currentIndex().row() + step if self._cycling else (0 if step > 0 else -1)
        index = self._matches.index(row % count, 0)
        self.suggestions.setCurrentIndex(index)
        self._filling = self._cycling = True
        edit.ghost = ''
        edit.setText(self._prefix + index.data() + '/')
        self._filling = False

    def _show_error(self, text):
        if text != self._error:
            self._error = text
            self.setAccessibleDescription(text or self._host)
            self.suggestions.setVisible(self._browser and not text)
            self.update()
        return False

    def accept(self, value=None, save=False):
        self._check_save_support(save)
        text = self._lineedit.text() if value is None else value
        path = self._resolve(text)
        if not path or not text.strip():
            return self._show_error('Enter a valid destination.')
        # :prompt-accept may supply a complete file path, or a directory
        # (including the native external folder picker's return value).
        folder = path.rstrip('/') or '/'
        explicit = value is not None and not path.endswith('/') and not os.path.isdir(folder)
        if explicit:
            folder, name = os.path.split(path)
        else:
            name = self.filename.text()
        if (not name.strip() or name in ('.', '..') or '/' in name or _UNSAFE.search(name)
                or len(os.fsencode(name)) > 255):
            if not explicit:
                self._rename()
            return self._show_error('Enter a valid filename without path separators.')
        target = os.path.join(folder, name)
        if len(os.fsencode(target)) >= 4096:
            return self._show_error('The destination path is too long.')
        if os.path.exists(folder) and not os.path.isdir(folder):
            return self._show_error('The destination must be a folder.')
        if os.path.isdir(target):
            return self._show_error('A folder already has that name. Rename the file with F2.')
        # qute owns parent creation, overwrite checks and last-used directory.
        return super().accept(target)

    def sizeHint(self):
        return QSize(632, 244 if self._browser else 168)

    def showEvent(self, event):
        super().showEvent(event)
        container = self.parentWidget()
        if not isinstance(container, prompt.PromptContainer) or event.spontaneous():
            return
        # Existing windows may already have a partial bound to qute's original
        # overlay method. Scope its final geometry write to this prompt's lifetime.
        self._margins = container.layout().contentsMargins()
        container.layout().setContentsMargins(_SHADOW, _SHADOW, _SHADOW, _SHADOW)
        container.setGeometry = self._center
        container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        container.installEventFilter(self)
        self._center()
        container.raise_()

    def _center(self, *_):
        container = self.parentWidget()
        window = container.parentWidget()
        w = min(window.width(), self.sizeHint().width() + 2 * _SHADOW)
        h = min(window.height(), self.sizeHint().height() + 2 * _SHADOW)
        QWidget.setGeometry(container, (window.width() - w) // 2, (window.height() - h) // 2, w, h)

    def hideEvent(self, event):
        container = self.parentWidget()
        if isinstance(container, prompt.PromptContainer) and not event.spontaneous():
            container.removeEventFilter(self)
            del container.setGeometry
            container.layout().setContentsMargins(self._margins)
            container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.StyleChange and watched is self.parentWidget():
            watched.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        elif event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return False

    def retheme(self):
        ink = self.ink = MainWindow._zen_aurora_ink()
        self.setStyleSheet(f'''
            QWidget {{ background: transparent; border: none; padding: 0; color: {ink.text}; }}
            QLineEdit {{ font: 19px "Adwaita Mono", monospace; selection-background-color: {ink.edge};
                        selection-color: {ink.text}; }}
            QLineEdit#save-name {{ font: 600 16px "Adwaita Sans"; }}
            QToolButton {{ border-radius: 6px; }}
            QToolButton:hover {{ background: {ink.hover}; }}
            QListView {{ outline: none; }}
            QScrollBar:vertical {{ width: 4px; margin: 0; }}
            QScrollBar::handle:vertical {{ background: {ink.rim}; border-radius: 2px; min-height: 14px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        ''')
        self.rename.setIcon(MainWindow._zen_space_icon('pencil-simple', QColor(ink.quiet)))
        self._layout_header()
        self.suggestions.viewport().update()
        self.update()

    def _layout_header(self):
        w = self.width()
        room = w // 3 if self._host and w >= 380 else 0
        width = min(self.filename.fontMetrics().horizontalAdvance(self.filename.text()) + 12, w - room - 105)
        self.filename.setGeometry(53, 14, max(32, width), 32)
        self.rename.setGeometry(self.filename.geometry().right(), 16, 28, 28)
        self._host_width = room

    def resizeEvent(self, event):
        self._layout_header()
        self._lineedit.setGeometry(65, 59, max(1, self.width() - 95), 45)
        self.suggestions.setGeometry(18, 115, max(1, self.width() - 36), min(74, max(0, self.height() - 169)))

    def paintEvent(self, event):
        ink = self.ink
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        MainWindow._zen_aurora_frame(p, self.rect(), ink)
        p.drawPixmap(18, 17, MainWindow._zen_transfer_icon(self.filename.text(), ink, 26))
        if self.filename.hasFocus():
            p.setPen(QColor(ink.accent))
            p.drawLine(53, 46, self.filename.geometry().right(), 46)
        if self._host_width:
            p.setFont(_font(13))
            p.setPen(QColor(ink.quiet))
            p.drawText(QRect(w - self._host_width - 24, 14, self._host_width, 32),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(self._host, Qt.TextElideMode.ElideLeft, self._host_width))
        p.setBrush(QColor(ink.field))
        p.setPen(QColor(ink.danger if self._error else ink.accent if self._lineedit.hasFocus() else ink.edge))
        p.drawRoundedRect(QRectF(18.5, 57.5, w - 37, 49), 11, 11)
        _icon(p, 'folder-open', ink.accent, 31, 70, 24)
        if self._error or self._browser and not self._loading and not self._matches.rowCount():
            p.setFont(_font(14))
            p.setPen(QColor(ink.danger if self._error else ink.quiet))
            room = h - 118 if self._error else h - 168
            p.drawText(QRect(24, 113, w - 48, room), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       self._error or 'No matching folders')
        if h >= 162 and w >= 135 and not self._error:
            self._footer(p, w, h)
        p.end()

    def _footer(self, p, w, h):
        ink = self.ink
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(1, 1, w - 2, h - 2), 19, 19)
        p.setClipPath(clip)
        p.fillRect(0, h - 50, w, 50, QColor(ink.foot))
        p.setPen(QColor(ink.rule))
        p.drawLine(1, h - 50, w - 1, h - 50)
        p.setFont(_font(13))

        def hint(x, key, width, action):
            rect = QRect(x, h - 37, width, 23)
            p.setBrush(QColor(ink.key))
            p.setPen(QColor(ink.rule))
            p.drawRoundedRect(rect, 5, 5)
            p.setPen(QColor(ink.text))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, key)
            p.setPen(QColor(ink.quiet))
            p.drawText(rect.translated(width + 8, 0).adjusted(0, 0, 60, 0), _ALIGN, action)

        if w >= 350:
            hint(23, 'Tab', 36, 'Complete')
        if w >= 532:
            hint(160, 'Ctrl X', 47, 'Open instead')
        if w >= 228:
            hint(w - 219, 'Esc', 35, 'Cancel')
        hint(w - 114, 'Enter', 45, 'Save')


def _retheme(window):
    current = window._prompt_container._prompt
    if getattr(current, '_zen_native', None) is _NativePrompt:
        current.retheme()


_question._zen_native = _native_question
downloads.get_filename_question = _question
prompt.DownloadFilenamePrompt = _Save
MainWindow._zen_save_retheme = staticmethod(_retheme)
