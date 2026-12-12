"""Exercise direct row editing, page crossing and session restore via native Qt events."""

import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QIcon
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser, spaces = window.tabbed_browser, window._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(window.win_id).run
        run('set tabs.show always')
        run('set tabs.favicons.show always')
        window.resize(1050, 720)
        window.show()
        window.activateWindow()
        current = tabs.currentWidget()
        names = 'ABCDEFGH'
        logos = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos'
        sites = ('github.com', 'google.com', 'penpot.app', 'atlassian.net', 'discord.com', 'slack.com',
                 'drive.google.com', 'wikipedia.org')
        for i, name in enumerate(names):
            page = root / f'{name}.html'
            page.write_text(f'<title>{name}</title>')
            browser.tabopen(QUrl.fromLocalFile(str(page)), background=True, idx=i).set_pinned(True)
        until(lambda: all(tabs.page_title(i) == name for i, name in enumerate(names)), 'Pin titles out of order')
        run('space-create Development')
        run('space-create Reading list')
        for i, site in enumerate(sites):
            bar.setTabIcon(i, QIcon(str(logos / (site + '.png'))))
        pins = dict(zip(names, browser.widgets()))
        guide = bar._zen_rail_drop_guide
        left, handle = Qt.MouseButton.LeftButton, window.windowHandle()

        def rect(name):
            return bar._zen_rail_rect(tabs.indexOf(pins[name]))

        def expect(rows, rail=bar):
            widget = rail._zen_spaces.tabs
            previous = -1
            i = 0
            for row in rows.split():
                first = rail._zen_rail_rect(i)
                assert first.top() > previous and first.left() == 12, (rows, i, first)
                for name in row:
                    cell = rail._zen_rail_rect(i)
                    assert widget.page_title(i) == name and cell.top() == first.top(), (rows, i, cell)
                    assert cell.width() == first.width() and rail._zen_rail_index(cell.center()) == i
                    i += 1
                assert cell.right() == rail.width() - 13
                previous = first.bottom()
            assert tabs.currentWidget() is current and i == len(names)

        def gap(name):
            cell = rect(name)
            return QPoint(cell.center().x(), cell.bottom() + 4)

        def beside(name, after=False):
            cell = rect(name)
            return QPoint(cell.right() - 8 if after else cell.left() + 8, cell.center().y())

        def start(name, target):
            QTest.mousePress(handle, left, pos=bar.mapTo(window, rect(name).center()))
            QTest.mouseMove(handle, pos=bar.mapTo(window, target))

        def release(target):
            QTest.mouseRelease(handle, left, pos=bar.mapTo(window, target))

        def drag(name, target, *, horizontal=False, cancel=False):
            start(name, target)
            until(lambda: guide.isVisible() and (guide.width() > guide.height()) == horizontal, 'Wrong slot preview')
            if cancel:
                QTest.keyClick(handle, Qt.Key.Key_Escape)
            release(target)
            assert not guide.isVisible()

        expect('ABC DEF GH')
        drag('C', gap('C'), horizontal=True, cancel=True)
        expect('ABC DEF GH')
        assert not spaces.undo_filing()
        # Creating a row can leave the entire native order unchanged.
        drag('C', gap('C'), horizontal=True)
        expect('AB C DEF GH')
        run('space-undo')
        expect('ABC DEF GH')
        drag('C', gap('C'), horizontal=True)
        drag('A', beside('C'))
        expect('B AC DEF GH')
        if capture := os.environ.get('QUTE_LAYOUT_CAPTURE'):
            assert bar.grab().save(capture)
        manager = sessions.session_manager
        manager.save('rows', only_window=window.win_id)
        run('space-undo')
        expect('AB C DEF GH')
        windows = set(objreg.window_registry)
        manager.load('rows', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - windows).pop()]
        other = restored._zen_spaces.bar
        until(lambda: other.isVisible() and other.width() == 220, 'Restored sidebar missing')
        expect('B AC DEF GH', other)
        restored.close()
        window.activateWindow()
        drag('C', beside('B', after=True))
        expect('ABC DEF GH')
        drag('H', beside('D'))  # Overflow must keep H with D and preserve all eight tabs.
        expect('ABC HDE FG')
        run('space-undo')
        expect('ABC DEF GH')
        drag('A', gap('H'), horizontal=True)
        expect('BC DEF GH A')
        run('space-undo')
        expect('ABC DEF GH')
        drag('A', QPoint(80, 6), horizontal=True)
        expect('A BC DEF GH')
        run('pin-rows auto')
        assert not spaces.undo_filing(), 'Undo would overwrite a newer row layout'
        expect('ABC DEF GH')

        # Drag through the real paging strip, without selecting the carried tab.
        run('pin-rows 1 1 1 1 1 1 1 1')
        window.resize(1050, 360)
        arrow = until(lambda: next((b for b in bar.findChildren(QToolButton) if b.isVisible()
                                    and b.accessibleName() == 'Next loose pin page'), None), 'No next page')
        until(lambda: not rect('A').isEmpty() and rect('H').isEmpty(), 'No initial page')
        start('A', arrow.mapTo(bar, arrow.rect().center()))
        until(lambda: rect('A').isEmpty(), 'Holding a pin on the arrow did not change page')
        dest = next(name for name in names if not rect(name).isEmpty())
        target = beside(dest, after=True)
        QTest.mouseMove(handle, pos=bar.mapTo(window, target))
        release(target)
        assert tabs.indexOf(pins['A']) == tabs.indexOf(pins[dest]) + 1
        assert not rect('A').isEmpty() and rect('A').top() == rect(dest).top()
        run('space-undo')
        window.resize(1050, 720)
        until(lambda: not rect('A').isEmpty() and not rect('H').isEmpty(), 'Pager did not retract')
        expect('A B C D E F G H')
        report.write_text('Pointer row breaks, joining, balanced overflow, preview, cancellation, undo, paging and native restore passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
    launch(__file__, __doc__)
