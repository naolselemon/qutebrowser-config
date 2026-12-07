"""Promote a hinted live Glance into a native split, via keyboard and footer."""
import os
from pathlib import Path
import traceback

from workspaces import js, launch, until


def exercise():
    from PyQt6.QtTest import QSignalSpy, QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QLabel, QPushButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        for filename in ('source', 'notes'):
            (root / f'{filename}.html').write_text(
                f'<title>{filename}</title><body style="height:3500px">'
                '<input id="draft"><a style="position:fixed;top:2em;left:2em" href="notes.html">Notes</a>')
        url = QUrl.fromLocalFile(str(root / 'source.html'))
        win = next(iter(objreg.window_registry.values()))
        run = CommandRunner(win.win_id).run
        run('set hints.auto_follow always'); run('set tabs.show always'); run('set messages.timeout 5000')
        win.resize(1000, 600); win.show(); win.activateWindow()
        until(lambda: win.isActiveWindow(), 'Main window not active')

        def key(k, mods=Qt.KeyboardModifier.NoModifier):
            QTest.keyClick(win.windowHandle(), k, mods)

        def glance(source):
            key(Qt.Key.Key_Comma); key(Qt.Key.Key_G)
            page = until(lambda: getattr(win, '_zen_glance', None) and win._zen_glance.page,
                         'Native ,g did not open Glance')
            assert win._zen_glance.source is source
            until(lambda: js(page.tab, 'document.title === "notes" && document.readyState === "complete"'),
                  'Detached preview did not load')
            return page.tab

        def page_state(tab):
            return js(tab, '[document.querySelector("#draft").value, window.scrollY]')

        def set_state(tab, text, y):
            js(tab, f'document.querySelector("#draft").value="{text}";window.scrollTo(0,{y})')
            until(lambda: page_state(tab) == [text, y], 'Page state not initialized')

        for group in ('ordinary', 'folder', 'loose pin'):
            if group == 'loose pin':
                run('open --private about:blank')
                win = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'Private window not created')
                win.activateWindow()
                until(lambda: win.isActiveWindow(), 'Private window not active')
                run = CommandRunner(win.win_id).run
            browser, splits, spaces = win.tabbed_browser, win._zen_splits, win._zen_spaces
            tabs, bar = browser.widget, spaces.bar
            # A real unrelated tab sits beyond the source; nearest-neighbor
            # splitting, or moving the source to the end, would pick the wrong layout.
            source = browser.tabopen(url, background=False)
            until(lambda: js(source, 'document.title === "source"'), 'Source not loaded')
            if group == 'folder':
                run('space-create Atlas/Notes'); run('space-add Atlas/Notes')
            elif group == 'loose pin':
                run('tab-pin')
            neighbor = browser.tabopen(QUrl('about:blank'), background=False)
            if group == 'folder':
                run('space-create Later'); run('space-add Later')
            tabs.setCurrentWidget(source); source.setFocus()
            if group == 'folder':
                run('space-focus Atlas')
            before = list(browser.widgets())
            slot = before.index(source) + 1
            set_state(source, 'source draft', 440)
            preview = glance(source)
            assert preview not in before and tabs.currentWidget() is source
            set_state(preview, 'preview draft', 720)
            source_loads, preview_loads = QSignalSpy(source.load_started), QSignalSpy(preview.load_started)

            if group == 'folder':
                button = next(b for b in win._zen_glance.panel.findChildren(QPushButton)
                              if 'Split right' in b.accessibleName() and 'Alt+Enter' in b.toolTip())
                point = button.mapTo(win, button.rect().center())
                assert win.childAt(point) is button, 'Footer action is clipped or covered'
                QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
            else:
                key(Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)

            def side_by_side():
                focus = QApplication.focusWidget()
                return (win._zen_glance.page is None and tabs.currentWidget() is preview
                        and source.isVisible() and preview.isVisible()
                        and source.geometry().right() < preview.geometry().left()
                        and (focus is preview or (focus is not None and preview.isAncestorOf(focus))))

            until(side_by_side, 'Source and focused preview are not live left/right panes')
            assert list(browser.widgets()) == before[:slot] + [preview] + before[slot:]
            assert splits.partner(source) is preview and splits.partner(neighbor) is None
            assert bar.isTabVisible(tabs.indexOf(preview)) and not bar.isTabVisible(tabs.indexOf(source))
            assert source.data.pinned == preview.data.pinned == (group != 'ordinary')
            assert spaces.name_of(preview) == ('Atlas/Notes' if group == 'folder' else None)
            if group == 'folder':
                assert spaces.focus_root == 'Atlas' and spaces.counts['Atlas/Notes'] == 2
                assert spaces.name_of(neighbor) == 'Later'
            assert page_state(source) == ['source draft', 440] and page_state(preview) == ['preview draft', 720]
            assert len(source_loads) == len(preview_loads) == 0

            if group != 'ordinary':
                continue
            order = list(browser.widgets())
            denied = glance(preview)
            set_state(denied, 'still detached', 130)
            key(Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
            until(lambda: any(label.isVisible() and 'already split' in label.text()
                              for label in win._messageview.findChildren(QLabel)), 'Missing split refusal guidance')
            assert win._zen_glance.page.tab is denied and list(browser.widgets()) == order
            assert tabs.currentWidget() is preview and splits.partner(preview) is source
            assert page_state(denied) == ['still detached', 130]
            key(Qt.Key.Key_Escape)
            until(lambda: win._zen_glance.page is None, 'Esc did not dismiss after denial')
            assert list(browser.widgets()) == order and splits.partner(preview) is source
            kept = glance(preview)
            key(Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
            until(lambda: win._zen_glance.page is None and tabs.currentWidget() is kept, 'Ctrl+Enter lost live tab')
            assert splits.partner(kept) is None and splits.partner(preview) is source

        report.write_text('Live Alt+Enter and footer splits, state, shelf groups, refusal, dismiss and keep passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
