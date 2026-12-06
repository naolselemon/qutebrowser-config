"""Load the bundled palette and optional Omarchy colors without resetting UI."""
import os
import re
from pathlib import Path
import tomllib

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import Qt
from qutebrowser.qt.widgets import QApplication
from qutebrowser.utils import objreg

def _load_palette():
    with Path(__file__).with_name('palette.toml').open('rb') as file:
        palette = tomllib.load(file)
    state = Path(os.environ.get('XDG_STATE_HOME', ''))
    if not state.is_absolute():
        state = Path.home() / '.local' / 'state'
    theme = state / 'omarchy' / 'current' / 'theme' / 'colors.toml'
    try:
        with theme.open('rb') as file:
            override = tomllib.load(file)
    except (OSError, ValueError):
        return palette
    for key in palette.keys() & override.keys():
        value = override[key]
        if key == 'mode':
            if value in ('light', 'dark'):
                palette[key] = value
        elif isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value):
            palette[key] = value
    return palette


_palette = _load_palette()
MainWindow._zen_theme_palette = _palette


def _mix(first, second, amount):
    return '#' + ''.join(f'{round(int(first[i:i + 2], 16) * (1 - amount) + int(second[i:i + 2], 16) * amount):02x}' for i in (1, 3, 5))


_zen_bg = _palette['background']
_zen_panel = _palette['lighter_background']
_zen_selected = _palette['selection']
_zen_border = _palette['muted']
_zen_fg = _palette['foreground']
_zen_muted = _mix(_zen_fg, _zen_bg, 0.2)
_zen_accent = _palette['accent']
_zen_chrome = '#d7' + _zen_bg[1:]
_zen_error = _palette['red']
_zen_warning = _palette['yellow']
_zen_success = _palette['green']

# The native canvas matches the theme before document CSS can paint.
c.colors.webpage.bg = _zen_bg
c.colors.tabs.bar.bg = _zen_chrome
c.colors.tabs.odd.bg = 'transparent'
c.colors.tabs.even.bg = 'transparent'
c.colors.tabs.odd.fg = _zen_muted
c.colors.tabs.even.fg = _zen_muted
c.colors.tabs.selected.odd.bg = _zen_selected
c.colors.tabs.selected.even.bg = _zen_selected
c.colors.tabs.selected.odd.fg = _zen_fg
c.colors.tabs.selected.even.fg = _zen_fg
c.colors.tabs.pinned.odd.bg = 'transparent'
c.colors.tabs.pinned.even.bg = 'transparent'
c.colors.tabs.pinned.odd.fg = _zen_fg
c.colors.tabs.pinned.even.fg = _zen_fg
c.colors.tabs.pinned.selected.odd.bg = _zen_selected
c.colors.tabs.pinned.selected.even.bg = _zen_selected
c.colors.tabs.pinned.selected.odd.fg = _zen_fg
c.colors.tabs.pinned.selected.even.fg = _zen_fg
c.colors.tabs.indicator.start = _zen_muted
c.colors.tabs.indicator.stop = _zen_accent
c.colors.tabs.indicator.error = _zen_error

# Compact hostnames retain native warning colors; Ctrl-l reveals the full URL.
c.colors.statusbar.normal.bg = _zen_chrome
c.colors.statusbar.normal.fg = _zen_fg
c.colors.statusbar.command.bg = _zen_chrome
c.colors.statusbar.command.fg = _zen_fg
c.colors.statusbar.insert.bg = _zen_chrome
c.colors.statusbar.insert.fg = _zen_success
c.colors.statusbar.passthrough.bg = _zen_chrome
c.colors.statusbar.passthrough.fg = _zen_warning
c.colors.statusbar.caret.bg = _zen_chrome
c.colors.statusbar.caret.fg = _zen_warning
c.colors.statusbar.caret.selection.bg = '#dd' + _zen_selected[1:]
c.colors.statusbar.caret.selection.fg = _zen_fg
c.colors.statusbar.private.bg = '#dd' + _zen_panel[1:]
c.colors.statusbar.private.fg = _zen_fg
c.colors.statusbar.command.private.bg = '#dd' + _zen_panel[1:]
c.colors.statusbar.command.private.fg = _zen_fg
c.colors.statusbar.progress.bg = _zen_accent
c.colors.statusbar.url.fg = _zen_fg
c.colors.statusbar.url.hover.fg = _zen_fg
c.colors.statusbar.url.success.http.fg = _zen_muted
c.colors.statusbar.url.success.https.fg = _zen_accent
c.colors.statusbar.url.warn.fg = _zen_warning
c.colors.statusbar.url.error.fg = _zen_error

