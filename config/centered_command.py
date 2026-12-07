"""Centered, theme-aware deck around qutebrowser's native command and completion UI.

The command and its text stay native, including history, undo and completion.
The Google pill covers only the selector's glyphs and scrolls with that token;
it never changes text margins or introduces a second input. Selecting/editing
part of the selector reveals its text. :config-source upgrades existing panels.
Private Qt/qutebrowser hooks should be rechecked after major upgrades.
"""

import re
from dataclasses import dataclass
from itertools import count

from qutebrowser.api import cmdutils, config as qconfig
from qutebrowser.commands import cmdexc, parser
from qutebrowser.completion import completiondelegate
from qutebrowser.completion.completer import Completer
from qutebrowser.completion.models import completionmodel, listcategory, miscmodels
from qutebrowser.completion.models import util as completion_util
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.mainwindow.statusbar.command import Command
from qutebrowser.misc import objects
from qutebrowser.qt.core import (
    QCoreApplication, QEvent, QModelIndex, QPoint, QPointF, QRect, QRectF,
    QSize, Qt, QTimer, QUrl,
)
from qutebrowser.qt.gui import (
    QColor, QFont, QFontMetrics, QIcon, QMouseEvent, QPainter, QPainterPath, QPen,
    QRegion, QTextLayout, QTextOption,
)
from qutebrowser.qt.widgets import (
    QFrame, QHBoxLayout, QLabel, QSizePolicy, QStackedWidget, QStyle,
    QStyleOptionFrame, QVBoxLayout,
)
from qutebrowser.utils import objreg, qtutils, urlutils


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
_INSET = 10
_RESULT_GAP = 8
_FOOTER_HEIGHT = 37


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


def _clipped_face(rect, cut, corner):
    left, top, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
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
    return face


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


def _deck_set_model(view, model):
    view.setUniformRowHeights(not hasattr(model, '_zen_tab_results'))
    view._zen_set_model_original(model)
    _span_categories(view, model)


def _install_deck_style(view):
    if not hasattr(view, '_zen_set_model_original'):
        view._zen_set_model_original = view.set_model
    view.set_model = _deck_set_model.__get__(view)
    if hasattr(view, '_zen_trail_click'):
        view.doubleClicked.disconnect(view._zen_trail_click)
    view._zen_trail_click = _accept_trail_click.__get__(view)
    view.doubleClicked.connect(view._zen_trail_click)
    delegate = view.itemDelegate()
    if not isinstance(delegate, _DeckCompletionDelegate):
        view._delegate = _DeckCompletionDelegate(view)
        view.setItemDelegate(view._delegate)
        delegate.deleteLater()
    _span_categories(view, view.model())


