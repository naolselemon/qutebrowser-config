"""Mount qutebrowser's real command editor, pickers and page find in Aurora."""

import re
from dataclasses import dataclass
from itertools import count

from qutebrowser.api import cmdutils
from qutebrowser.commands import cmdexc, parser
from qutebrowser.completion.models import completionmodel, listcategory, miscmodels
from qutebrowser.completion.models import util as completion_util
from qutebrowser.config import config as runtime_config
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.mainwindow.statusbar.command import Command
from qutebrowser.misc import objects
from qutebrowser.qt.core import (
    QCoreApplication, QEvent, QModelIndex, QPointF, QRect, QRectF,
    QRegularExpression, QSize, Qt, QTimer, QUrl,
)
from qutebrowser.qt.gui import (
    QColor, QFont, QFontMetrics, QIcon, QMouseEvent, QPainter, QPen,
    QRegion, QTextCharFormat, QTextLayout, QTextOption,
)
from qutebrowser.qt.widgets import (
    QFrame, QHBoxLayout, QLabel, QStyle, QStyledItemDelegate, QStyleOptionFrame,
)
from qutebrowser.utils import objreg, urlutils


# Only a complete leading selector, with native :open boolean flags before it.
# Native command/search parsing, not this matcher, remains responsible for URLs.
_GOOGLE = re.compile(
    r'^:(?:open[ \t]+'
    r'(?:(?:--(?:related|bg|tab|window|secure|private)|-[rbtwsp]+)[ \t]+)*'
    r'(?:--[ \t]+)?)?'
    r'(?P<engine>@google)(?=$|[ \t])'
)

_PARSER = parser.CommandParser()
_OPEN_FLAGS = dict(related='r', bg='b', tab='t', window='w',
                   secure='s', private='p')
_DESTINATIONS = {'b': 'Background tab', 't': 'New tab', 'w': 'New window',
                 'p': 'Private window'}
_SHORT_CHIPS = {'DuckDuckGo': 'DDG', 'Background tab': 'BG tab',
                'New window': 'Window', 'Private window': 'Private'}


def _route(text, tab):
    """Preview :open without running commands, expanding variables, or looking up DNS."""
    if not text.startswith(':') or ';;' in text:
        return '', ''
    try:
        result, = _PARSER.parse_all(text)
    except cmdexc.Error:
        return '', ''
    if result.cmd.name != 'open':
        return '', ''
    flags = set()
    query = ''
    terminated = False
    for arg in result.args:
        if not terminated and arg == '--':
            terminated = True
        elif not terminated and arg.startswith('--'):
            flag = _OPEN_FLAGS.get(arg[2:])
            if flag is None:
                return '', ''
            flags.add(flag)
        elif not terminated and arg.startswith('-') and arg != '-':
            if any(flag not in _OPEN_FLAGS.values() for flag in arg[1:]):
                return '', ''
            flags.update(arg[1:])
        elif not query:
            query = arg.strip()
        else:
            return '', ''
        if query:
            terminated = True
    destinations = flags.intersection(_DESTINATIONS)
    if len(destinations) > 1:
        return '', ''
    if destinations:
        destination = _DESTINATIONS[destinations.pop()]
    else:
        destination = 'New tab' if tab is None or tab.navigation_blocked() else ''
    return _search_chip(text, query), destination


def _search_chip(text, query):
    if not query or '{' in query or _GOOGLE.match(text):
        return ''
    engines = runtime_config.val.url.searchengines
    if query in engines or query in objreg.get('quickmark-manager').marks:
        # An engine token on its own isn't a query; quickmarks win over searches.
        return ''
    if urlutils.get_path_if_valid(query) is not None:
        return ''
    if runtime_config.val.url.auto_search == 'dns':
        # For ambiguous addresses, leave navigation to the real, potentially
        # blocking DNS check when Enter is pressed.
        if QUrl.fromUserInput(query).isValid():
            return ''
    elif urlutils.is_url(query):
        return ''
    key, term = urlutils._parse_search_term(query)
    if not term:
        return ''
    host = QUrl(engines[key or 'DEFAULT']).host().removeprefix('www.')
    return {'duckduckgo.com': 'DuckDuckGo', 'google.com': 'Google'}.get(host, host)


@dataclass(frozen=True)
class _TabResult:
    title: str
    location: str
    icon: QIcon | None = None
    sleeping: bool = False
    badges: tuple[str, ...] = ()
    glyph: str = ''
    branch: str | None = None


# Other native completion models can use the same two-line result renderer.
MainWindow._zen_tab_result = _TabResult


def _tab_location(url):
    if url.isLocalFile():
        return f'Local file  ·  {url.fileName()}' if url.fileName() else 'Local file'
    if url.scheme() in ('about', 'qute'):
        return url.toDisplayString()
    return url.host() or 'No address'


_native_tabs = getattr(miscmodels.tabs, '_zen_switchboard_original', miscmodels.tabs)


