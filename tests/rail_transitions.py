"""Measure moving favicon pixels on the real, disposable offline sidebar.

Run: python tests/rail_transitions.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QAbstractAnimation, QPoint, QRect, Qt, QTimer
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QPixmap
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(win.win_id).run
        run('set tabs.show always')
        run('set tabs.favicons.show always')
        win.resize(1080, 720)
        win.show()
        win.activateWindow()
        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, idx=tabs.count()) for _ in range(7)]
        for page in pages[:5]:
            page.set_pinned(True)
        spaces.restore([{'name': 'Work', 'tabs': [3, 4]}], pages)
        pin, closing, survivor = pages[0], pages[5], pages[6]
        tabs.setCurrentWidget(pages[-1])
        handle = win.windowHandle()
        QTest.mouseMove(handle, pos=QPoint(500, 200))
        until(lambda: bar.isVisible() and bar.width() == 220 and not spaces._layout_timer.isActive()
              and bar.rect().contains(bar._zen_rail_rect(7)), 'Fixture did not fit the compact sidebar')
        pref = win._zen_desktop_animations()
        pref._set(True)  # Process-local; leave desktop settings untouched.
        layer = bar._zen_transitions
        motion = layer._motion
        marks = {}
        for i, tab in enumerate(pages):
            color = QColor(239, 37 + i * 17, 169)
            icon = QPixmap(20, 20)
            icon.fill(color)
            bar.setTabIcon(tabs.indexOf(tab), QIcon(icon))
            marks[tab] = bytes(color.getRgb()) * 3

        def live_rect(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def mark(tab, *, native=False):
            # Window grabs include the transition. Grabbing only the bar must
            # always yield the final, independently clickable native layout.
            frame = bar.grab() if native else win.grab(QRect(bar.mapTo(win, QPoint()), bar.size()))
            image = frame.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            data = image.constBits().asstring(image.sizeInBytes())
            ink, stride = marks[tab], image.bytesPerLine()
            first, last = data.find(ink), data.rfind(ink)
            assert first >= 0, 'Favicon disappeared during movement'
            y = (first // stride + last // stride) // 2
            row = data[y * stride:(y + 1) * stride]
            x = (row.find(ink) // 4 + row.rfind(ink) // 4 + 2) // 2
            assert row.find(ink) >= 0 and (row.rfind(ink) - row.find(ink)) // 4 <= 20, 'Duplicate or stretched icon'
            return QPoint(x, y)

        def moving(tab, change, axis=QPoint.y):
            first = axis(mark(tab))
            change()
            until(lambda: motion.state() == QAbstractAnimation.State.Running, 'Rail did not start moving')
            # Two deterministic frames, independent of WebEngine load or refresh rate.
            motion.pause()
            end = axis(mark(tab, native=True))
            via = []
            for time in (motion.duration() // 8, motion.duration() // 3):
                motion.setCurrentTime(time)
                via.append(axis(mark(tab)))
                assert axis(mark(tab, native=True)) == end, 'Animation changed the real row'
            a, b = via
            assert first < a < b < end or first > a > b > end, ('No translation', first, via, end)

        def finish(tab):
            motion.resume()
            until(layer.isHidden, 'Transition did not settle')
            assert mark(tab) == mark(tab, native=True)

        moving(survivor, lambda: run('space-toggle Work'))
        finish(survivor)
        moving(survivor, lambda: run('space-toggle Work'))
        # A click at the *new* position must immediately settle the visible rail
        # and reach the real tab, not the image still passing over it.
        hit = bar.mapTo(win, live_rect(survivor).center())
        QTest.mouseClick(handle, Qt.MouseButton.LeftButton, pos=hit)
        assert tabs.currentWidget() is survivor and layer.isHidden()

        def drop():
            start = bar.mapTo(win, live_rect(pin).center())
            cell = live_rect(pages[2])
            end = bar.mapTo(win, QPoint(cell.right() - 8, cell.center().y()))
            QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(handle, pos=end)
            QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=end)

        moving(pin, drop, QPoint.x)
        finish(pin)
        moving(pin, lambda: run('space-undo'), QPoint.x)
        finish(pin)
        moving(pin, lambda: run('pin-rows 1 2'), QPoint.x)
        finish(pin)
        moving(survivor, lambda: browser.close_tab(closing))
        pref._set(False)
        assert layer.isHidden() and mark(survivor) == mark(survivor, native=True)

        for change, tab in ((lambda: run('space-toggle Work'), survivor),
                            (lambda: run('pin-rows auto'), pin),
                            (lambda: browser.close_tab(survivor), pages[-1])):
            before = mark(tab)
            change()
            assert layer.isHidden(), 'Reduced motion briefly covered the real rail'
            QTest.qWait(40)
            assert layer.isHidden() and before != mark(tab) == mark(tab, native=True)

        pref._set(True)
        moving(pin, lambda: run('pin-rows 1 2'), QPoint.x)
        run('set tabs.show never')
        until(lambda: not bar.isVisible() and layer.isHidden(), 'Hidden rail left an image over the page')
        run('set tabs.show always')
        until(bar.isVisible, 'Rail did not return')
        assert mark(pin) == mark(pin, native=True), 'Reopened rail retained an old frame'
        report.write_text('Rendered folds, pin drop/undo, resizing, close, interruption and reduced motion passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ.update(GSETTINGS_BACKEND='memory', QT_SCALE_FACTOR='1')
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
    launch(__file__, __doc__)
