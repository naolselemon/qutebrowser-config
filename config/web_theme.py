"""Scoped, reversible website colors; sourced before centered_command.py.

No global user stylesheet setting or site preferences are changed. Each tab owns
one ApplicationWorld script and two native navigation connections. The parent
lifecycle calls MainWindow._zen_web_install for future windows. ,s is bound to
zen-toggle-web by config.py; the session toggle survives config-source.
Known sites retain native colors when their system mode conflicts with the palette;
selection/focus still sync, and scheme changes re-evaluate without reloading pages.
"""

import json
from pathlib import Path

from qutebrowser.api import cmdutils, config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QObject
from qutebrowser.qt.gui import QColor
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript
from qutebrowser.utils import message, objreg


_DIRECTORY = Path(__file__).resolve().parent
_CSS = (_DIRECTORY / 'website.css').read_text(encoding='utf-8')
_JS = (_DIRECTORY / 'website.js').read_text(encoding='utf-8')
_SCRIPT_NAME = 'zen-scoped-website-theme'
_WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld
_STATE = getattr(MainWindow, '_zen_web_state', {'enabled': True})
MainWindow._zen_web_state = _STATE


def _source():
    palette = MainWindow._zen_theme_palette
    settings = {
        'bg': 'colors.webpage.bg',
        'panel': 'colors.completion.odd.bg',
        'selected': 'colors.completion.item.selected.bg',
        'selected-fg': 'colors.completion.item.selected.fg',
        'border': 'colors.completion.category.border.bottom',
        'fg': 'colors.statusbar.normal.fg',
        'muted': 'colors.tabs.odd.fg',
        'link': 'colors.completion.category.fg',
    }
    tokens = {name: QColor(qconfig.get(setting)).name() for name, setting in settings.items()}
    tokens.update({name: palette[name] for name in
                   ('red', 'yellow', 'green', 'cyan', 'blue', 'magenta')})
    tokens['scheme'] = palette['mode']
    variables = ';'.join('--zen-' + name + ':' + value for name, value in tokens.items())
    css = 'html[data-zen-web]{' + variables + '}\n' + _CSS
    return _JS + '\n' + 'globalThis.__zenWebsiteTheme.configure(' + json.dumps(
        {'enabled': _STATE['enabled'], 'css': css, 'scheme': palette['mode']}, ensure_ascii=True
    ) + ');'


class WebThemeTab(QObject):
    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.source = ''
        tab.url_changed.connect(self.apply)
        tab.load_finished.connect(self.apply)
        self.refresh()

    def refresh(self):
        self.source = _source()
        scripts = self.tab._widget.page().scripts()
        for previous in scripts.find(_SCRIPT_NAME):
            scripts.remove(previous)
        script = QWebEngineScript()
        script.setName(_SCRIPT_NAME)
        script.setWorldId(_WORLD)
        # The DOM observer waits for the root, then styles before the first paint.
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        # Embedded media, editors and cross-origin frames keep their own colors.
        script.setRunsOnSubFrames(False)
        script.setSourceCode(self.source)
        scripts.insert(script)
        self.apply()

    def apply(self, *_args):
        page = self.tab._widget.page()
        if not page.url().isEmpty() and page.lifecycleState() != QWebEnginePage.LifecycleState.Discarded:
            self.tab.run_js_async(self.source, world=int(_WORLD.value))

    def detach(self):
        self.tab.url_changed.disconnect(self.apply)
        self.tab.load_finished.disconnect(self.apply)
        self.deleteLater()


class WebThemeWindow(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.browser = window.tabbed_browser
        self.browser.new_tab.connect(self.install_tab)
        for tab in self.browser.widgets():
            self.install_tab(tab)

    def install_tab(self, tab, _index=None):
        previous = getattr(tab, '_zen_web_theme', None)
        if previous is not None:
            previous.detach()
        tab._zen_web_theme = WebThemeTab(tab)

    def detach(self):
        self.browser.new_tab.disconnect(self.install_tab)
        self.deleteLater()


def _install(window):
    previous = getattr(window, '_zen_web_theme', None)
    if previous is not None:
        previous.detach()
    window._zen_web_theme = WebThemeWindow(window)


objects.commands.pop('zen-toggle-web', None)


@cmdutils.register(name='zen-toggle-web')
def zen_toggle_web():
    """Toggle the website overlay in every window without reloading pages."""
    _STATE['enabled'] = not _STATE['enabled']
    for window in tuple(objreg.window_registry.values()):
        for tab in window.tabbed_browser.widgets():
            helper = getattr(tab, '_zen_web_theme', None)
            if helper is not None:
                helper.refresh()
    message.info('Website theme: ' + ('custom' if _STATE['enabled'] else 'original'))


def _retheme(window):
    for tab in window.tabbed_browser.widgets():
        tab._zen_web_theme.refresh()


MainWindow._zen_web_retheme = staticmethod(_retheme)
# No QApplication-dependent objects are constructed during initial config load.
MainWindow._zen_web_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