def _switchboard_tabs(*, info=None):
    """Use qutebrowser's tab IDs, matcher and actions, including typed Enter."""
    model = _native_tabs(info=info)
    results = {}
    for category in model._categories:
        source = category.srcmodel
        for row in range(source.rowCount()):
            identity = source.item(row, 0).text()
            window_id, position = map(int, identity.split('/'))
            tabs = objreg.window_registry[window_id].tabbed_browser.widget
            index = position - 1
            tab = tabs.widget(index)
            url_item = source.item(row, 1)
            url = MainWindow._zen_tab_restore_url(tab)
            if url is not None:
                # Native lazy tabs have no live URL. Search their saved address.
                url_item.setText(url.toDisplayString())
            if info is None:
                continue
            if url is None:
                url = QUrl(url_item.text())
            title = source.item(row, 2).text() or 'Untitled tab'
            badges = tuple(badge for badge, show in (
                ('PIN', tab.data.pinned),
                ('Current', window_id == info.win_id and tab is tabs.currentWidget()),
            ) if show)
            results[identity] = _TabResult(
                title, _tab_location(url), MainWindow._zen_tab_logo(tab, tabs.tabIcon(index)),
                MainWindow._zen_tab_is_sleeping(tab), badges,
            )
        if info is not None and category.name != 'Windows':
            label = 'This window' if category.name == str(info.win_id) else f'Window {category.name}'
            category.name = label
    if info is not None:
        model._zen_tab_results = results
        # Keep the URL and title columns for native matching; paint only column 0.
        model.column_widths = (100, 0, 0, 0)
    return model


_switchboard_tabs._zen_switchboard_original = _native_tabs
miscmodels.tabs = _switchboard_tabs
if _tab_select := objects.commands.get('tab-select'):
    _tab_select.get_pos_arg_info(0).completion = _switchboard_tabs


_CLOSED_TITLE = 'Recently closed'
_CLOSED_KEY = re.compile(r'@close/[0-9]+')
if not hasattr(MainWindow, '_zen_closed_sequence'):
    MainWindow._zen_closed_sequence = count(1)


def _record_closed_tab(browser, tab, *, add_undo=True, new_undo=True, crashed=False):
    stack = browser.undo_stack
    previous = stack[-1][-1] if add_undo and stack else None
    index = browser.widget.indexOf(tab) if add_undo else -1
    title = browser.widget.page_title(index) if index >= 0 else ''
    if add_undo and not browser.is_shutting_down:
        browser.widget.tab_bar()._zen_transitions.begin('close', tab)
    _record_closed_tab._zen_closed_original(
        browser, tab, add_undo=add_undo, new_undo=new_undo, crashed=crashed)
    if title and stack and stack[-1][-1] is not previous:
        # Keep the title beside the same native undo entry, not in a second history.
        stack[-1][-1]._zen_closed_title = title


def _install_closed_titles(browser):
    owner = type(browser)
    previous = owner._remove_tab
    if previous is not _record_closed_tab:
        _record_closed_tab._zen_closed_original = getattr(previous, '_zen_closed_original', previous)
        owner._remove_tab = _record_closed_tab


def _closed_key(entry):
    if not hasattr(entry, '_zen_closed_key'):
        entry._zen_closed_key = f'@close/{next(MainWindow._zen_closed_sequence)}'
    return entry._zen_closed_key


def _closed_title(entry):
    url = entry.url
    return (getattr(entry, '_zen_closed_title', '') or url.fileName()
            or url.host() or url.toDisplayString() or 'Untitled tab')


def _closed_location(url):
    location = _tab_location(url)
    path = url.path()
    if url.scheme() in ('http', 'https') and path not in ('', '/'):
        return f'{location}  ·  {path}'
    return location


def _closed_model(browser, *, render):
    results = {}
    entries = []
    for group in reversed(browser.undo_stack):
        head = group[0]
        choice = _closed_key(head)
        terms = ' '.join(
            f'{_closed_title(entry)} {entry.url.toDisplayString(QUrl.UrlFormattingOption.RemovePassword)}'
            for entry in group)
        entries.append((choice, terms))
        if render:
            badges = (f'{len(group)} tabs',) if len(group) > 1 else ('PIN',) if head.pinned else ()
            results[choice] = _TabResult(
                _closed_title(head), _closed_location(head.url), badges=badges, glyph='↶')
    model = completionmodel.CompletionModel(column_widths=(100, 0))
    model.add_category(listcategory.ListCategory(_CLOSED_TITLE, entries, sort=False))
    if render:
        model._zen_tab_results = results
        model._zen_picker_labels = (_CLOSED_TITLE, 'No recently closed tabs',
                                    'No matching closed tabs')
    return model


def _closed_completion(*, info):
    return _closed_model(objreg.window_registry[info.win_id].tabbed_browser, render=True)


objects.commands.pop('recently-closed', None)


