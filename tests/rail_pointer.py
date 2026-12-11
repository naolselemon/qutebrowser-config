"""Verify that moving the sidebar cannot hover or activate passing tabs."""

import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QPointF, Qt, QTimer
    from qutebrowser.qt.gui import QCursor, QWheelEvent
    from qutebrowser.qt.widgets import QApplication, QScrollBar
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs = browser.widget
        bar = tabs.tab_bar()
        run = CommandRunner(window.win_id).run
        run('set tabs.show always')
        run('set tabs.width 218')
        run('set tabs.tooltips true')
        window.resize(950, 475)
        window.show()
        window.activateWindow()
        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, idx=tabs.count()) for _ in range(21)]
        active = pages[3]
        tabs.setCurrentWidget(active)
        handle = window.windowHandle()
        grip = until(lambda: next((s for s in bar.findChildren(QScrollBar) if s.isVisible()
                                   and s.accessibleName() == 'Scroll sidebar tabs'), None), 'No scrollbar')
        grip.setValue(0)
        changes = []
        tabs.currentChanged.connect(changes.append)
        active.setFocus()
        focus = QApplication.focusWidget()

        def rect(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def face(tab):
            cell = rect(tab)
            # Interior enamel, away from text, rail nodes, numbers and overlays.
            return bar.grab().toImage().copy(cell.left() + cell.width() * 2 // 3, cell.bottom() - 7, 4, 2)

        def move(pos):
            QCursor.setPos(bar.mapToGlobal(pos))
            QTest.mouseMove(handle, pos=bar.mapTo(window, pos))

        def roll(pos, pixels=0, angle=0):
            event = QWheelEvent(QPointF(bar.mapTo(window, pos)), QPointF(bar.mapToGlobal(pos)),
                                QPoint(0, pixels), QPoint(0, angle), Qt.MouseButton.NoButton,
                                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(handle, event)  # Native window routing, including children.

        def under(pos):
            i = bar._zen_rail_index(pos)
            return tabs.widget(i) if i >= 0 else None

        away = QPoint(bar.width() + 40, bar.height() // 2)
        move(away)
        pos = rect(active).center()
        next_tab = pages[4]
        roll(pos, pixels=-1)
        pixels_per_unit = grip.value()
        grip.setValue(0)
        step = round((rect(next_tab).center().y() - pos.y()) / pixels_per_unit)
        # Capture the same destination pixels without the pointer, not a
        # different part of the vertical sidebar gradient.
        grip.setValue(step * pixels_per_unit)
        selected, idle = face(active), face(next_tab)
        grip.setValue(0)
        move(pos)
        cursor = QCursor.pos()
        for _ in range(2):
            roll(pos, pixels=-step)
            assert under(pos) is next_tab and face(next_tab) == idle, 'Passing row lit up under the parked pointer'
            assert face(active) == selected, 'Selection enamel detached from the active tab'
            roll(pos, pixels=step)
            assert under(pos) is active and QCursor.pos() == cursor
        roll(pos, pixels=-step)
        QTest.qWait(510)
        assert face(next_tab) != idle and face(active) == selected, 'Settling did not restore independent hover'
        assert not bar._zen_tab_peek.isVisible(), 'A parked pointer opened a preview after scroll'
        move(pos + QPoint(3, 0))
        assert face(next_tab) != idle, 'Real mouse movement did not restore row hover'
        until(bar._zen_tab_peek.isVisible, 'Real mouse movement did not restore tab peek')
        # A real detent in the same spot must scroll, not fall through to QTabBar.
        roll(pos + QPoint(3, 0), angle=-120)
        view = bar._zen_rail_viewport
        until(lambda: not view._motion.isActive() and not view._release.isActive(), 'Wheel and edge recoil never settled')
        assert grip.value() > step * 2 and not bar._zen_tab_peek.isVisible()
        resting = under(pos + QPoint(3, 0))
        assert resting is not None and resting is not active
        until(lambda: bar._zen_tab_peek.hover_tab is resting, 'Wheel coast never restored hover')
        resting_face = face(resting)
        move(away)
        assert face(resting) != resting_face, 'The final wheel target had no painted hover'
        assert not changes and tabs.currentWidget() is active and QApplication.focusWidget() is focus
        # Scrolling directly over the thumb must not hover the tab behind it.
        gutter = QPoint(grip.geometry().center().x(), pos.y())
        move(gutter)
        roll(gutter, pixels=step)
        QTest.qWait(160)
        assert bar._zen_tab_peek.hover_tab is None and tabs.currentWidget() is active

        grip.setValue(0)
        start = QPoint(grip.geometry().center().x(), grip.y() + 6)
        move(start)
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(handle, left, pos=bar.mapTo(window, start))
        # Keep the native grab, then release over a row rather than the gutter.
        finish = QPoint(pos.x(), bar.height() // 2)
        move(finish)
        assert grip.isSliderDown() and grip.value() > 0
        passed = under(finish)
        assert passed is not None and passed is not active
        held = face(passed)
        QTest.mouseRelease(handle, left, pos=bar.mapTo(window, finish))
        QTest.qWait(510)
        assert not grip.isSliderDown() and not bar._zen_tab_peek.isVisible()
        assert under(finish) is passed and face(passed) != held, 'Thumb release did not restore row hover'
        move(away)
        assert face(passed) == held, 'Dragging the thumb painted the row under the grab as hovered'
        assert not changes and tabs.currentWidget() is active and QApplication.focusWidget() is focus
        move(finish)
        assert face(passed) != held
        QTest.mouseClick(handle, left, pos=bar.mapTo(window, finish))
        assert tabs.currentWidget() is passed and len(changes) == 1, 'Click did not select exactly the pointed row'
        report.write_text('Wheel and thumb: no passing highlights, final row hovered, selection and keyboard focus unchanged.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ.update(GSETTINGS_BACKEND='memory', QT_SCALE_FACTOR='1')
    launch(__file__, __doc__)
