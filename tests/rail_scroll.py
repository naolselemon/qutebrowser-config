"""Exercise rail scrolling, picking and pin paging in a real offline qutebrowser.

Run: python tests/rail_scroll.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import subprocess
import traceback

from workspaces import launch, rail_text, until


MOTION = ['gsettings', 'set', 'org.gnome.desktop.interface', 'enable-animations']


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QPointF, Qt, QTimer
    from qutebrowser.qt.gui import QColor, QCursor, QIcon, QImage, QPixmap, QWheelEvent
    from qutebrowser.qt.widgets import QApplication, QScrollBar, QToolButton
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs, spaces = browser.widget, window._zen_spaces
        bar = tabs.tab_bar()
        run = CommandRunner(window.win_id).run
        run('set tabs.show always')
        run('set tabs.width 218')
        run('set tabs.favicons.show always')
        window.resize(1000, 460)
        window.show()
        window.activateWindow()
        until(lambda: bar.isVisible() and bar.width() == 218, 'Rail did not open')

        def scroll_handle():
            return next((h for h in bar.findChildren(QScrollBar)
                         if h.isVisible() and h.accessibleName() == 'Scroll sidebar tabs'), None)

        assert scroll_handle() is None, 'A single tab got a scrollbar'

        # No extra web engines need to load a page. Unique real QIcons let us
        # locate a tab on the actual rendered surface, independently of both
        # the native and custom geometry/hit-test implementations.
        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, related=False) for _ in range(25)]
        loose, filed, first, last = pages[0], pages[2], pages[3], pages[-1]
        for tab in pages[:3]:
            tab.set_pinned(True)
        spaces.restore([{'name': 'Index', 'tabs': []}, {'name': 'Filed', 'tabs': [1, 2]}], pages)
        tabs.setCurrentWidget(loose)
        QTest.qWait(75)
        patterns, icons = {}, {}
        for n, tab in enumerate(pages):
            color = QColor(229, 25 + n * 7, 113)
            pixmap = QPixmap(20, 20)
            pixmap.fill(color)
            icons[tab] = QIcon(pixmap)
            bar.setTabIcon(tabs.indexOf(tab), icons[tab])
            patterns[tab] = bytes((*color.getRgb()[:3], 255))

        def frame():
            return bar.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)

        def marks(*items):
            image = frame()
            data = image.constBits().asstring(image.sizeInBytes())
            points = []
            for tab in items:
                pattern = patterns[tab]
                # Take an interior pixel in the solid horizontal center row.
                # No query to tabRect or the controller's geometry is needed.
                start, end = data.find(pattern * 3), data.rfind(pattern * 3)
                if start == -1:
                    points.append(None)
                    continue
                stride = image.bytesPerLine()
                y = (start // stride + end // stride) // 2
                row = data[y * stride:(y + 1) * stride]
                x = (row.find(pattern * 3) + row.rfind(pattern * 3)) // 8 + 1
                points.append(QPoint(x, y))
            return points

        def mark(tab):
            return marks(tab)[0]

        def label(text):
            return next((p for name, p in rail_text(bar) if name == text and bar.rect().contains(p)), None)

        def click(point):
            assert point is not None and bar.rect().contains(point), ('Not a visible target', point)
            QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, pos=bar.mapTo(window, point))

        def wheel(point, *, angle=0, pixels=0, phase=Qt.ScrollPhase.NoScrollPhase, receiver=None):
            receiver = bar if receiver is None else receiver
            event = QWheelEvent(QPointF(receiver.mapFrom(bar, point)), QPointF(bar.mapToGlobal(point)),
                                QPoint(0, pixels), QPoint(0, angle), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.NoModifier, phase, False)
            QApplication.sendEvent(receiver, event)

        def move(point):
            QCursor.setPos(bar.mapToGlobal(point))
            QTest.mouseMove(window.windowHandle(), pos=bar.mapTo(window, point))

        def steady_key(key, tab):
            QTest.keyClick(window.windowHandle(), key)
            until(lambda: tabs.currentWidget() is tab and mark(tab) is not None,
                  'Keyboard selection did not reveal its painted icon')

        until(lambda: all(marks(loose, filed, first)) and label('Filed'), 'Initial shelf not painted')
        assert mark(last) is None, 'Body fixture does not overflow'
        pin, tile, row = marks(loose, filed, first)
        title, heading = label('SPACES'), label('Filed')
        # Include the one-pixel underline, but not the scrolling folder area.
        fixed_height = title.y() + 16
        fixed = frame().copy(0, 0, bar.width(), fixed_height)
        changes = []
        tabs.currentChanged.connect(changes.append)

        # Compare actual thumb pixels with the resting gutter at the same
        # scroll offset. Never infer appearance from the scrollbar's value.
        grip = until(scroll_handle, 'Missing scrollbar on overflow')
        move(pin)
        edge = grip.geometry().center().x()
        y = grip.y() + 6

        def ink():
            return frame().copy(edge - 1, y, 3, 7)

        resting = ink()
        wheel(pin, angle=120)  # Already at the top: only the scroll cue changes.
        until(lambda: ink() != resting, 'Wheel did not reveal the thumb')
        until(lambda: ink() == resting, 'Idle thumb did not fade away')
        move(QPoint(edge, grip.geometry().center().y()))
        until(lambda: ink() != resting, 'Edge hover did not reveal the thumb')
        QTest.qWait(920)
        assert ink() != resting, 'Thumb disappeared under a stationary pointer'

        start = QPoint(edge, y)
        move(start)
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(window.windowHandle(), left, pos=bar.mapTo(window, start))
        move(QPoint(edge, grip.geometry().center().y()))
        assert not mark(first) and not mark(last), 'Dragging skipped the middle of the list'
        move(QPoint(edge, grip.geometry().bottom()))
        assert mark(last) and mark(loose) == pin and label('SPACES') == title
        move(start)
        QTest.mouseRelease(window.windowHandle(), left, pos=bar.mapTo(window, start))
        assert mark(first) == row and not changes and list(browser.widgets()) == pages
        wheel(start, pixels=-11, receiver=grip)
        assert mark(first).y() == row.y() - 11, 'Wheel over the handle lost native trackpad displacement'
        wheel(start, pixels=11, receiver=grip)
        move(pin)

        # Real Qt trackpad phases over a fixed pin. Even a small displacement
        # moves the folder heading, filed pin and regular row by the same amount.
        wheel(pin, phase=Qt.ScrollPhase.ScrollBegin)
        wheel(pin, pixels=-13, phase=Qt.ScrollPhase.ScrollUpdate)
        wheel(pin, phase=Qt.ScrollPhase.ScrollEnd)
        until(lambda: mark(first) != row, 'Pixel scrolling did not move the body')
        QTest.qWait(250)
        p, t, r = marks(loose, filed, first)
        shift = row.y() - r.y()
        assert shift > 0 and t.y() == tile.y() - shift and label('Filed').y() == heading.y() - shift
        assert p == pin and title == label('SPACES') and fixed == frame().copy(0, 0, bar.width(), fixed_height)
        assert not changes, ('Trackpad changed tabs', changes)
        click(t)
        assert tabs.currentWidget() is filed, 'Scrolled tile click selected a different tab'
        click(mark(first))
        assert tabs.currentWidget() is first, 'Scrolled regular row click selected a different tab'
        click(label('Filed'))
        until(lambda: mark(filed) is None, 'Scrolled folder heading did not collapse its tiles')
        click(label('Filed'))
        until(lambda: mark(filed) is not None, 'Collapsed folder did not reopen')
        click(pin)
        assert tabs.currentWidget() is loose

        # A wheel notch animates across distinct presented positions. Move up
        # to the start first so the same regular row remains on screen.
        wheel(title, angle=120 * 12)
        until(lambda: mark(first) == row, 'Upward wheel did not return to the top')
        fixed = frame().copy(0, 0, bar.width(), fixed_height)
        changes.clear()
        wheel(title, angle=-120)
        samples = set()
        for _ in range(32):
            QTest.qWait(10)
            samples.add(mark(first).y())
        assert len(samples) > 1 and min(samples) < row.y(), ('Wheel notch did not animate', samples)
        assert frame().copy(0, 0, bar.width(), fixed_height) == fixed

        # Reverse an in-flight burst before Qt can paint the queued notches.
        # The first changed frame must move with the new input, in either direction.
        marker = pages[5]
        for sign in (1, -1):
            y = mark(marker).y()
            wheel(title, angle=sign * 60)
            until(lambda: mark(marker).y() != y, 'Initial wheel motion never started')
            for _ in range(3):
                wheel(title, angle=sign * 120)
            turn_y = mark(marker).y()
            wheel(title, angle=-sign * 60)

            def reversed_frame():
                distance = sign * (turn_y - mark(marker).y())
                assert distance >= 0, 'Rail continued in the old direction after reversal'
                return distance > 0

            until(reversed_frame, 'Rail did not reverse')
        assert not changes and mark(loose) == pin

        subprocess.run(MOTION + ['false'], check=True)
        until(lambda: not window._zen_desktop_animations().enabled, 'Reduced motion was not delivered')
        before = mark(first)
        wheel(title, angle=120)
        immediate = mark(first)
        QTest.qWait(120)
        assert immediate is not None and immediate.y() > before.y() and immediate == mark(first), 'Reduced wheel motion did not snap'

        # The compact rail must keep the grab outside its footprint and close
        # on release, without another mouse move. Run mirrored on the right.
        run('set tabs.position right')
        run('set tabs.show switching')
        away = QPoint(-80, bar.height() // 2)
        move(away)
        move(QPoint(bar.width() - 1, bar.height() // 2))
        until(lambda: bar.isVisible() and grip.x() == 0, 'Right rail did not expose an inward-facing handle')
        wheel(title, pixels=10000)
        start = QPoint(grip.width() // 2, grip.y() + 6)
        move(start)
        QTest.mousePress(window.windowHandle(), left, pos=bar.mapTo(window, start))
        away = QPoint(-24, grip.geometry().bottom())
        move(away)
        QTest.qWait(260)
        assert bar.isVisible() and mark(last), 'Compact sidebar lost its scrollbar drag'
        QTest.mouseRelease(window.windowHandle(), left, pos=bar.mapTo(window, away))
        until(lambda: not bar.isVisible(), 'Compact sidebar stayed open after releasing over the page')
        assert tabs.currentWidget() is loose
        run('set tabs.position left')
        run('set tabs.show always')
        until(lambda: bar.isVisible() and grip.x() > 0, 'Left rail did not restore its handle')

        def bottom():
            for _ in range(80):
                wheel(title, angle=-120)
            point = mark(last)
            assert point is not None and bar.rect().contains(point), 'Last tab not reachable by wheel'
            wheel(title, angle=-120)
            assert mark(last) == point, 'Body moved past its last row'
            return point

        point = bottom()
        assert mark(first) is None and mark(filed) is None and label('Filed') is None
        assert mark(loose) == pin and label('SPACES') == title and not changes
        click(point)
        assert tabs.currentWidget() is last
        run(f'bind <F6> tab-focus {tabs.indexOf(first) + 1}')
        run(f'bind <F7> tab-focus {tabs.indexOf(last) + 1}')
        steady_key(Qt.Key.Key_F6, first)
        assert mark(first).y() > title.y()
        steady_key(Qt.Key.Key_F7, last)
        assert mark(loose) == pin and mark(first) is None

        # Use painted coordinates, not tab indices: several pins can share a
        # row, and an empty folder can share a native band with another heading.
        spaces.restore([{'name': 'Index', 'tabs': []}, {'name': 'Filed', 'tabs': [1]},
                        {'path': ['Filed', 'Child'], 'tabs': [2]}, {'name': 'Later', 'tabs': []}], pages)
        wheel(title, pixels=10000)
        seam = bar._zen_rail_viewport.boundary()
        wheel(title, pixels=seam + 4 - mark(first).y())
        reference = mark(pages[4])
        assert reference is not None and not label('Filed')
        for command in ('space-toggle Filed', 'space-toggle Filed',
                        'space-create Index/Notes', 'space-delete Index/Notes'):
            run(command)
            QTest.qWait(25)  # Allow pending selection/layout signals to settle.
            assert mark(pages[4]) == reference, (command, 'moved the visible unpinned rows')

        wheel(title, pixels=10000)
        wheel(title, pixels=seam + 8 - label('Filed').y())
        parent = label('Filed')
        click(label('Child'))
        assert mark(filed) is None and label('Filed') == parent, 'A fold below moved the heading above it'
        click(label('Child'))
        assert mark(filed) is not None and label('Filed') == parent

        # The first visible row is now a pin inside the nested folder. Closing
        # its ancestor should show that ancestor at the seam, not a random row.
        wheel(title, pixels=seam + 4 - mark(filed).y())
        assert mark(filed) is not None and label('Filed') is None
        run('space-toggle Filed')
        QTest.qWait(25)
        folded = label('Filed')
        assert folded and seam <= folded.y() < seam + 25 and mark(filed) is None
        click(folded)
        assert label('Filed') == folded and mark(filed) is not None
        assert tabs.currentWidget() is last and mark(loose) == pin

        # Loose-only shelf: no ghost SPACES strip. The body still scrolls
        # independently even when the wheel gesture starts over its fixed pins.
        spaces.restore([], pages)
        until(lambda: label('SPACES') is None and all(marks(loose, filed)), 'Loose-only shelf not laid out')
        loose_points = marks(loose, filed)
        changes.clear()
        for _ in range(80):
            wheel(loose_points[0], angle=120)
        assert mark(first) and not mark(last) and marks(loose, filed) == loose_points and not changes
        bottom()
        assert marks(loose, filed) == loose_points and not changes

        # Reflow into a single column and reserve one regular tab. Every pin
        # must be reachable by clicking visible controls without switching the
        # current tab or squeezing the regular tab out of the viewport.
        for tab in pages[3:-1]:
            tab.set_pinned(True)
            # qutebrowser refreshes its favicon from the page on every pin change.
            bar.setTabIcon(tabs.indexOf(tab), icons[tab])
        run('set tabs.width 92')

        def pager(name):
            return next((b for b in bar.findChildren(QToolButton) if b.isVisible() and b.accessibleName() == name), None)

        next_page = until(lambda: pager('Next loose pin page'), 'No visible loose-pin pager')
        prev_page = until(lambda: pager('Previous loose pin page'), 'No previous page control')
        assert next_page.isEnabled() and not prev_page.isEnabled() and mark(last)
        seen = set()
        for _ in pages:
            visible = {tab for tab, point in zip(pages[:-1], marks(*pages[:-1])) if point is not None}
            assert visible - seen and mark(last) and tabs.currentWidget() is last, (
                sorted(tabs.indexOf(tab) for tab in visible), len(seen), mark(last), tabs.currentIndex())
            seen.update(visible)
            if not next_page.isEnabled():
                break
            click(next_page.mapTo(bar, next_page.rect().center()))
        assert seen == set(pages[:-1]) and not next_page.isEnabled() and prev_page.isEnabled()
        end_pin = next(tab for tab in pages[:-1] if tab in visible)
        click(mark(end_pin))
        assert tabs.currentWidget() is end_pin, 'Last-page pin was not clickable'
        click(prev_page.mapTo(bar, prev_page.rect().center()))
        assert next_page.isEnabled() and tabs.currentWidget() is end_pin
        run(f'bind <F6> tab-focus {tabs.indexOf(loose) + 1}')
        steady_key(Qt.Key.Key_F6, loose)
        assert not prev_page.isEnabled() and mark(last), 'Selecting a hidden pin did not restore its page'

        # With no pins and no cabinet the first regular row is itself part
        # of the moving surface; do not retain a phantom fixed inset.
        run('set tabs.width 218')
        for tab in pages[:-1]:
            tab.set_pinned(False)
            bar.setTabIcon(tabs.indexOf(tab), icons[tab])
        until(lambda: not pager('Next loose pin page') and bar.width() == 218, 'Pager remained on ordinary tabs')
        top, end = tabs.widget(0), tabs.widget(tabs.count() - 1)
        tabs.setCurrentWidget(top)
        for _ in range(80):
            wheel(bar.rect().center(), angle=120)
        assert mark(top) and not mark(end)
        changes.clear()
        for _ in range(80):
            wheel(bar.rect().center(), angle=-120)
        assert not mark(top) and mark(end) and not changes
        click(mark(end))
        assert tabs.currentWidget() is end
        window.resize(1000, 2200)
        until(lambda: scroll_handle() is None and mark(top) and mark(end), 'Scrollbar remained when all rows fit')
        report.write_text('Quiet handle reveal, fade, drag, compact release and overflow; wheel reversals, trackpad, fixed paint, folder anchoring, reduced motion and pin paging passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix='qute-scroll-motion-') as scratch:
        os.environ.update(GSETTINGS_BACKEND='keyfile', XDG_CONFIG_HOME=scratch, QT_SCALE_FACTOR='1')
        os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
        subprocess.run(MOTION + ['true'], check=True)
        launch(__file__, __doc__)