# A single completion surface; the deck delegate draws the category rules.
c.colors.completion.fg = [_zen_fg, _zen_muted, _zen_muted]
c.colors.completion.odd.bg = _zen_panel
c.colors.completion.even.bg = _zen_panel
c.colors.completion.category.bg = _zen_panel
c.colors.completion.category.fg = _zen_fg
c.colors.completion.category.border.top = _zen_panel
c.colors.completion.category.border.bottom = _zen_panel
c.colors.completion.item.selected.bg = _zen_selected
c.colors.completion.item.selected.fg = _zen_fg
c.colors.completion.item.selected.border.top = _zen_border
c.colors.completion.item.selected.border.bottom = _zen_border
c.colors.completion.match.fg = _zen_accent
c.colors.completion.item.selected.match.fg = _zen_fg
c.colors.completion.scrollbar.bg = _zen_panel
c.colors.completion.scrollbar.fg = _zen_muted
c.colors.contextmenu.menu.bg = _zen_panel
c.colors.contextmenu.menu.fg = _zen_fg
c.colors.contextmenu.selected.bg = _zen_selected
c.colors.contextmenu.selected.fg = _zen_fg
c.colors.contextmenu.disabled.bg = _zen_panel
c.colors.contextmenu.disabled.fg = _zen_muted
c.colors.tooltip.bg = _zen_panel
c.colors.tooltip.fg = _zen_fg
c.colors.prompts.bg = _zen_panel
c.colors.prompts.fg = _zen_fg
c.colors.prompts.border = '1px solid ' + _zen_border
c.colors.prompts.selected.bg = _zen_selected
c.colors.prompts.selected.fg = _zen_fg

# Keyboard hints, downloads and notifications remain legible on dark pages.
c.colors.hints.bg = _zen_accent
c.colors.hints.fg = _zen_bg
c.colors.hints.match.fg = _zen_panel
c.hints.border = '1px solid ' + _zen_muted
c.colors.keyhint.bg = _zen_panel
c.colors.keyhint.fg = _zen_fg
c.colors.keyhint.suffix.fg = _zen_accent
c.colors.downloads.bar.bg = _zen_bg
c.colors.downloads.start.bg = _zen_selected
c.colors.downloads.start.fg = _zen_fg
c.colors.downloads.stop.bg = _zen_selected
c.colors.downloads.stop.fg = _zen_success
c.colors.downloads.error.bg = _zen_panel
c.colors.downloads.error.fg = _zen_error
c.colors.messages.info.bg = _zen_panel
c.colors.messages.info.fg = _zen_fg
c.colors.messages.info.border = _zen_border
c.colors.messages.warning.bg = _zen_panel
c.colors.messages.warning.fg = _zen_warning
c.colors.messages.warning.border = _zen_warning
c.colors.messages.error.bg = _zen_panel
c.colors.messages.error.fg = _zen_error
c.colors.messages.error.border = _zen_error


def _apply_scheme():
    app = QApplication.instance()
    if app is not None:
        scheme = Qt.ColorScheme.Dark if _palette['mode'] == 'dark' else Qt.ColorScheme.Light
        app.styleHints().setColorScheme(scheme)


MainWindow._zen_theme_apply_scheme = staticmethod(_apply_scheme)
_apply_scheme()
for _window in tuple(objreg.window_registry.values()):
    for _name in ('_zen_chrome_retheme', '_zen_status_retheme',
                  '_zen_command_retheme', '_zen_web_retheme', '_zen_toast_retheme',
                  '_zen_download_retheme', '_zen_glance_retheme', '_zen_spaces_retheme',
                  '_zen_splits_retheme', '_zen_batch_retheme'):
        _refresh = getattr(MainWindow, _name, None)
        if _refresh is not None:
            _refresh(_window)