def _draw_trail_branch(painter, rect, data, panel, child_below):
    """Draw a continuous fork without putting decoration in the page title."""
    x, y = rect.left() + 25, rect.center().y()
    step = min(16, max(6, rect.width() // 30))
    top, bottom = rect.top(), rect.bottom() + 1
    painter.setPen(QPen(panel._outline, 1.25))
    for arm in data.branch[::3]:
        if arm == '│':
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        elif arm in '├└':
            painter.drawLine(QPointF(x, top), QPointF(x, bottom if arm == '├' else y))
            painter.drawLine(QPointF(x, y), QPointF(x + step, y))
        x += step
    if child_below:
        painter.drawLine(QPointF(x, y), QPointF(x, bottom))
    accent = QColor(MainWindow._zen_theme_palette['accent'])
    current = data.badges == ('Current',)
    painter.setPen(QPen(accent if current else panel._category_text, 1.25))
    painter.setBrush(accent if current else panel._surface)
    painter.drawEllipse(QPointF(x, y), 3.8, 3.8)
    return x + 13


def _draw_tab_result(painter, rect, data, panel, font, *, child_below=False):
    palette = MainWindow._zen_theme_palette
    foreground = QColor(palette['foreground'])
    soft = QColor(foreground)
    soft.setAlphaF(.76)
    x, y = rect.left(), rect.center().y()
    if getattr(data, 'branch', None) is not None:
        left = _draw_trail_branch(painter, rect, data, panel, child_below)
    else:
        tile = QRectF(x + 19, y - 15, 30, 30)
        ring = QPen(soft if data.sleeping else panel._outline, 1.2)
        if data.sleeping:
            ring.setDashPattern([1, 2.4])
            ring.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(ring)
        painter.setBrush(panel._surface)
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
        painter.setPen(QPen(panel._outline))
        painter.setBrush(panel._selected if badge == 'PIN' else panel._surface)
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


def _draw_completion_selection(view, painter, cell):
    panel = view.parentWidget()
    painter.fillRect(cell, panel._surface)
    rect = QRectF(1.5, cell.y() + 1.5, view.viewport().width() - 3, cell.height() - 3)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(panel._outline))
    painter.setBrush(panel._selected)
    painter.drawPath(_clipped_face(rect, 9, 4))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(panel._accent)
    painter.drawRoundedRect(QRectF(7, rect.center().y() - 4, 2, 8), 1, 1)



class _DeckCompletionDelegate(completiondelegate.CompletionItemDelegate):
    """Draw one continuous selected face across the native result columns."""

    def sizeHint(self, option, index):
        if index.parent().isValid() and hasattr(index.model(), '_zen_tab_results'):
            return QSize(0, max(45, option.fontMetrics.height() + 24))
        size = super().sizeHint(option, index)
        size.setHeight(size.height() + 4)
        return size

    def paint(self, painter, option, index):
        if not index.parent().isValid():
            if index.column() == 0:
                self._draw_category(painter, option, index.data())
            return
        data = getattr(index.model(), '_zen_tab_results', None)
        if data is None:
            super().paint(painter, option, index)
            return
        if index.column() != 0:
            return
        view = self.parent()
        panel = view.parentWidget()
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        if option.state & QStyle.StateFlag.State_Selected:
            _draw_completion_selection(view, painter, option.rect)
        else:
            painter.fillRect(option.rect, panel._surface)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = data[index.data()]
        child_below = False
        if getattr(row, 'branch', None) is not None:
            following = data.get(index.siblingAtRow(index.row() + 1).data())
            child_below = following is not None and len(following.branch) > len(row.branch)
        _draw_tab_result(painter, option.rect, row, panel, option.font, child_below=child_below)
        painter.restore()

    def _draw_category(self, painter, option, title):
        view = self.parent()
        panel = view.parentWidget()
        rect = option.rect
        left = rect.left() + 15
        right = min(rect.right(), view.viewport().width() - 1) - 13
        if right <= left:
            return
        painter.save()
        painter.fillRect(rect, panel._surface)
        font = QFont(option.font)
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        label = metrics.elidedText(title, Qt.TextElideMode.ElideRight, right - left)
        painter.setPen(panel._category_text)
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(QRect(left, rect.top(), right - left, rect.height()), int(flags), label)
        rule_start = left + metrics.horizontalAdvance(label) + 10
        if rule_start < right:
            painter.fillRect(QRect(rule_start, rect.center().y(), right - rule_start, 1),
                             panel._category_rule)
        painter.restore()

    def _draw_background(self):
        if not self._opt.state & QStyle.StateFlag.State_Selected:
            super()._draw_background()
            return
        view = self.parent()
        painter = self._painter
        cell = self._opt.rect
        painter.save()
        painter.setClipRect(cell, Qt.ClipOperation.IntersectClip)
        _draw_completion_selection(view, painter, cell)
        painter.restore()

    def _draw_text(self, index):
        original = QRect(self._opt.rect)
        if index.column() == 0 and original.width() > 42:
            self._opt.rect = original.adjusted(11, 0, 0, 0)
        try:
            super()._draw_text(index)
        finally:
            self._opt.rect = original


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


def _input_background():
    palette = MainWindow._zen_theme_palette
    return qtutils.interpolate_color(QColor(palette['background']),
                                     QColor(palette['lighter_background']), 63).name()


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
        self.refresh_theme()

    def refresh_theme(self):
        self._background = _input_background()
        self._pill_background = qconfig.get('colors.completion.item.selected.bg')
        self._pill_foreground = qconfig.get('colors.completion.item.selected.fg').name()
        self._selection_background = qconfig.get('colors.completion.item.selected.bg')
        self._selection_foreground = qconfig.get('colors.completion.item.selected.fg').name()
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
        super().__init__(panel._input_row)
        self._panel = panel
        self._command = panel._command
        self._tabs = panel._window.tabbed_browser.widget
        self.setObjectName('command-deck-find')
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFont(panel._engine.font())
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        panel._input_row.layout().addWidget(self, 0, Qt.AlignmentFlag.AlignVCenter)
        panel._window.tabbed_browser.cur_search_match_changed.connect(self._refresh)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh_theme()

    def refresh_theme(self):
        palette = MainWindow._zen_theme_palette
        self.setStyleSheet(f'''
            QLabel#command-deck-find {{
                background: {palette['selection']}; color: {palette['foreground']};
                border: 1px solid {palette['muted']};
                border-left: 2px solid {palette['accent']};
                border-radius: 5px; padding: 4px 9px;
            }}
        ''')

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
        self.sync(self._panel.width())

    def _config_changed(self, setting):
        if setting == 'search.incremental':
            self._refresh()

    def dispatch(self):
        dispatcher = self._panel._window._command_dispatcher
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


def _install_find_lens(panel):
    command = panel._command
    if not hasattr(command, '_zen_find_lens'):
        command._zen_find_lens = _FindLens(panel)
    panel._update_chips = CenteredCommandBar._update_chips.__get__(panel)
    panel._update_chips(panel.width())


class _CommandFooter(QFrame):
    def __init__(self, panel):
        super().__init__(panel)
        self.setObjectName('command-deck-footer')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedHeight(_FOOTER_HEIGHT)
        self._mode = QLabel('COMMAND', self)
        self._mode.setAccessibleName('Command mode')
        font = QFont(panel._command.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        self._mode.setFont(font)
        row = QHBoxLayout(self)
        row.setContentsMargins(13, 0, 13, 0)
        row.setSpacing(12)
        row.addWidget(self._mode)
        row.addStretch(1)
        self._hints = []
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0)
        font.setWeight(QFont.Weight.Normal)
        for key, action in (('Tab', 'Select'), ('Enter', 'Run'), ('Esc', 'Close')):
            group = QFrame(self)
            layout = QHBoxLayout(group)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(5)
            cap = QLabel(key, group)
            cap.setObjectName('command-deck-key')
            hint = QLabel(action, group)
            hint.setObjectName('command-deck-key-action')
            for label in (cap, hint):
                label.setFont(font)
                layout.addWidget(label)
            self._hints.append(group)
            row.addWidget(group, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def refresh_theme(self, palette, base):
        self.setStyleSheet(f'''
            QFrame#command-deck-footer {{
                background: {base}; border-top: 1px solid {palette['muted']};
                border-bottom-left-radius: 8px; border-bottom-right-radius: 8px;
            }}
            QLabel#command-deck-key {{
                color: {palette['foreground']}; background: {palette['background']};
                border: 1px solid {palette['muted']}; border-radius: 4px;
                padding: 2px 5px;
            }}
            QLabel#command-deck-key-action {{ color: {palette['foreground']}; }}
        ''')
        tone = palette['foreground'] if palette['mode'] == 'light' else palette['accent']
        self._mode.setStyleSheet(f'color: {tone}')
        self._accent = QColor(palette['accent'])

    def fit(self, width, has_results):
        row = self.layout()
        margins = row.contentsMargins()
        free = width - margins.left() - margins.right() - self._mode.sizeHint().width()
        # Always give the exit hint first claim on a narrow footer.
        for index in (2, 1, 0):
            group = self._hints[index]
            needed = group.sizeHint().width() + row.spacing()
            shown = (index != 0 or has_results) and free >= needed
            group.setVisible(shown)
            if shown:
                free -= needed

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QPen(self._accent))
        left = self.layout().contentsMargins().left()
        painter.drawLine(left, 0, left + self._mode.sizeHint().width(), 0)
        painter.end()


def _attach_command_footer(panel):
    if not hasattr(panel, '_footer'):
        panel._footer = _CommandFooter(panel)
    # Reuse the native editor and completion on config-source.
    panel._timer.timeout.disconnect(panel._reposition)
    panel._reposition = CenteredCommandBar._reposition.__get__(panel)
    panel._timer.timeout.connect(panel._reposition)


class CenteredCommandBar(QFrame):
    def __init__(self, window, previous=None):
        super().__init__(window)
        self.setObjectName('centered-command-panel')
        self._window = window
        self._command = window.status.cmd
        self._completion = window._completion
        self._active = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._reposition)
        self.hide()

        tabs = window.tabbed_browser.widget
        self._page_area = tabs.findChild(
            QStackedWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
        completion_visible = not self._completion.isHidden()
        active = previous is not None and previous._active
        if active:
            cursor = self._command.cursorPosition()
            selection_start = self._command.selectionStart()
            selection_end = self._command.selectionEnd()
        if previous is None:
            # Remove the native widgets from the statusbar and edge overlay.
            self._command.show_cmd.disconnect(window.status._show_cmd_widget)
            window.status._stack.removeWidget(self._command)
            window.status._stack.setCurrentWidget(window.status.txt)
            window._overlays[:] = [entry for entry in window._overlays
                                   if entry[0] is not self._completion]
            if self._completion.receivers(self._completion.update_geometry):
                self._completion.update_geometry.disconnect()
        else:
            previous._timer.stop()
            self._command.show_cmd.disconnect(previous._show_command)
            self._command.hide_cmd.disconnect(previous._hide_command)
            self._completion.update_geometry.disconnect(previous._schedule)
            self._completion.removeEventFilter(previous)
            window.removeEventFilter(previous)
            window.tabbed_browser.current_tab_changed.disconnect(previous._schedule)

        self._input_row = QFrame(self)
        self._input_row.setObjectName('command-deck-input')
        self._marker = QFrame(self._input_row)
        self._marker.setObjectName('command-deck-marker')
        self._marker.setFixedSize(2, 17)
        self._engine = self._chip('command-deck-engine')
        self._destination = self._chip('command-deck-destination')
        self._footer = _CommandFooter(self)
        self._route = ('', '')
        self._route_text = ''
        command_font = self._command.font()
        if command_font.pointSizeF() > 0:
            command_font.setPointSizeF(command_font.pointSizeF() + 2)
        else:
            command_font.setPixelSize(command_font.pixelSize() + 2)
        self._command.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        row = QHBoxLayout(self._input_row)
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(7)
        row.addWidget(self._marker, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._command, 1)
        row.addWidget(self._engine, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._destination, 0, Qt.AlignmentFlag.AlignVCenter)
        self._command.setFont(command_font)
        self._command.show()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(_INSET, _INSET, _INSET, _INSET)
        layout.setSpacing(_RESULT_GAP)
        layout.addWidget(self._input_row)
        layout.addWidget(self._completion)
        _install_deck_style(self._completion)
        self._completion.setVisible(previous is not None and completion_visible)
        self._native_set_pattern = self._completion.set_pattern
        self._completion.set_pattern = self._set_completion_pattern

        self._command.show_cmd.connect(self._show_command)
        self._command.hide_cmd.connect(self._hide_command)
        self._command.textChanged.connect(self._update_route)
        self._completion.update_geometry.connect(self._schedule)
        self._completion.installEventFilter(self)
        self._page_area.installEventFilter(self)
        window.tabbed_browser.current_tab_changed.connect(self._update_route)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh_theme()
        self._update_route()
        if previous is not None:
            previous.hide()
            previous.setParent(None)
            previous.deleteLater()
            if active:
                self._show_command()
                # Reparenting/focusing the same native editor can deselect text.
                if selection_start < 0:
                    self._command.setCursorPosition(cursor)
                else:
                    anchor = selection_end if cursor == selection_start else selection_start
                    self._command.setSelection(anchor, cursor - anchor)

    def _chip(self, name):
        label = QLabel(self._input_row)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        font = QFont(self._command.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        label.setFont(font)
        label.hide()
        return label

    def _set_completion_pattern(self, pattern):
        self._native_set_pattern(pattern)
        model = self._completion.model()
        if model is not None:
            labels = getattr(model, '_zen_picker_labels', None)
            if labels is not None:
                empty = model.count() == 0
                name, no_entries, no_matches = labels
                label = no_matches if pattern.strip() else no_entries
                model._categories[0].name = label if empty else name
                if (getattr(model, '_zen_trail_picker', False)
                        or (empty and runtime_config.val.completion.show == 'always')):
                    self._completion.show()
                self._completion.viewport().update()
            root = QModelIndex()
            for row in range(model.rowCount()):
                category = model.index(row, 0)
                empty = model.rowCount(category) == 0 and not model.canFetchMore(category)
                self._completion.setRowHidden(row, root, empty and labels is None)
        self._schedule()

    def refresh_theme(self):
        palette = MainWindow._zen_theme_palette
        base, fg = _input_background(), palette['foreground']
        self._surface = QColor(palette['lighter_background'])
        self._category_text = QColor(fg)
        self._category_rule = QColor(fg)
        self._category_rule.setAlphaF(.23)
        self._selected = QColor(palette['selection'])
        self._accent = QColor(palette['accent'])
        self._outline = QColor(self._accent)
        self._outline.setAlphaF(.52)
        selected_fg = qconfig.get('colors.completion.item.selected.fg').name()
        self._input_row.setStyleSheet(f'''
            QFrame#command-deck-input {{
                background: {base}; border: 1px solid {palette['muted']};
                border-radius: 7px;
            }}
            QFrame#command-deck-marker {{
                background: {palette['accent']}; border: none; border-radius: 1px;
            }}
            QLabel#command-deck-engine, QLabel#command-deck-destination {{
                border: 1px solid {palette['muted']}; border-radius: 5px;
                background: {palette['lighter_background']}; color: {fg};
                padding: 3px 7px;
            }}
            QLabel#command-deck-engine {{
                background: {palette['selection']};
            }}
        ''')
        self._command.setStyleSheet(f'''
            QLineEdit {{
                background: {base}; color: {fg}; border: none; padding: 0 4px;
                selection-background-color: {palette['selection']};
                selection-color: {selected_fg};
            }}
        ''')
        self._footer.refresh_theme(palette, base)
        self.update()
        self._completion.viewport().update()
        self._schedule()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self._outline))
        painter.setBrush(self._surface)
        painter.drawPath(_clipped_face(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 13, 9))
        painter.end()

    def _config_changed(self, setting):
        if setting in ('aliases', 'url.auto_search', 'url.searchengines',
                       'url.open_base_url', 'tabs.pinned.frozen'):
            self._update_route()

    def _update_route(self, *_args):
        tab = self._window.tabbed_browser.widget.currentWidget()
        self._route_text = self._command.text()
        self._schedule()
        self._route = _route(self._route_text, tab)
        engine, destination = self._route
        self._engine.setAccessibleName(engine)
        self._destination.setAccessibleName(destination)
        self._update_chips(self.width())

    def _update_chips(self, width):
        lens = getattr(self._command, '_zen_find_lens', None)
        if lens is not None and lens.sync(width):
            self._engine.hide()
            self._destination.hide()
            return
        for label, text in zip((self._engine, self._destination), self._route):
            short = _SHORT_CHIPS.get(text, text) if width < 420 else text
            short = label.fontMetrics().elidedText(
                short, Qt.TextElideMode.ElideRight, min(132, width // 4))
            if label.text() != short:
                label.setText(short)
            label.setVisible(bool(short) and width >= 235)

    def _show_command(self):
        # Native completion deliberately blocks textChanged, then emits show_cmd.
        if self._route_text != self._command.text():
            self._update_route()
            badge = getattr(self._command, '_google_badge', None)
            if badge is not None:
                badge.sync()
        self._active = True
        self._reposition()
        self.show()
        self.raise_()
        self._command.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._schedule()

    def _hide_command(self):
        self._active = False
        self._timer.stop()
        self.hide()

    def _schedule(self, *_args):
        if self._active and not self._timer.isActive():
            self._timer.start(0)

    def eventFilter(self, watched, event):
        if (watched is getattr(self, '_page_area', None) and event.type() in
                (QEvent.Type.Resize, QEvent.Type.Move)):
            self._schedule()
        elif (watched is getattr(self, '_completion', None) and event.type() in
              (QEvent.Type.Show, QEvent.Type.Hide)):
            self._schedule()
        return super().eventFilter(watched, event)

    def _reposition(self):
        if not self._active:
            return
        anchor = self._page_area
        origin = anchor.mapTo(self._window, QPoint())
        width = min(760, max(1, anchor.width() - 28))
        row_height = max(49, self._command.fontMetrics().height() + 22)
        head_height = row_height + 2 * _INSET
        # Only the head sets the anchor. Results and the footer grow beneath it.
        top = max(0, min(anchor.height() * 38 // 100 - head_height // 2,
                         anchor.height() - head_height))
        available = max(0, anchor.height() - top - head_height)
        footer_height = (_FOOTER_HEIGHT if self._command.prefix() == ':'
                         and width >= 96 and available >= _FOOTER_HEIGHT else 0)
        self._footer.setVisible(bool(footer_height))
        self._input_row.setFixedHeight(row_height)
        completion_height = 0
        if not self._completion.isHidden():
            available = max(0, available - footer_height - _RESULT_GAP - 10)
            completion_height = min(self._completion.sizeHint().height(), available)
        self._completion.setFixedHeight(completion_height)
        self.layout().setSpacing(_RESULT_GAP if completion_height else 0)
        self.layout().setContentsMargins(_INSET, _INSET, _INSET, _INSET + footer_height)
        height = head_height + footer_height + (completion_height + _RESULT_GAP if completion_height else 0)
        if footer_height:
            model = self._completion.model()
            self._footer.fit(width - 2, bool(completion_height and model is not None and model.count()))
            self._footer.setGeometry(1, height - footer_height - 1, width - 2, footer_height)
        self._update_chips(width)
        self.setGeometry(origin.x() + (anchor.width() - width) // 2, origin.y() + top,
                         width, height)
        self.raise_()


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
    apply_scheme = getattr(MainWindow, '_zen_theme_apply_scheme', None)
    if apply_scheme is not None:
        apply_scheme()
    for name in ('_zen_chrome_install', '_zen_hover_install', '_zen_status_install', '_zen_web_install',
                 '_pinned_tabs_install', '_zen_trails_install', '_zen_spaces_install',
                 '_zen_sound_install', '_zen_splits_install', '_zen_download_install', '_zen_reload_install'):
        install = getattr(MainWindow, name, None)
        if install is not None:
            install(window)
    _install_closed_titles(window.tabbed_browser)
    _install_google_badge(window.status.cmd)
    panel = window.findChild(QFrame, 'centered-command-panel')
    if panel is not None and hasattr(panel, '_input_row'):
        # Existing widgets retain their search and native editing connections.
        _attach_command_footer(panel)
        panel.refresh_theme = CenteredCommandBar.refresh_theme.__get__(panel)
        _install_deck_style(window._completion)
        _install_find_lens(panel)
        window._completion.set_pattern = CenteredCommandBar._set_completion_pattern.__get__(panel)
        if panel._active and window.status.cmd.text().startswith((':tab-select ', ':recently-closed ', ':trail ', ':tab-split ')):
            completer = window._completion.findChild(Completer)
            completer._last_before_cursor = None
            completer._timer.start(0)
        _retheme(window)
        return
    panel = CenteredCommandBar(window, panel)
    _install_find_lens(panel)
    completer = window._completion.findChild(Completer)
    completer._last_before_cursor = None
    if panel._active:
        # The regular scheduler ignores unchanged text/caret on config-source.
        completer._timer.start(0)


def _retheme(window):
    window.findChild(QFrame, 'centered-command-panel').refresh_theme()
    window.status.cmd._google_badge.refresh_theme()
    window.status.cmd._zen_find_lens.refresh_theme()


MainWindow._zen_command_retheme = staticmethod(_retheme)


# Config loads before QApplication exists. This one initialization hook covers
# future windows; existing windows are handled below when :config-source runs.
_original_init = getattr(MainWindow._init_completion, '_centered_original',
                         MainWindow._init_completion)


def _init_completion(window):
    _original_init(window)
    _install(window)


_init_completion._centered_original = _original_init
MainWindow._init_completion = _init_completion
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
