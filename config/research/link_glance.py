"""Link Glance: hint a destination, then dismiss or adopt its live web tab."""

from qutebrowser.api import cmdutils
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEvent, QObject, Qt
from qutebrowser.qt.widgets import QApplication
from qutebrowser.utils import message, objreg, usertypes


class _Glance(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.browser = window.tabbed_browser
        self.manager = modeman.instance(window.win_id)
        self.source = self.panel = self.page = None
        self.browser.current_tab_changed.connect(self._switched)
        self.browser.shutting_down.connect(self.cancel)
        # Native hint selection already resolves the element and leaves hint
        # mode before dispatch. Keep its QUrl as data; never interpolate a
        # page-controlled URL into a qutebrowser command or clipboard.
        hints = self.manager.hintmanager
        actions = hints._actions
        self._native_run = actions.run_cmd
        self._hint_token = object()
        actions.run_cmd = self._hint_action
        self._native_hint_text = hints._get_text
        hints._get_text = self._hint_text

    def _hint_text(self):
        context = self.manager.hintmanager._context
        if context is not None and context.args and context.args[0] is self._hint_token:
            return 'Glance at a link…'
        return self._native_hint_text()

    def hint(self):
        from qutebrowser.browser.hints import Target
        if self.page is not None:
            self.dismiss()
        self.manager.hintmanager.start('links', Target.run, self._hint_token)

    def _hint_action(self, url, context):
        if not context.args or context.args[0] is not self._hint_token:
            return self._native_run(url, context)
        if context.tab is not self.browser.widget.currentWidget() or context.tab.pending_removal:
            return
        if not url.isValid() or url.userInfo() or not (
            (url.scheme() in ('https', 'http') and url.host()) or
            (url.isLocalFile() and context.tab.url().isLocalFile() and not url.host())
        ):
            from qutebrowser.browser.hints import HintingError
            raise HintingError('Glance opens web links, or local files linked from a local page.')
        self.open(context.tab, url)

    def open(self, source, url):
        panel = self.window._zen_glance_panel(self.window, self.dismiss, self.keep, self.split)
        page = self.window._zen_glance_page(self.window, source, panel)
        self.source, self.panel, self.page = source, panel, page
        panel.mount(page.tab)
        source.shutting_down.connect(self.cancel)
        source.url_changed.connect(self.cancel)
        source.load_started.connect(self.cancel)
        page.tab.window_close_requested.connect(self.dismiss)
        self._native_key = self.manager.handle_event
        self.manager.handle_event = self._preview_key
        self.manager.entered.connect(self._mode_entered)
        panel.show()
        panel.raise_()
        try:
            page.open(url)
        except ValueError as exc:
            from qutebrowser.browser.hints import HintingError
            self.dismiss()
            raise HintingError(str(exc)) from exc
        page.tab.setFocus()

    def _preview_key(self, event):
        # qute normally routes even j/d/x to the *selected rail tab*, not the
        # focused web view. Let Qt deliver typing, arrows, and PageDown to
        # the preview instead. Native dialogs retain their normal key parser.
        focus = QApplication.focusWidget()
        if self.manager.mode in (usertypes.KeyMode.prompt, usertypes.KeyMode.yesno):
            return self._native_key(event)
        key = event.key()
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        action = None
        if key == Qt.Key.Key_Escape and mods == Qt.KeyboardModifier.NoModifier:
            action = self.dismiss
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if mods == Qt.KeyboardModifier.ControlModifier:
                action = self.keep
            elif mods == Qt.KeyboardModifier.AltModifier:
                action = self.split
        if action is not None:
            if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
                action()
            event.accept()
            return True
        if focus is self.panel or (focus is not None and self.panel.isAncestorOf(focus)):
            return False
        return self._native_key(event)

    def _mode_entered(self, mode, _win_id):
        if mode in (usertypes.KeyMode.command, usertypes.KeyMode.hint):
            self.cancel()

    def _switched(self, tab):
        if self.page is not None and tab is not self.source:
            self.cancel()

    def _release(self, *, focus_stack=True):
        source, panel, page = self.source, self.panel, self.page
        self.source = self.panel = self.page = None
        self.manager.handle_event = self._native_key
        self.manager.entered.disconnect(self._mode_entered)
        page.tab.window_close_requested.disconnect(self.dismiss)
        source.shutting_down.disconnect(self.cancel)
        source.url_changed.disconnect(self.cancel)
        source.load_started.disconnect(self.cancel)
        if focus_stack:
            # Hiding a focused WebEngine view makes Qt tab forward. That can
            # focus a source input and scroll it into view, or switch split
            # panes. Park focus until dismiss/keep/split sets its destination.
            focus = QApplication.focusWidget()
            if focus is panel or (focus is not None and panel.isAncestorOf(focus)):
                panel.parentWidget().setFocus(Qt.FocusReason.OtherFocusReason)
        panel.unmount()
        panel.hide()
        panel.deleteLater()
        return source, page

    def cancel(self, *_):
        if self.page is not None:
            _, page = self._release(focus_stack=False)
            page.discard()

    def dismiss(self):
        if self.page is None:
            return
        source, page = self._release()
        page.discard()
        if not source.pending_removal and source is self.browser.widget.currentWidget():
            if self.manager.mode == usertypes.KeyMode.insert:
                self.manager.leave(usertypes.KeyMode.insert, 'Glance dismissed')
            source.setFocus()

    def keep(self):
        if self.page is None:
            return
        _, page = self._release()
        page.promote().setFocus()

    def split(self):
        if self.page is None:
            return
        if self.window._zen_splits.partner(self.source) is not None:
            message.warning('Source is already split. Dismiss Glance and use :split-separate first, '
                            'or keep the preview as a tab with Ctrl+Enter.')
            return
        source, page = self._release()
        page.promote(split_source=source).setFocus()

    def detach(self):
        self.dismiss()
        hints = self.manager.hintmanager
        context = hints._context
        if context is not None and context.args and context.args[0] is self._hint_token:
            if self.manager.mode == usertypes.KeyMode.hint:
                self.manager.leave(usertypes.KeyMode.hint, 'Glance reconfigured')
            else:
                hints._cleanup()
        hints._actions.run_cmd = self._native_run
        hints._get_text = self._native_hint_text
        self.browser.current_tab_changed.disconnect(self._switched)
        self.browser.shutting_down.disconnect(self.cancel)
        self.deleteLater()


for _window in tuple(objreg.window_registry.values()):
    _old = getattr(_window, '_zen_glance', None)
    if _old is not None:
        _old.detach()
        _window._zen_glance = None


objects.commands.pop('glance', None)


@cmdutils.register(name='glance', modes=[usertypes.KeyMode.normal])
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def glance(win_id):
    """Preview a link. Esc dismisses; Ctrl+Enter keeps a tab; Alt+Enter splits right."""
    window = objreg.window_registry[win_id]
    if getattr(window, '_zen_glance', None) is None:
        window._zen_glance = _Glance(window)
    window._zen_glance.hint()


def _retheme(window):
    glance = getattr(window, '_zen_glance', None)
    if glance is not None and glance.panel is not None:
        glance.panel.refresh_theme()


MainWindow._zen_glance_retheme = staticmethod(_retheme)