@cmdutils.register(name='recently-closed', maxsplit=0)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('query', completion=_closed_completion)
def _recently_closed(win_id, query=''):
    """Restore a recent close in this window by title or address."""
    browser = objreg.window_registry[win_id].tabbed_browser
    query = query.strip()
    if not query:
        if not browser.undo_stack:
            raise cmdutils.CommandError('No recently closed tabs in this window.')
        browser.undo()
        return
    choice = query
    if not _CLOSED_KEY.fullmatch(query):
        model = _closed_model(browser, render=False)
        model.set_pattern(query)
        first = model.first_item()
        if not first.isValid():
            raise cmdutils.CommandError('No matching closed tabs.')
        choice = first.data()
    # Resolve a selection by identity, not the undo depth shown when it was
    # picked. Other closes, restores, or stack limits can shift every depth.
    for depth, group in enumerate(reversed(browser.undo_stack), 1):
        if getattr(group[0], '_zen_closed_key', None) == choice:
            browser.undo(depth)
            return
    raise cmdutils.CommandError('That closed tab is no longer available.')


_TRAIL_KEY = re.compile(r'@trail/([0-9]{1,20})')


def _trail_model(window, *, render):
    tracker = getattr(window, '_zen_trails', None)
    entries = []
    results = {}
    if tracker is not None:
        for node_id, title, url, prefix, state in tracker.rows():
            key = f'@trail/{node_id}'
            entries.append((key, f'{title} {url}'))
            if render:
                results[key] = _TabResult(title or 'Untitled page', url,
                                          badges=(state,), branch=prefix)
    # The category searches both fields, but the native view can select only
    # the ID column. Page-controlled text never becomes command text.
    model = completionmodel.CompletionModel(column_widths=(100,))
    model.add_category(listcategory.ListCategory('Research trail', entries, sort=False))
    if render:
        model._zen_tab_results = results
        empty = ('Trails are off in private windows' if window.is_private
                 else 'No trail for this page')
        model._zen_picker_labels = ('Research trail', empty,
                                    'No matching trail pages' if entries else empty)
        model._zen_trail_picker = True
    return model


def _trail_completion(*, info):
    return _trail_model(objreg.window_registry[info.win_id], render=True)


objects.commands.pop('trail', None)


