"""Exercise wheel glides, bounded edge travel, and picking in the real offline sidebar.

Run: python tests/rail_elastic.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QPointF, Qt, QTimer
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QInputDevice, QPixmap, QPointingDevice, QWheelEvent
    from qutebrowser.qt.widgets import QApplication, QScrollBar
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser = win.tabbed_browser
        tabs, spaces = browser.widget, win._zen_spaces
        bar = tabs.tab_bar()
        run = CommandRunner(win.win_id).run
        run('set tabs.show always')
        run('set tabs.width 218')
        run('set tabs.favicons.show always')
        win.resize(900, 520)  # Keep the fourth ordinary icon below the folder visible before a swipe.
        win.show()
        # Give a three-notch burst and its coast enough travel in both directions.
        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, idx=tabs.count()) for _ in range(99)]
        pin, tile, first, last = pages[0], pages[1], pages[2], pages[-1]
        for tab in (pin, tile):
            tab.set_pinned(True)
        spaces.restore([{'name': 'Elastic', 'tabs': [1]}], pages)
        tabs.setCurrentWidget(pin)
        view = bar._zen_rail_viewport
        preference = view._preference
        preference._set(True)  # Process-local; never write a desktop setting.
        grip = until(lambda: next((h for h in bar.findChildren(QScrollBar)
                                   if h.isVisible() and h.accessibleName() == 'Scroll sidebar tabs'), None),
                     'Fixture needs an overflowing sidebar')
        QTest.qWait(80)
        marks = {}
        for n, tab in enumerate(pages):
            ink = QColor(233, 39 + n * 2, 153)
            pixmap = QPixmap(20, 20)
            pixmap.fill(ink)
            bar.setTabIcon(tabs.indexOf(tab), QIcon(pixmap))
            marks[tab] = bytes(ink.getRgb()) * 3

        def mark(tab):
            # Actual icon pixels, independent of the tab geometry and picker.
            image = bar.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            data = image.constBits().asstring(image.sizeInBytes())
            needle, stride = marks[tab], image.bytesPerLine()
            lo, hi = data.find(needle), data.rfind(needle)
            assert lo >= 0, 'Expected tab icon was not painted'
            y = (lo // stride + hi // stride) // 2
            row = data[y * stride:(y + 1) * stride]
            return QPoint(row.find(needle) // 4 + 1, y)

        def label(name):
            return next(point for text, point in rail_text(bar) if text == name)

        pin_at, tile_at, first_at = map(mark, (pin, tile, first))
        title_at, folder_at = label('Spaces'), label('Elastic')
        selected = []
        tabs.currentChanged.connect(selected.append)
        phase = Qt.ScrollPhase

        mouse = QPointingDevice('wheel', 71, QInputDevice.DeviceType.Mouse, QPointingDevice.PointerType.Generic,
                                QInputDevice.Capability.Position, 1, 3)
        pad = QPointingDevice('pad', 72, QInputDevice.DeviceType.TouchPad, QPointingDevice.PointerType.Finger,
                              QInputDevice.Capability.Position, 5, 1)

        def wheel(*, pixels=0, angle=0, state=phase.NoScrollPhase, device=mouse):
            event = QWheelEvent(QPointF(pin_at), QPointF(bar.mapToGlobal(pin_at)), QPoint(0, pixels),
                                QPoint(0, angle), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                state, False, Qt.MouseEventSource.MouseEventNotSynthesized, device)
            QApplication.sendEvent(bar, event)
            assert event.isAccepted()

        def row_top():
            return bar._zen_rail_rect(tabs.indexOf(first)).top()

        home = row_top()
        # Same pair of deltas, different hardware: only a mouse uses the notch.
        line_step = QApplication.wheelScrollLines() * bar.fontMetrics().height()
        first_frame = []
        def capture_first():
            if not first_frame:
                probe = QPoint(pin_at.x(), (view.boundary() + bar.height()) // 2)
                tab = tabs.widget(bar._zen_rail_index(probe))
                pitch = bar._zen_rail_rect(tabs.indexOf(first) + 1).height()
                origin = first_at.y() + (tabs.indexOf(tab) - tabs.indexOf(first)) * pitch
                first_frame.append(origin - mark(tab).y())
        view._motion.timeout.connect(capture_first)
        wheel(pixels=-10, angle=-120)
        until(lambda: not view._motion.isActive(), 'Mixed-delta mouse notch did not settle')
        view._motion.timeout.disconnect(capture_first)
        step = grip.value()
        assert step >= 20 * line_step and first_frame and .45 * step < first_frame[0] < step, (step, first_frame)
        grip.setValue(0)
        # Follow an icon which will still be fully visible after the swipe.
        witness = pages[5]
        pad_home = mark(witness).y()
        wheel(pixels=-10, angle=-120, device=pad)
        pad_travel = pad_home - mark(witness).y()
        assert pad_travel >= 140 and not view._motion.isActive()
        wheel(pixels=10, angle=120, state=phase.ScrollUpdate)
        assert mark(first) == first_at, 'Phased touch input treated its fallback angle as a detent'
        wheel(state=phase.ScrollBegin)
        wheel(pixels=8, state=phase.ScrollUpdate)
        pull = mark(first).y() - first_at.y()
        assert 32 < pull < 60 and row_top() == home + pull, ('Top edge travel', pull)
        assert mark(pin) == pin_at and label('Spaces') == title_at
        assert mark(tile) == tile_at + QPoint(0, pull) and label('Elastic') == folder_at + QPoint(0, pull)
        assert bar._zen_rail_index(mark(tile)) == tabs.indexOf(tile)
        assert bar._zen_rail_index(mark(first)) == tabs.indexOf(first)
        assert view.offset == grip.value() == 0
        wheel(pixels=8, state=phase.ScrollUpdate)
        second = row_top() - home
        assert pull < second < 2 * pull, 'Further pressure must meet increasing resistance'
        assert second <= (bar.height() - view.boundary()) // 4
        QTest.qWait(160)
        assert row_top() == home + second, 'A still finger lost the elastic surface before lift'
        wheel(pixels=-1, state=phase.ScrollUpdate)
        turned = row_top() - home
        assert abs(second - turned - .1 * pad_travel) <= 1, 'Reversal did not track the first pixel sample'
        wheel(state=phase.ScrollEnd)
        until(lambda: 0 < row_top() - home < turned, 'No intermediate edge return')
        until(lambda: row_top() == home and not view._motion.isActive(), 'Top edge never settled')
        wheel(pixels=50)
        grip.setValue(23)
        assert row_top() == home - 23 and not view._motion.isActive(), 'Thumb seek retained a stale pull'
        grip.setValue(0)

        wheel(pixels=-87, state=phase.ScrollUpdate)
        wheel(pixels=-13, state=phase.ScrollMomentum)
        wheel(state=phase.ScrollEnd)
        swipe = home - row_top()
        assert swipe == grip.value() and abs(swipe - 10 * pad_travel) <= 5
        QTest.qWait(140)
        assert row_top() == home - swipe, 'Trackpad supplied inertia twice'

        # A mouse without a release event and one with ScrollEnd must both
        # carry a fast run into a decelerating tail, in either direction.
        coast = []
        for sign in (-1, 1):
            grip.setValue(0 if sign < 0 else grip.maximum())
            for _ in range(3):
                wheel(angle=sign * 45)
                QTest.qWait(28)
            lifted = grip.value()
            if sign > 0:
                wheel(state=phase.ScrollEnd)
            QTest.qWait(145)
            middle = grip.value()
            until(lambda: not view._motion.isActive(), 'Released wheel did not settle')
            finish = grip.value()
            assert 0 < finish < grip.maximum(), 'Coast test reached an edge'
            assert -sign * (middle - lifted) > -sign * (finish - middle) >= 8, (sign, lifted, middle, finish)
            coast.append(abs(finish - lifted))
        grip.setValue(grip.maximum() // 2)

        for sign in (-1, 1):
            before = row_top()
            for _ in range(12):
                wheel(angle=sign * 120)
            until(lambda: sign * (row_top() - before) > 0, 'Notched wheel did not glide')
            for _ in range(4):
                wheel(angle=sign * 120)
            turn = row_top()
            wheel(angle=-sign * 60)

            def reversed_frame():
                travel = -sign * (row_top() - turn)
                assert travel >= 0, 'First frame after reversal continued in the old direction'
                return travel > 0

            until(reversed_frame, 'Wheel reversal stalled')
            until(lambda: not view._motion.isActive(), 'Wheel never came to rest')
        before = grip.value()
        for _ in range(40):
            wheel(angle=-120)
        until(lambda: not view._motion.isActive() and not view._release.isActive(), 'Burst and recoil did not settle')
        assert 0 < grip.value() - before <= max(step, 4 * (bar.height() - view.boundary())) + 1, 'Unbounded burst backlog'

        grip.setValue(grip.maximum())
        last_at = mark(last)
        wheel(pixels=-5000, state=phase.ScrollUpdate)
        last_pulled = mark(last)
        stretch = last_at.y() - last_pulled.y()
        assert 60 <= stretch <= 72 and view.offset == grip.value() == grip.maximum(), stretch
        assert bar._zen_rail_index(last_pulled) == tabs.indexOf(last)
        assert bar._zen_rail_index(QPoint(last_pulled.x(), bar.height() - 1)) == -1
        assert mark(pin) == pin_at and label('Spaces') == title_at
        for _ in range(4):
            wheel(pixels=-9, state=phase.ScrollMomentum)
            QTest.qWait(12)
            assert mark(last).y() >= last_pulled.y(), 'Native momentum kicked the recoil outward again'
        until(lambda: mark(last) == last_at and not view._motion.isActive(), 'Bottom edge never settled')

        wheel(angle=-120)
        until(lambda: mark(last).y() < last_at.y(), 'Notched wheel did not yield at the edge')
        preference._set(False)
        assert mark(last) == last_at and not view._motion.isActive()
        wheel(pixels=-80)
        wheel(angle=-120)
        assert mark(last) == last_at and not view._release.isActive(), 'Reduced motion stretched the edge'
        wheel(angle=120)
        after = grip.value()
        QTest.qWait(100)
        assert grip.maximum() - after == step and not view._motion.isActive()
        assert after == grip.value(), 'Reduced motion added a glide'
        assert not selected and tabs.currentWidget() is pin

        # Three tabs, then one: inspect painted icons, not just spring state.
        for page in pages[3:]:
            browser.close_tab(page)
        until(lambda: tabs.count() == 3 and not grip.isVisible() and not view.offset, 'Short rail did not fit')
        preference._set(True)
        pin_at, first_at, title_at = mark(pin), mark(first), label('Spaces')
        for sign in (1, -1):
            wheel(angle=sign * 120)
            until(lambda: sign * (mark(first).y() - first_at.y()) >= 5, 'Short list did not yield to the wheel')
            assert mark(pin) == pin_at and label('Spaces') == title_at
            assert view.offset == 0 and not grip.isVisible() and tabs.currentWidget() is pin
            until(lambda: mark(first) == first_at and not view._motion.isActive(), 'Short list did not settle')

        spaces.restore([], pages[:3])
        tabs.setCurrentWidget(first)
        for page in (tile, pin):
            browser.close_tab(page)
        until(lambda: tabs.count() == 1 and not view.boundary(), 'Single ordinary row did not settle')
        only = mark(first)
        for sign in (1, -1):
            wheel(state=phase.ScrollBegin)
            wheel(pixels=sign * 60, state=phase.ScrollUpdate, device=pad)
            drawn = mark(first)
            assert sign * (drawn.y() - only.y()) > 0 and bar._zen_rail_index(drawn) == 0
            assert view.offset == 0 and not grip.isVisible()
            wheel(state=phase.ScrollEnd)
            until(lambda: mark(first) == only and not view._motion.isActive(), 'Single row did not settle')
        preference._set(False)
        for sign in (-1, 1):
            wheel(angle=sign * 120)
            wheel(pixels=sign * 60, device=pad)
            assert mark(first) == only and not view._motion.isActive(), 'Reduced-motion short rail stretched'
        report.write_text(f'First painted wheel frame: {first_frame[0]} px; full notch: {step} px. '
                          f'Touchpad: {pad_travel} px per 10 input px. Pull: {pull}→{second} px, bottom: {stretch} px. '
                          f'After release: down {coast[0]} px, up {coast[1]} px. '
                          'Elastic limits, short lists, picking, reversal and reduced motion passed.\nPASS\n')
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
