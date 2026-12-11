"""Exercise compact-sidebar pointer behavior in a disposable, offline qutebrowser.

Run: python tests/hover_sidebar.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import js, launch, rail_text, source_file, until


def exercise():
    from time import monotonic
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as runtime
    from qutebrowser.qt.core import QEvent, QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QCursor
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        w.resize(900, 650)
        w.show()
        w.activateWindow()
        handle = w.windowHandle()
        b = w.tabbed_browser
        tabs, bar = b.widget, b.widget.tab_bar()
        run = CommandRunner(w.win_id).run
        left = Qt.MouseButton.LeftButton
        delay = 500
        run(f'set tabs.show_switching_delay {delay}')

        def settings():
            return runtime.val.tabs.show, runtime.val.statusbar.show

        def move(pos):
            # QWindow-targeted QTest events alone do not move the offscreen
            # platform cursor, which Qt consults for Leave and layout changes.
            QCursor.setPos(handle.mapToGlobal(pos))
            QTest.mouseMove(handle, pos)

        def leave_at(pos):
            # Offscreen has no compositor border. Deliver the same positionless
            # native Leave a compositor sends, using its independent cursor.
            QCursor.setPos(handle.mapToGlobal(pos))
            QApplication.sendEvent(handle, QEvent(QEvent.Type.Leave))

        def center():
            return w.rect().center()

        def edge(side):
            return QPoint(0 if side == 'left' else w.width() - 1, center().y())

        def approach(side):
            move(center())
            move(edge(side))

        def stays(visible, ms, why):
            # Do not miss a reopening which the native switching timer hides again.
            end = monotonic() + ms / 1000
            while True:
                assert bar.isVisible() == visible, why
                if monotonic() >= end:
                    break
                QTest.qWait(15)

        def exposed():
            return tabs.rect().intersected(bar.geometry()).width() if bar.isVisible() else 0

        def fully_open():
            return exposed() == bar.width() and bar.width() > 0

        def reveal(side='left'):
            approach(side)
            until(fully_open, f'Rail did not finish opening on the {side}')

        def hidden(why):
            until(lambda: not bar.isVisible(), why, timeout=1.0)

        def tile(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def snapshot(tab):
            return (tab.mapTo(w, QPoint()), tab.size(),
                    js(tab, '[innerWidth, innerHeight, window.railResizeCount]'))

        def watch(tab):
            js(tab, '''if (window.railResizeCount === undefined) {
                window.railResizeCount = 0;
                addEventListener('resize', () => ++window.railResizeCount);
            }''')
            return snapshot(tab)

        def pick(tab, point):
            pos = bar.mapTo(w, point)
            move(pos)
            QTest.mousePress(handle, left, pos=pos)
            assert bar.isVisible(), 'Press dismissed the rail before release'
            QTest.mouseRelease(handle, left, pos=pos)
            until(lambda: tabs.currentWidget() is tab, 'Release selected the wrong page')
            hidden('Tab selection did not dismiss the rail')
            stays(False, delay + 100, 'Stationary pointer reopened the dismissed rail')

        def toggle():
            QTest.keyClick(handle, Qt.Key.Key_Comma)
            QTest.keyClick(handle, Qt.Key.Key_Z)

        assert settings() == ('switching', 'in-mode')
        assert tabs.count() == 1
        for mode in ('multiple', 'never'):
            run('set tabs.show ' + mode)
            approach('left')
            stays(False, 160, f'Hover overrode tabs.show={mode}')
        move(center())
        run('set tabs.show switching')

        # Two distinct native tabs on a single painted pinned row, plus a folder.
        blank = QUrl('about:blank')
        pin1 = tabs.currentWidget()
        run('tab-pin')
        pin2 = b.tabopen(blank, background=False)
        run('tab-pin')
        filed = b.tabopen(blank, background=False)
        run('space-create Notes')
        run('space-add Notes')
        (root / 'site' / 'read.html').write_text('''<!doctype html><title>Edge test</title>
            <p id="note" tabindex="-1">Keep this selection</p>
            <button id="full" style="position:fixed;inset:40vh 10vw;width:80vw;height:20vh"
                    onclick="document.documentElement.requestFullscreen().catch(e => this.textContent = e.name)">Fullscreen</button>''')
        article = b.tabopen(QUrl(os.environ['QUTE_TEST_ORIGIN'] + '/read.html'), background=False)
        until(lambda: js(article, '!!document.getElementById("note")'), 'Local page did not load')
        js(article, 'note.focus(); getSelection().selectAllChildren(note)')
        state = '[document.activeElement.id, getSelection().toString()]'
        assert js(article, state) == ['note', 'Keep this selection']
        until(lambda: not bar.isVisible() and not w.status.isVisible(), 'Not in compact layout')
        full_page = watch(article)
        focus = QApplication.focusWidget()
        motion = w._zen_desktop_animations()
        motion._set(True)  # Exercise both preferences only in this disposable process.
        approach('left')
        move(center())
        stays(False, 160, 'Glancing past the edge opened the rail')
        landing = QPoint(100, center().y())  # Inside the open rail, away from the edge.
        move(landing)
        stays(False, 120, 'The whole closed rail became a hot zone')
        started = monotonic()
        approach('left')
        move(landing)  # Cross the activation strip before either timer or first frame.
        until(lambda: 0 < exposed() < bar.width() // 2, 'Rail snapped open instead of sliding')
        assert snapshot(article) == full_page
        until(fully_open, 'Rail retreated as the pointer moved ahead of it')
        reveal_ms = round((monotonic() - started) * 1000)
        stays(True, 450, 'Opening into the resting pointer scheduled a late hide')
        move(edge('left'))
        leave_at(QPoint(-5, center().y()))
        stays(True, 450, 'Crossing onto the outer left border hid the rail')
        leave_at(QPoint(center().x(), -12))
        hidden('Leaving through the top retained the left rail')
        approach('left')
        leave_at(QPoint(-5, center().y()))  # Cross outward before the reveal delay expires.
        until(fully_open, 'Passing through the left edge cancelled the reveal')
        stays(True, 450, 'The rail disappeared with the cursor parked at its border')
        move(center())
        QTest.qWait(55)
        assert fully_open(), 'Briefly crossing the boundary snapped the rail shut'
        move(edge('left'))
        stays(True, 600, 'Brief pointer exit scheduled a stale dismissal')
        move(center())
        until(lambda: bar.width() // 4 < exposed() < bar.width() * 3 // 4,
              'Leaving did not produce intermediate closing frames')
        before = exposed()
        move(edge('left'))
        assert 0 < exposed() < bar.width() and abs(exposed() - before) < bar.width() // 4, \
            'Re-entering a closing rail jumped to an endpoint'
        until(fully_open, 'Closing glide did not reverse')
        move(bar.mapTo(w, tile(article).center()))
        stays(True, delay + 100, 'Hover expired while over the rail')
        here = bar.mapTo(w, tile(article).center())
        for marked in (True, False):
            QTest.mouseClick(handle, left, Qt.KeyboardModifier.ControlModifier, here)
            batch = getattr(bar, '_zen_batch', None)
            assert bool(batch and batch.is_marked(article)) == marked
            stays(True, delay + 100, 'Marking the current tab dismissed the hover rail')
        assert snapshot(article) == full_page, 'Left hover changed the focused viewport'
        assert tabs.currentWidget() is article and QApplication.focusWidget() is focus
        assert js(article, state) == ['note', 'Keep this selection']
        assert not w.status.isVisible() and settings() == ('switching', 'in-mode')
        move(center())
        hidden('Rail did not dismiss on crossing back to the page')
        assert snapshot(article) == full_page, 'Hiding the left rail changed the viewport'

        # Turning motion off during travel lands immediately, and subsequent
        # peeks retain intent/exit timing without any sliding frames.
        approach('left')
        until(lambda: 0 < exposed() < bar.width(), 'Second glide did not start')
        motion._set(False)
        assert fully_open() and snapshot(article) == full_page
        move(center())
        hidden('Static rail never closed')
        approach('left')
        until(bar.isVisible, 'Static hover never opened')
        assert fully_open(), 'Reduced motion still slid the rail'
        move(center())
        hidden('Reduced-motion rail did not dismiss')
        motion._set(True)

        # A page drag reaching the edge must not open a sidebar under the button.
        origin = QPoint(center().x(), w.height() * 3 // 4)
        QTest.mousePress(handle, left, pos=origin)
        move(edge('left'))
        stays(False, 160, 'Page drag was intercepted at the edge')
        QTest.mouseRelease(handle, left, pos=edge('left'))

        reveal()
        folder = bar.mapTo(w, dict(rail_text(bar, body=True))['Notes'])
        for folded in (True, False):
            move(folder)
            QTest.mouseClick(handle, left, pos=folder)
            until(lambda: tile(filed).isEmpty() == folded, 'Folder click did not toggle rows')
            assert tabs.currentWidget() is article and bar.isVisible(), 'Folder toggle dismissed or selected'

        # Click the current row at the *window edge*, where dismissal could
        # otherwise expose the hot zone under the still-stationary pointer.
        row = tile(article)
        pick(article, QPoint(row.left(), row.center().y()))
        reveal()
        first, second = sorted((pin1, pin2), key=tabs.indexOf)
        assert tile(second).left() > tile(first).right() and tile(first).top() == tile(second).top()
        src = bar.mapTo(w, tile(second).center())
        dst = bar.mapTo(w, QPoint(tile(first).left() + tile(first).width() // 4, tile(first).center().y()))
        move(src)
        QTest.mousePress(handle, left, pos=src)
        move(dst)
        QTest.mouseRelease(handle, left, pos=dst)
        until(lambda: tabs.indexOf(second) < tabs.indexOf(first), 'Sidebar stole the pinned tile drag')
        assert tabs.currentWidget() is article and bar.isVisible(), 'Drag became a tab selection'
        pick(first, tile(first).center())  # second column, not the native first tile behind it

        move(center())
        QTest.keyClick(handle, Qt.Key.Key_PageDown, Qt.KeyboardModifier.ControlModifier)
        until(lambda: tabs.currentWidget() is not first and bar.isVisible(), 'Keyboard switch lost native reveal')
        until(fully_open, 'Keyboard-revealed rail did not glide into place')
        move(bar.mapTo(w, bar.rect().center()))
        stays(True, delay + 100, 'Switch timer hid the rail under the hovering pointer')
        move(center())
        hidden('Leaving a keyboard-revealed, hovered rail did not dismiss it')
        QTest.keyClick(handle, Qt.Key.Key_PageUp, Qt.KeyboardModifier.ControlModifier)
        until(lambda: tabs.currentWidget() is first and bar.isVisible(), 'Keyboard switch lost native reveal')
        until(lambda: not bar.isVisible(), 'Native keyboard reveal never timed out')

        run('set tabs.position right')
        approach('left')
        stays(False, 160, 'Left edge revealed a right sidebar')
        reveal('right')
        toggle()
        until(lambda: settings() == ('always', 'always') and w.status.isVisible(), ',z did not expand chrome')
        stack = tabs.currentWidget().parentWidget()
        assert stack.width() < tabs.width() and stack.geometry().right() <= bar.geometry().left(), \
            'Always-open right rail did not reserve space beside the page'
        move(center())
        stays(True, delay + 100, 'Leaving an always-visible rail hid it')
        QTest.mouseClick(handle, left, pos=bar.mapTo(w, tile(article).center()))
        assert tabs.currentWidget() is article and bar.isVisible() and w.status.isVisible()
        move(center())
        toggle()
        until(lambda: settings() == ('switching', 'in-mode') and not bar.isVisible() and not w.status.isVisible(),
              'Second ,z did not restore compact chrome')
        reveal('right')
        move(center())
        hidden('Right rail did not dismiss')
        reveal('right')
        QTest.keyClick(handle, Qt.Key.Key_PageUp, Qt.KeyboardModifier.ControlModifier)
        until(lambda: tabs.currentWidget() is not article, 'Keyboard pick over the rail did not switch')
        hidden('Keyboard pick left a hovered sidebar open')
        move(center())
        tabs.setCurrentWidget(article)
        until(lambda: not bar.isVisible(), 'Keyboard switch timer failed to close the rail')

        # Compare each destination to its own visible, fully loaded baseline,
        # not the preceding tab. A transient resize still increments its JS
        # counter even if a later layout restores the original dimensions.
        mate = b.tabopen(article.url(), background=False, idx=tabs.indexOf(article) + 1)
        until(lambda: js(mate, '!!document.getElementById("note")'), 'Second page did not load')
        until(lambda: not bar.isVisible(), 'Second page did not settle')
        mate_view = watch(mate)
        tabs.setCurrentWidget(article)
        until(lambda: not bar.isVisible(), 'Original page did not settle')
        article_view = watch(article)
        for side, key, page, view in (
                ('left', Qt.Key.Key_PageDown, mate, mate_view),
                ('right', Qt.Key.Key_PageUp, article, article_view)):
            run('set tabs.position ' + side)
            QTest.keyClick(handle, key, Qt.KeyboardModifier.ControlModifier)
            until(lambda: tabs.currentWidget() is page and bar.isVisible(), 'Missing keyboard rail')
            assert snapshot(page) == view, f'{side} keyboard reveal resized the page'
            until(lambda: not bar.isVisible(), 'Keyboard rail did not time out')
            assert snapshot(page) == view, f'{side} keyboard hide resized the page'

        # Both real WebEngine views remain interactive siblings in the native
        # stack. A rail on either side must hit above the corresponding page.
        run(f'tab-split {tabs.indexOf(mate) + 1}')
        until(lambda: article.isVisible() and mate.isVisible() and
              js(article, 'innerWidth') < article_view[2][0] and
              js(mate, 'innerWidth') < mate_view[2][0] and not bar.isVisible(),
              'Split viewports did not settle')
        for page, view in ((article, article_view), (mate, mate_view)):
            until(lambda: js(page, 'window.railResizeCount') > view[2][2],
                  'Browser did not report the real resize into split view')
        split = (snapshot(article), snapshot(mate))
        # Reinstall on an existing split window, without resetting user options.
        run(source_file(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/hover_sidebar.py'))
        for side, under in (('left', article), ('right', mate)):
            run('set tabs.position ' + side)
            reveal(side)
            pos = bar.mapTo(w, tile(article).center())
            assert under.rect().contains(under.mapFrom(w, pos)), f'{side} rail did not overlap split'
            hit = w.childAt(pos)
            assert hit is bar or bar.isAncestorOf(hit), f'{side} split covered the rail hit target'
            assert (snapshot(article), snapshot(mate)) == split, f'{side} peek resized split pages'
            pick(article, tile(article).center())
            assert (snapshot(article), snapshot(mate)) == split, f'{side} dismissal resized split pages'
        # Resize the actual window with the right rail open. The split and
        # WebEngine viewports must grow, not acquire a rail-width reservation.
        reveal('right')
        old_size = w.size()
        w.resize(w.width() + 80, w.height())
        for page, view in zip((article, mate), split):
            until(lambda: js(page, 'innerWidth') > view[2][0] and
                  js(page, 'window.railResizeCount') > view[2][2],
                  'Split viewport did not grow with the window')
        resized = (snapshot(article), snapshot(mate))
        assert bar.isVisible() and bar.geometry().right() == tabs.rect().right()
        move(center())
        hidden('Resized right rail did not dismiss')
        assert (snapshot(article), snapshot(mate)) == resized, 'Dismissal resized the enlarged split'
        w.resize(old_size)
        run('split-separate')
        move(center())
        until(lambda: not bar.isVisible() and js(article, 'innerWidth') == article_view[2][0],
              'Separating did not restore the single viewport')
        # Request *webpage* fullscreen through a real user gesture, not F11.
        run('set content.fullscreen.window true')
        run('set content.fullscreen.overlay_timeout 0')
        # Activate the actual page button with a trusted key after the split.
        js(article, 'document.getElementById("full").focus()')
        run('fake-key <Space>')
        until(lambda: js(article, '!!document.fullscreenElement'), 'Fullscreen button did not activate')
        approach('right')
        stays(False, delay + 100, 'Edge revealed the rail over fullscreen content')
        report.write_text(f'Edge to fully open: {reveal_ms} ms. Inward crossing and outer border hold passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():  # qutebrowser :config-source context
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
