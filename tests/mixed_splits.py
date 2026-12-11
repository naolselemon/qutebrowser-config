"""Exercise mixed pinned/ordinary splits in one disposable offline qutebrowser."""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QSignalSpy, QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QWidget
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    try:
        win = next(iter(objreg.window_registry.values()))
        win.resize(1000, 600); win.show(); win.activateWindow()
        until(win.isActiveWindow, 'Browser not active')
        browser = win.tabbed_browser
        tabs, spaces = browser.widget, win._zen_spaces
        run = CommandRunner(win.win_id).run
        folder = 'Research/Manuals'
        run('space-create ' + folder)
        blank = tabs.currentWidget()  # Session startup selects the existing blank tab.

        def page(name):
            file = root / (name + '.html')
            file.write_text(f'<title>{name}</title><input>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(file)), background=False, idx=tabs.count())
            until(lambda: tabs.page_title(tabs.indexOf(tab)) == name, 'Not loaded: ' + name)
            return tab

        loose = page('loose'); run('tab-pin')
        other_pin = page('other-loose'); run('tab-pin')
        filed = page('filed'); run('space-add ' + folder)
        ordinary = page('ordinary')
        run('space-toggle Research')

        def select(tab):
            tabs.setCurrentWidget(tab); tab.setFocus()

        def split_with(tab):
            run(f'tab-split {tabs.indexOf(tab) + 1}')

        def order():
            return list(browser.widgets())

        def panes(widget, left, right, active):
            def visible():
                a, b = left.geometry(), right.geometry()
                area = left.parentWidget().contentsRect()
                return (widget.currentWidget() is active and left.isVisible() and right.isVisible()
                        and a.left() == area.left() and b.right() == area.right()
                        and 0 < b.left() - a.right() < 20 and min(a.width(), b.width()) > 50
                        and a.top() == b.top() and a.bottom() == b.bottom() == area.bottom())
            until(visible, 'Wrong active pane or page rectangles')

        def focused(tab):
            def owns_focus():
                focus = QApplication.focusWidget()
                return focus is tab or (focus is not None and tab.isAncestorOf(focus))
            until(owns_focus, 'Keyboard focus did not follow native selection')

        def solo(widget, tab):
            until(lambda: widget.currentWidget() is tab and tab.isVisible()
                  and tab.geometry() == tab.parentWidget().contentsRect(), 'Survivor did not fill page area')

        def membership():
            assert spaces.is_folded('Research') and spaces.name_of(filed) == folder
            assert spaces.name_of(loose) is None and loose.data.pinned and filed.data.pinned
            assert not ordinary.data.pinned and spaces.name_of(ordinary) is None

        # The ordinary candidates ahead of the last loose pin must not take
        # precedence over its same-group neighbor behind it.
        last, first = sorted((loose, other_pin), key=tabs.indexOf, reverse=True)
        select(last); run('tab-split')
        panes(tabs, last, first, last); run('split-separate')
        native = order()
        assert all(abs(native.index(pin) - native.index(ordinary)) > 1 for pin in (loose, filed))
        moves = QSignalSpy(tabs.tab_bar().tabMoved)
        loads = [QSignalSpy(t.load_started) for t in (loose, ordinary, filed)]

        select(loose); split_with(ordinary)
        panes(tabs, loose, ordinary, loose); focused(loose)
        membership(); assert order() == native
        # Insert *between* the pages and let pending native ordering/layout
        # callbacks run before checking the new slot, not just the final order.
        slot = tabs.indexOf(ordinary)
        extra = browser.tabopen(QUrl('about:blank'), background=True, idx=slot)
        QApplication.processEvents()
        panes(tabs, loose, ordinary, loose)
        assert not extra.isVisible() and order() == native[:slot] + [extra] + native[slot:]
        browser.close_tab(extra)
        until(lambda: extra not in browser.widgets(), 'Background tab did not close')
        assert order() == native

        divider = next(w for w in loose.parentWidget().findChildren(QWidget)
                       if w.isVisible() and w.accessibleName() == 'Split divider')
        grab = QPoint((loose.geometry().right() + ordinary.geometry().left()) // 2, divider.height() // 2)
        end = grab + QPoint(80, 0)
        QTest.mousePress(divider, Qt.MouseButton.LeftButton, pos=grab)
        QTest.mouseMove(divider, end); QTest.mouseRelease(divider, Qt.MouseButton.LeftButton, pos=end)
        ratio = loose.width() / (loose.width() + ordinary.width())
        assert ratio > 0.55
        left_active = win._zen_splits.snapshot(native)
        run('split-focus'); panes(tabs, loose, ordinary, ordinary); focused(ordinary)
        right_active = win._zen_splits.snapshot(native)
        assert left_active != right_active and order() == native
        membership()

        manager = sessions.session_manager
        manager.save('mixed', only_window=win.win_id)
        previous = set(objreg.window_registry)
        manager.load('mixed', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - previous).pop()]
        rtabs = restored.tabbed_browser.widget
        restored_tabs = list(restored.tabbed_browser.widgets())
        assert len(restored_tabs) == len(native)
        # Restored sleeping pages expose their saved title in the real tab bar.
        for index, (old, new) in enumerate(zip(native, restored_tabs)):
            if old is blank:
                assert rtabs.currentWidget() is new
            else:
                assert rtabs.page_title(index) == tabs.page_title(index)
            assert new.data.pinned == old.data.pinned
            assert restored._zen_spaces.name_of(new) == spaces.name_of(old)
        assert restored._zen_splits.snapshot(restored_tabs) == right_active
        l2, r2 = (restored_tabs[native.index(t)] for t in (loose, ordinary))
        rtabs.setCurrentWidget(r2)
        panes(rtabs, l2, r2, r2)
        assert abs(l2.width() / (l2.width() + r2.width()) - ratio) < 0.005
        CommandRunner(restored.win_id).run('split-separate')
        solo(rtabs, r2); assert not l2.isVisible() and list(restored.tabbed_browser.widgets()) == restored_tabs
        restored.close(); win.activateWindow(); until(win.isActiveWindow, 'Original window not active')

        run('split-separate'); solo(tabs, ordinary)
        assert not loose.isVisible() and order() == native
        membership()

        # In the reverse direction the target is hidden inside a folded ancestor.
        select(ordinary); split_with(filed); panes(tabs, ordinary, filed, ordinary)
        run('split-focus'); panes(tabs, ordinary, filed, filed); focused(filed)
        membership(); assert order() == native
        run('split-separate'); solo(tabs, filed)
        assert not ordinary.isVisible() and order() == native
        membership()
        assert not len(moves) and all(not len(spy) for spy in loads), 'Mixed split moved or reloaded a tab'

        # The only pin in this folder has no same-group candidate. The default
        # must fall back to the first ordinary neighbor, not a cross-folder pin.
        fallback = next(t for t in native[native.index(filed) + 1:] if not t.data.pinned)
        run('tab-split'); panes(tabs, filed, fallback, filed)
        run('split-focus'); panes(tabs, filed, fallback, fallback); focused(fallback)
        run('tab-close'); solo(tabs, filed)
        assert order() == [t for t in native if t is not fallback]
        assert filed.data.pinned and spaces.name_of(filed) == folder and spaces.is_folded('Research')
        (root / 'report').write_text('Mixed split placement, focus, resize, session restore and lifecycle passed.\nPASS\n')
    except BaseException:
        (root / 'report').write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