@cmdutils.register(name='trail', maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('query', completion=_trail_completion)
def _trail(win_id, query=''):
    """Explore the current research trail by title or address."""
    window = objreg.window_registry[win_id]
    query = query.strip()
    if not query:
        window.status.cmd.cmd_set_text(':trail ')
        return
    tracker = getattr(window, '_zen_trails', None)
    if tracker is None:
        raise cmdutils.CommandError('No trail is available in this window.')
    if not query.startswith('@trail/'):
        model = _trail_model(window, render=False)
        model.set_pattern(query)
        first = model.first_item()
        if not first.isValid():
            raise cmdutils.CommandError('No matching trail pages.')
        query = first.data()
    match = _TRAIL_KEY.fullmatch(query)
    if match is None or not tracker.activate(int(match[1])):
        raise cmdutils.CommandError('That trail page is no longer available.')


def _accept_trail_click(view, index):
    if index.parent().isValid() and getattr(index.model(), '_zen_trail_picker', False):
        # Native selection already put this ID into the editor.
        if view._cmd.text() == f':trail {index.data()}':
            view._cmd.command_accept()


def _span_categories(view, model):
    if model is not None:
        root = QModelIndex()
        for row in range(model.rowCount()):
            view.setFirstColumnSpanned(row, root, True)


def _command_widths(width):
    # Keep the description searchable even where only the name and keys fit.
    return (34, 51, 15) if width >= 530 else (72, 0, 28)


def _set_model(view, model):
    view.show_commands = (model is not None and len(model._categories) == 1
                          and model._categories[0].name == 'Commands')
    if view.show_commands:
        model.column_widths = _command_widths(view.width())
    view.setUniformRowHeights(not hasattr(model, '_zen_tab_results'))
    view._zen_set_model_original(model)
    _span_categories(view, model)


def _install_completions(view):
    if not hasattr(view, '_zen_set_model_original'):
        view._zen_set_model_original = view.set_model
    view.set_model = _set_model.__get__(view)
    if hasattr(view, '_zen_trail_click'):
        view.doubleClicked.disconnect(view._zen_trail_click)
    view._zen_trail_click = _accept_trail_click.__get__(view)
    view.doubleClicked.connect(view._zen_trail_click)
    delegate = view.itemDelegate()
    view._delegate = _Completions(view)
    view.setItemDelegate(view._delegate)
    delegate.deleteLater()
    _span_categories(view, view.model())


def _draw_trail_branch(painter, rect, data, panel, child_below):
    """Draw a continuous fork without putting decoration in the page title."""
    x, y = rect.left() + 25, rect.center().y()
    step = min(16, max(6, rect.width() // 30))
    top, bottom = rect.top(), rect.bottom() + 1
    painter.setPen(QPen(QColor(panel.ink.rim), 1.25))
    for arm in data.branch[::3]:
        if arm == '│':
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        elif arm in '├└':
            painter.drawLine(QPointF(x, top), QPointF(x, bottom if arm == '├' else y))
            painter.drawLine(QPointF(x, y), QPointF(x + step, y))
        x += step
    if child_below:
        painter.drawLine(QPointF(x, y), QPointF(x, bottom))
    accent = QColor(panel.ink.accent)
    current = data.badges == ('Current',)
    painter.setPen(QPen(accent if current else QColor(panel.ink.quiet), 1.25))
    painter.setBrush(accent if current else QColor(panel.ink.base))
    painter.drawEllipse(QPointF(x, y), 3.8, 3.8)
    return x + 13


def _draw_tab_result(painter, rect, data, panel, font, *, child_below=False):
    foreground = QColor(panel.ink.text)
    soft = QColor(panel.ink.quiet)
    x, y = rect.left(), rect.center().y()
    if getattr(data, 'branch', None) is not None:
        left = _draw_trail_branch(painter, rect, data, panel, child_below)
    else:
        tile = QRectF(x + 19, y - 15, 30, 30)
        ring = QPen(soft if data.sleeping else QColor(panel.ink.rim), 1.2)
        if data.sleeping:
            ring.setDashPattern([1, 2.4])
            ring.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(ring)
        painter.setBrush(QColor(panel.ink.base))
        painter.drawEllipse(tile)
        if data.icon is not None and not data.icon.isNull():
            data.icon.paint(painter, QRect(round(tile.center().x() - 8), round(y - 8), 16, 16))
        elif data.glyph:
            painter.setFont(font)
            painter.setPen(foreground)
            painter.drawText(tile, int(Qt.AlignmentFlag.AlignCenter), data.glyph)
        left = tile.right() + 10
    right = rect.right() - 16
    detail_font = QFont(font)
    detail_font.setPixelSize(11)
    detail_font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(detail_font)
    for badge in data.badges:
        width = painter.fontMetrics().horizontalAdvance(badge) + 14
        if right - left < width + 54:
            break
        face = QRectF(right - width, y - 9, width, 18)
        painter.setPen(QColor(panel.ink.rim))
        painter.setBrush(QColor(panel.ink.selected if badge == 'PIN' else panel.ink.base))
        painter.drawRoundedRect(face, 4, 4)
        painter.setPen(foreground)
        painter.drawText(face, int(Qt.AlignmentFlag.AlignCenter), badge)
        right -= width + 6

    width = max(0, int(right - left))
    text_flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    title_font = QFont(font)
    title_font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(title_font)
    painter.setPen(foreground)
    title = painter.fontMetrics().elidedText(data.title, Qt.TextElideMode.ElideRight, width)
    painter.drawText(QRectF(left, y - 18, width, 20), text_flags, title)
    painter.setFont(detail_font)
    painter.setPen(soft)
    location = painter.fontMetrics().elidedText(data.location, Qt.TextElideMode.ElideMiddle, width)
    painter.drawText(QRectF(left, y + 2, width, 16), text_flags, location)


class _Completions(QStyledItemDelegate):
    """Draw one Aurora row across the native tree's selectable columns."""

    def __init__(self, view):
        super().__init__(view)
        self.panel = view.window()._zen_commands
        self._pattern = None
        self._matches = None
        self.title = QFont(self.panel.font())
        self.title.setPixelSize(15)
        self.title.setWeight(QFont.Weight.Medium)
        self.detail = QFont(self.panel.font())
        self.detail.setPixelSize(14)
        self.heading = QFont(self.title)
        self.heading.setPixelSize(13)
        self.heading.setWeight(QFont.Weight.DemiBold)

    def sizeHint(self, option, index):
        if hasattr(index.model(), '_zen_tab_results'):
            return QSize(0, 52 if index.parent().isValid() else 36)
        return QSize(0, 40)

    def paint(self, p, option, index):
        cell = option.rect
        view = self.parent()
        panel = self.panel
        ink = panel.ink
        p.save()
        p.setClipRect(cell, Qt.ClipOperation.IntersectClip)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not index.parent().isValid():
            p.setPen(QColor(ink.quiet))
            p.setFont(self.heading)
            if view.show_commands:
                for col, heading in enumerate(('Command', 'Description', 'Shortcut')):
                    if view.columnWidth(col) > 78:
                        x = view.columnViewportPosition(col) + (4 if col else 15)
                        p.drawText(cell.adjusted(x, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, heading)
            else:
                title = p.fontMetrics().elidedText(str(index.data()), Qt.TextElideMode.ElideRight, cell.width() - 30)
                p.drawText(cell.adjusted(15, 0, -15, 0), Qt.AlignmentFlag.AlignVCenter, title)
        else:
            rect = QRect(1, cell.top() + 1, view.viewport().width() - 2, cell.height() - 2)
            panel.highlight(p, rect, option.state)
            rows = getattr(index.model(), '_zen_tab_results', None)
            if rows is None:
                self._text(p, cell, index)
            elif index.column() == 0:
                row = rows[index.data()]
                child = False
                if row.branch is not None:
                    following = rows.get(index.siblingAtRow(index.row() + 1).data())
                    child = following is not None and len(following.branch) > len(row.branch)
                _draw_tab_result(p, cell, row, panel, self.title, child_below=child)
        p.restore()

    def _text(self, p, rect, index):
        text = index.data()
        if text is None or text == '':
            return
        col = index.column()
        ink = self.panel.ink
        shortcut = self.parent().show_commands and col == 2
        p.setFont(self.heading if shortcut else self.title if col == 0 else self.detail)
        if shortcut:
            text = re.sub(r'<([^<>]+)>', r'\1', text)
        p.setPen(QColor(ink.text if col == 0 else ink.quiet))
        rect = rect.adjusted(15 if col == 0 else 4, 0, -10, 0)
        text = p.fontMetrics().elidedText(str(text), Qt.TextElideMode.ElideRight, rect.width())
        pattern = self.parent().pattern
        if not pattern or not pattern.strip() or col not in index.model().columns_to_filter(index):
            p.drawText(rect, Qt.AlignmentFlag.AlignVCenter, text)
            return
        # Qt offsets stay in UTF-16 even with non-BMP text before a hit.
        if pattern != self._pattern:
            words = sorted(pattern.split(), key=len, reverse=True)
            self._matches = QRegularExpression('|'.join(map(re.escape, words)),
                                               QRegularExpression.PatternOption.CaseInsensitiveOption)
            self._pattern = pattern
        matches = self._matches.globalMatch(text)
        if not matches.hasNext():
            p.drawText(rect, Qt.AlignmentFlag.AlignVCenter, text)
            return
        style = QTextCharFormat()
        style.setForeground(QColor(ink.accent))
        spans = []
        while matches.hasNext():
            hit = matches.next()
            span = QTextLayout.FormatRange()
            span.start, span.length, span.format = hit.capturedStart(), hit.capturedLength(), style
            spans.append(span)
        layout = QTextLayout(text, p.font())
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        layout.draw(p, QPointF(rect.left(), rect.center().y() - line.height() / 2), spans)


# Keep native alias routing, but give its completion a human-readable label.
_original_cmd_completions = getattr(
    completion_util.get_cmd_completions, '_google_label_original',
    completion_util.get_cmd_completions)


def _get_cmd_completions(info, include_hidden, include_aliases, prefix=''):
    rows = _original_cmd_completions(info, include_hidden, include_aliases, prefix)
    if include_aliases:
        for index, (name, description, bindings) in enumerate(rows):
            if name == '@google':
                rows[index] = (name, 'Alias for Google', bindings)
                break
    return rows


_get_cmd_completions._google_label_original = _original_cmd_completions
completion_util.get_cmd_completions = _get_cmd_completions


class GoogleBadge(QFrame):
    """An editable, removable decoration over the native selector glyphs."""

    def __init__(self, command):
        super().__init__(command)
        self.setObjectName('google-engine-mask')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._command = command
        self._match = None
        self._layout_key = None
        self._preedit = False
        self._selected = None
        self._clip = None
        self._pill = QFrame(self)
        self._pill.setObjectName('google-engine-pill')
        self._pill.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self._pill)
        row.setSpacing(0)
        self._label = QLabel('Google', self._pill)
        self._label.setAccessibleName('Google')
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self._label)
        self.setAccessibleName('Google')
        self.setToolTip('Google search engine')
        self.hide()
        command.textChanged.connect(self.sync)
        command.cursorPositionChanged.connect(self.sync)
        command.selectionChanged.connect(self.sync)
        command.installEventFilter(self)
        self.refresh_theme(command.window()._zen_commands.ink)

    def refresh_theme(self, ink):
        self._background = ink.top
        self._pill_background, self._pill_foreground = ink.selected, ink.accent
        self._selection_background, self._selection_foreground = ink.edge, ink.text
        self._selected = None
        self._layout_key = None
        self.sync()

    def sync(self, *_args):
        self._match = _GOOGLE.match(self._command.text())
        self.position_badge()

    def _style(self, selected):
        if selected == self._selected:
            return
        self._selected = selected
        background = (self._selection_background if selected
                      else self._pill_background)
        foreground = (self._selection_foreground if selected
                      else self._pill_foreground)
        self.setStyleSheet(f'''
            QFrame#google-engine-mask {{
                background: {self._background}; border: none;
            }}
            QFrame#google-engine-pill {{
                background: {background}; color: {foreground};
                border: none; border-radius: {self._pill_height // 2}px;
            }}
            QLabel {{
                background: transparent; color: {foreground};
                border: none; padding: 0px;
            }}
        ''')

    def position_badge(self):
        command = self._command
        match = self._match
        if match is None or self._preedit:
            self.hide()
            return
        start, end = match.span('engine')
        cursor = command.cursorPosition()
        selection_start = command.selectionStart()
        selection_end = command.selectionEnd()
        overlaps = selection_start < end and selection_end > start
        selected = selection_start <= start and selection_end >= end
        # Reveal raw text for precise native editing and partial selections.
        if ((not command.hasSelectedText() and start <= cursor < end)
                or (overlaps and not selected)):
            self.hide()
            return
        key = (command.displayText(), command.font().toString(), start, end)
        if self._layout_key != key:
            self._layout_key = key
            self._text_layout = QTextLayout(key[0], command.font())
            option = QTextOption()
            option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
            option.setFlags(QTextOption.Flag.IncludeTrailingSpaces)
            self._text_layout.setTextOption(option)
            self._text_layout.setCursorMoveStyle(command.cursorMoveStyle())
            self._text_layout.beginLayout()
            self._line = self._text_layout.createLine()
            self._text_layout.endLayout()
            token_width = round(self._x(end) - self._x(start))
            # Put the breathing room inside the capsule; only one pixel at
            # each end of the selector is needed to clear the native caret.
            pad = max(4, min(10, token_width // 6))
            self._pill.layout().setContentsMargins(pad, 0, pad, 0)
            font = command.font()
            pixel_size = max(8, round(command.fontMetrics().height() * .8))
            font.setPixelSize(pixel_size)
            while (pixel_size > 8 and
                   QFontMetrics(font).horizontalAdvance('Google') + 2 * pad + 2 > token_width):
                pixel_size -= 1
                font.setPixelSize(pixel_size)
            self._label.setFont(font)
            self._pill_height = QFontMetrics(font).height() + 10
            self._token_width = token_width
            self._selected = None
        # Qt's native cursor damage rectangle extends 5px before the caret.
        # Match QWidgetLineControl's QTextLayout to retain shaping, bidi,
        # UTF-16 positions and the native horizontal scroll offset.
        origin = command.cursorRect().x() + 5 - round(self._x(cursor))
        x = origin + round(self._x(start))
        y = (command.height() - self._pill_height) // 2
        self.setGeometry(x, 0, self._token_width, command.height())
        self._pill.setGeometry(1, y, self._token_width - 2, self._pill_height)
        option = QStyleOptionFrame()
        command.initStyleOption(option)
        contents = command.style().subElementRect(
            QStyle.SubElement.SE_LineEditContents, option, command)
        visible = contents.intersected(self.geometry())
        if visible.isEmpty():
            self.hide()
            return
        clip = visible.translated(-x, 0)
        if clip != self._clip:
            self._clip = clip
            self.setMask(QRegion(clip))
        self._style(selected)
        self.show()

    def _x(self, position):
        return self._line.cursorToX(position)[0]

    def remove_engine(self):
        command = self._command
        match = _GOOGLE.match(command.text())
        if match is None:
            return
        raw = command.text()
        start, end = match.span('engine')
        cursor = command.cursorPosition()
        if start == 1:
            # A bare alias must become :open, not an invalid :query command.
            replacement = 'open' if end < len(raw) else 'open '
        else:
            replacement = ''
            while end < len(raw) and raw[end] in ' \t':
                end += 1
        command.setSelection(start, end - start)
        command.insert(replacement)
        if cursor >= end:
            cursor += len(replacement) - (end - start)
        elif cursor > start:
            cursor = start + len(replacement)
        command.setCursorPosition(cursor)
        command.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def eventFilter(self, watched, event):
        if watched is self._command:
            kind = event.type()
            if kind == QEvent.Type.KeyPress and self._match is not None:
                end = self._match.end('engine')
                if (event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
                        and event.modifiers() == Qt.KeyboardModifier.NoModifier
                        and not self._command.hasSelectedText()
                        and self._command.cursorPosition() >= end
                        and not self._command.text()[end:].strip()):
                    self.remove_engine()
                    return True
            elif kind == QEvent.Type.InputMethod:
                self._preedit = bool(event.preeditString())
            elif kind in (QEvent.Type.FontChange, QEvent.Type.Resize,
                          QEvent.Type.Show):
                self.position_badge()
        return super().eventFilter(watched, event)

    def event(self, event):
        # Keep native mouse placement, drag-selection and double-click editing.
        if event.type() in (QEvent.Type.MouseButtonPress,
                            QEvent.Type.MouseButtonRelease,
                            QEvent.Type.MouseButtonDblClick,
                            QEvent.Type.MouseMove):
            local = event.position() + self.pos().toPointF()
            forwarded = QMouseEvent(event.type(), local, event.globalPosition(),
                                    event.button(), event.buttons(),
                                    event.modifiers())
            QCoreApplication.sendEvent(self._command, forwarded)
            event.setAccepted(forwarded.isAccepted())
            return True
        return super().event(event)


# A post-paint callback is necessary: QLineEdit updates horizontal scrolling
# inside paintEvent, after text/cursor signals. Keep one wrapper across reloads.
_original_command_paint = getattr(Command.paintEvent, '_google_badge_original',
                                  Command.paintEvent)


def _command_paint(command, event):
    _original_command_paint(command, event)
    badge = getattr(command, '_google_badge', None)
    if badge is not None:
        badge.position_badge()


_command_paint._google_badge_original = _original_command_paint
Command.paintEvent = _command_paint


class _FindLens(QLabel):
    """Show the active page's native find status without running another search."""

    def __init__(self, panel):
        super().__init__(panel.surface)
        self._panel = panel
        self._command = panel.field
        self._tabs = panel.host.tabbed_browser.widget
        self.setObjectName('aurora-find')
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        panel.host.tabbed_browser.cur_search_match_changed.connect(self._refresh)
        runtime_config.instance.changed.connect(self._config_changed)

    def sync(self, width):
        if self._command.prefix() not in ('/', '?'):
            self.hide()
            return False
        query = self._command.text()[1:]
        tab = self._tabs.currentWidget()
        search = tab.search if tab is not None else None
        active = query and search is not None and search.search_displayed and search.text == query
        if not query or search is None:
            text, compact = 'Find on page', 'Find'
        elif not runtime_config.val.search.incremental:
            text, compact = 'Enter to find', 'Enter'
        elif not active:
            text, compact = 'Find on page', 'Find'
        elif search._pending_searches:
            text, compact = 'Searching…', '…'
        elif search.match.total:
            text = f'{search.match.current} of {search.match.total}'
            compact = str(search.match)
        else:
            text, compact = 'No matches', '0 found'
        display = compact if width < 215 else text
        if display != self.text():
            self.setText(display)
        if text != self.accessibleName():
            self.setAccessibleName(text)
        self.setVisible(width >= 150)
        return True

    def _refresh(self, *_args):
        if self._panel.scope == 'find':
            self._panel._schedule()

    def _config_changed(self, setting):
        if setting == 'search.incremental':
            self._refresh()

    def dispatch(self):
        dispatcher = self._panel.host._command_dispatcher
        # Native search captures this method in its per-request callback. Route
        # only searches issued by the visible editor to the lens; :search and
        # n/N retain their normal warnings, as does non-incremental search.
        dispatcher._search_cb = self._show_result
        try:
            return _native_handle_search(self._command)
        finally:
            del dispatcher._search_cb

    def _show_result(self, _found, *, text):
        if self._command.text()[1:] == text:
            self._refresh()


_native_handle_search = getattr(Command._handle_search, '_zen_find_original',
                                Command._handle_search)


def _handle_search(command):
    lens = getattr(command, '_zen_find_lens', None)
    if (lens is not None and command.prefix() in ('/', '?')
            and runtime_config.val.search.incremental):
        return lens.dispatch()
    return _native_handle_search(command)


_handle_search._zen_find_original = _native_handle_search
Command._handle_search = _handle_search


class _Commands(MainWindow._zen_aurora_palette):
    """Keep a single native editor per window, including across config-source."""

    def __init__(self, window):
        super().__init__(window)
        window._zen_commands = self
        self.hide()
        self.scope = 'commands'
        self.field = cmd = window.status.cmd
        self.results = view = window._completion
        self._route = ('', '')
        self._route_text = ''
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.fit)

        cmd.show_cmd.disconnect(window.status._show_cmd_widget)
        window.status._stack.removeWidget(cmd)
        window.status._stack.setCurrentWidget(window.status.txt)
        window._overlays[:] = [entry for entry in window._overlays if entry[0] is not view]
        if view.receivers(view.update_geometry):
            view.update_geometry.disconnect()
        cmd.setParent(self.surface)
        cmd.setStyleSheet('')
        cmd.setFrame(False)
        cmd.show()
        view.setParent(self.surface)
        view.setAccessibleName('Command completions')
        view.header().setMinimumSectionSize(0)
        view.show_commands = False
        view.setAlternatingRowColors(False)
        view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        view.setMouseTracking(True)
        view.setCursor(Qt.CursorShape.PointingHandCursor)
        view.setVerticalScrollMode(view.ScrollMode.ScrollPerPixel)
        view.hide()
        _install_completions(view)
        self._native_set_pattern = view.set_pattern
        view.set_pattern = self._set_completion_pattern

        self._engine = QLabel(self.surface)
        self._destination = QLabel(self.surface)
        self._lens = cmd._zen_find_lens = _FindLens(self)
        for label in (self._engine, self._destination, self._lens):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label.hide()
        self._prompt = QLabel('Type a command', cmd)
        self._prompt.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._prompt.hide()
        self.retheme()
        cmd.show_cmd.connect(self._show_command)
        cmd.hide_cmd.connect(self._hide_command)
        cmd.textChanged.connect(self._update_route)
        view.update_geometry.connect(self._schedule)
        view.installEventFilter(self)
        cmd.installEventFilter(self)
        window.installEventFilter(self)
        window.tabbed_browser.current_tab_changed.connect(self._update_route)
        runtime_config.instance.changed.connect(self._config_changed)

    def retheme(self):
        super().retheme()
        ink = self.ink
        self.results.setStyleSheet('')
        self.results.viewport().setAutoFillBackground(False)
        self.surface.setStyleSheet(f'''
            QWidget#aurora-surface > QLabel {{ font-size: 14px; color: {ink.text}; background: {ink.key};
                border: 1px solid {ink.rule}; border-radius: 8px; padding: 0 10px; }}
            QWidget#aurora-surface > QLabel#aurora-find {{ color: {ink.accent}; background: {ink.selected}; }}
        ''')
        self._prompt.setStyleSheet(f'color: {ink.quiet}; background: transparent; font-size: 18px;')
        self._schedule()

    def _set_completion_pattern(self, pattern):
        self._native_set_pattern(pattern)
        model = self.results.model()
        if model is not None:
            labels = getattr(model, '_zen_picker_labels', None)
            if labels is not None:
                empty = model.count() == 0
                name, no_entries, no_matches = labels
                label = no_matches if pattern.strip() else no_entries
                model._categories[0].name = label if empty else name
                if (getattr(model, '_zen_trail_picker', False)
                        or (empty and runtime_config.val.completion.show == 'always')):
                    self.results.show()
                self.results.viewport().update()
            root = QModelIndex()
            for row in range(model.rowCount()):
                category = model.index(row, 0)
                empty = model.rowCount(category) == 0 and not model.canFetchMore(category)
                self.results.setRowHidden(row, root, empty and labels is None)
        self._schedule()

    def _result_height(self, room):
        return 0 if self.results.isHidden() else min(room, self.results.sizeHint().height())

    def _hints(self):
        model = self.results.model()
        return 'Run', not self.results.isHidden() and model is not None and bool(model.count())

    def _trailing(self):
        if self.scope == 'find':
            self._lens.sync(self.width())
            return self._lens.text()
        return self._route

    def _place_controls(self, w, small):
        end = w - (12 if small else 24)
        if self.scope == 'find':
            self._engine.hide()
            self._destination.hide()
            if not self._lens.isHidden():
                width = self._lens.sizeHint().width()
                end -= width
                self._lens.setGeometry(end, self.cy - 16, width, 32)
            return end
        self._lens.hide()
        for label, text in ((self._destination, self._route[1]), (self._engine, self._route[0])):
            short = _SHORT_CHIPS.get(text, text) if small else text
            label.setText(label.fontMetrics().elidedText(short, Qt.TextElideMode.ElideRight, min(140, w // 4)))
            width = label.sizeHint().width()
            visible = bool(text) and end - width > (180 if small else 300)
            label.setVisible(visible)
            if visible:
                end -= width
                label.setGeometry(end, self.cy - 16, width, 32)
                end -= 6
        return end

    def fit(self):
        super().fit()
        self._prompt.setGeometry(18, 0, max(0, self.field.width() - 18), self.field.height())
        self.update_footer()

    def _config_changed(self, setting):
        if setting in ('aliases', 'url.auto_search', 'url.searchengines',
                       'url.open_base_url', 'tabs.pinned.frozen'):
            self._update_route()

    def _update_route(self, *_args):
        self._route_text = self.field.text()
        self._prompt.setVisible(self._route_text == ':')
        self.scope = 'find' if self.field.prefix() in ('/', '?') else 'commands'
        self.field.setAccessibleName('Find on page' if self.scope == 'find' else 'Run a command')
        self._route = _route(self._route_text, self.host.tabbed_browser.widget.currentWidget())
        self._engine.setAccessibleName(self._route[0])
        self._destination.setAccessibleName(self._route[1])
        self._schedule()

    def _filter(self, scope):
        if scope != 'commands':
            MainWindow._zen_aurora_search(self.host.win_id, scope)

    def _show_command(self):
        # Native completion blocks textChanged, then emits show_cmd.
        if self._route_text != self.field.text():
            self._update_route()
            self.field._google_badge.sync()
        self.host._zen_aurora = self
        self.fit()
        self.show()
        self.raise_()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._schedule()

    def _hide_command(self):
        self.host._zen_aurora = None
        self._timer.stop()
        self.hide()
        self._layout_key = None

    def dismiss(self):
        modeman.instance(self.host.win_id).mode_leave()

    def _schedule(self, *_args):
        if not self.isHidden() and not self._timer.isActive():
            self._timer.start(0)

    def eventFilter(self, watched, event):
        if watched is self.field and event.type() == QEvent.Type.KeyPress:
            return self.scope_key(event)
        if watched is self.field and event.type() == QEvent.Type.InputMethod:
            self._prompt.setVisible(self.field.text() == ':' and not event.preeditString())
        if watched is self.host and event.type() == QEvent.Type.Resize:
            self._schedule()
        elif watched is self.results and event.type() == QEvent.Type.Resize and self.results.show_commands:
            self.results.model().column_widths = _command_widths(self.results.width())
        elif watched is self.results and event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            self._schedule()
        return False

    def mouseReleaseEvent(self, event):
        if not self.surface.geometry().contains(event.position().toPoint()):
            self.dismiss()


def _install_google_badge(command):
    old = getattr(command, '_google_badge', None)
    if isinstance(old, GoogleBadge):
        return
    if old is not None:
        # Replace only the decoration, preserving text, focus and native undo.
        command.textChanged.disconnect(old.sync)
        command.cursorPositionChanged.disconnect(old.sync)
        command.selectionChanged.disconnect(old.sync)
        command.removeEventFilter(old)
        old.hide()
        old.deleteLater()
    command._google_badge = GoogleBadge(command)


def _install(window):
    _install_closed_titles(window.tabbed_browser)
    if not hasattr(window, '_zen_commands'):
        _Commands(window)
    else:
        # An active model owns its selection and command history. Never
        # rebuild it just because the composition or palette was reloaded.
        _install_completions(window._completion)
        window._zen_commands.retheme()
    _install_google_badge(window.status.cmd)


def _retheme(window):
    window._zen_commands.retheme()
    window.status.cmd._google_badge.refresh_theme(window._zen_commands.ink)


MainWindow._zen_command_retheme = staticmethod(_retheme)
MainWindow._zen_command_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
