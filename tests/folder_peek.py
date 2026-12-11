"""Hover actual painted count badges in a disposable qutebrowser profile.

Run: python tests/folder_peek.py [--config /path/to/config.py]
Capture the hovered window: QUTE_TEST_CAPTURE=/tmp/folder-peek.png python tests/folder_peek.py
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, QPointF, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QPainter, QPixmap, QWheelEvent
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs = browser.widget
        selected = tabs.currentWidget()
        run = CommandRunner(window.win_id).run
        run('set messages.timeout 50')
        run('set tabs.show always')
        run('set tabs.width 280')
        run('set tabs.position left')
        run('set tabs.tooltips true')
        run('space-create Atlas/Fieldwork')
        run('space-create Inbox')
        colors = dict(zip(('Coastal survey', 'Soundings', 'Contour index', 'Wayfinding', 'Tide book', 'Estuary'),
                          ('#286e68', '#cf6945', '#367da4', '#b58b30', '#835d98', '#4d8b54')))
        pins = []
        for n, (title, color) in enumerate(colors.items()):
            site = root / 'site'
            image = QImage(32, 32, QImage.Format.Format_RGB32)
            image.fill(QColor(color))
            p = QPainter(image)
            p.setPen(Qt.GlobalColor.white)
            p.drawLine(6, 22, 15, 9)
            p.drawLine(15, 9, 25, 22)
            p.end()
            assert image.save(str(site / f'{n}.png'))
            (site / f'{n}.html').write_text(f'<!doctype html><title>{title}</title><link rel="icon" href="{n}.png">')
            tab = browser.tabopen(QUrl(f'{os.environ["QUTE_TEST_ORIGIN"]}/{n}.html'), background=False, related=False)
            def loaded():
                index = tabs.indexOf(tab)
                icon = tabs.tabIcon(index)
                return (tabs.page_title(index) == title and not icon.isNull()
                        and icon.pixmap(16, 16).toImage().pixelColor(3, 3) == QColor(color))
            until(loaded, f'Fixture favicon or title never loaded for {title}')
            run('space-add ' + ('Atlas' if n == 0 else 'Atlas/Fieldwork'))
            pins.append(tab)
        left, right = sorted(pins[1:], key=tabs.indexOf)[:2]
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        tabs.setCurrentWidget(selected)
        run('space-toggle Atlas')
        run('space-toggle Inbox')
        expected = [tabs.page_title(tabs.indexOf(t)) for t in browser.widgets() if t.data.pinned]
        assert {'Coastal survey', tabs.page_title(tabs.indexOf(left)), tabs.page_title(tabs.indexOf(right))} <= set(expected[:4])
        session = sessions.session_manager
        session.save('folder-peek', only_window=window.win_id)
        old = set(objreg.window_registry)
        session.load('folder-peek', temp=True)
        window = objreg.window_registry[(set(objreg.window_registry) - old).pop()]
        window.resize(1100, 720)
        window.show()
        window.activateWindow()
        browser = window.tabbed_browser
        run = CommandRunner(window.win_id).run
        tabs = browser.widget
        bar = tabs.tab_bar()
        handle = window.windowHandle()
        spaces = window._zen_spaces
        peek = bar._zen_tab_peek
        until(lambda: window.isActiveWindow() and bar.isVisible() and bar.width() == 280, 'Restored rail not ready')
        order = list(browser.widgets())
        sleepers = [t for t in order if t.data.pinned]
        saved = spaces.snapshot(order)
        split = window._zen_splits.snapshot(order)
        assert split and all(hasattr(t, '_pinned_restore') for t in sleepers)
        selection = tabs.currentWidget()
        selection_changes = []
        tabs.currentChanged.connect(selection_changes.append)
        focus = QApplication.focusWidget()

        def unchanged():
            assert not selection_changes and tabs.currentWidget() is selection
            assert list(browser.widgets()) == order and window._zen_splits.snapshot(order) == split
            assert all(hasattr(t, '_pinned_restore') and not t._widget.page().url().host() for t in sleepers)
            assert QApplication.focusWidget() is focus, 'Hover moved keyboard focus'

        def points(label):
            labels = rail_text(bar, body=True)
            name = next((p for text, p in labels if text == label), None)
            if name is not None:
                badge = next((p for text, p in labels if text.isdecimal() and p.x() > name.x()
                              and abs(p.y() - name.y()) < 4 and bar.rect().contains(p)), None)
                if badge is not None:
                    return name, badge

        def move(point):
            QTest.mouseMove(handle, pos=bar.mapTo(window, point))

        def hover(label):
            name, badge = until(lambda: points(label), 'No count painted for ' + label)
            move(name)
            move(badge)
            until(lambda: peek.isVisible() and peek.accessibleName() == label, 'No preview for ' + label)
            return badge

        def check_rows(titles, footer):
            placed = rail_text(peek)
            assert [s for s, _ in placed] == ['Atlas', *titles, footer], placed
            image = peek.grab().toImage()
            dpr = image.devicePixelRatio()
            for title, (_, pt) in zip(titles, placed[1:]):
                ink = QColor(colors[title]).rgb()
                y = round(pt.y() * dpr)
                assert any(image.pixel(x, y) == ink for x in range(round(36 * dpr))), ('Wrong rendered icon', title)

        name, badge = until(lambda: points('Atlas'), 'Atlas missing')
        assert badge.x() > name.x() and bar._zen_rail_index(badge) == -1
        move(name)
        QTest.qWait(540)
        assert not peek.isVisible(), 'Folder label, not badge, armed the preview'
        move(badge)
        QTest.qWait(110)
        assert not peek.isVisible(), 'Passing over the badge revealed it immediately'
        until(peek.isVisible, 'Closed badge did not reveal')
        check_rows(expected[:4], '+2 more')
        assert window.rect().contains(peek.geometry()) and peek.x() > bar.mapTo(window, bar.rect().topRight()).x()
        unchanged()
        assert spaces.snapshot(order) == saved
        position = bar.mapTo(window, badge)
        if capture := os.environ.get('QUTE_TEST_CAPTURE'):
            assert window.grab().save(capture)

        # The pointer remains still. A page-title or favicon change should be
        # reflected without unfolding, waking, or leaving/re-entering the badge.
        idx = tabs.indexOf(sleepers[0])
        expected[0] = 'Updated coastal survey'
        tabs.set_page_title(idx, expected[0])
        colors[expected[0]] = '#964f70'
        image = QPixmap(32, 32)
        image.fill(QColor(colors[expected[0]]))
        tabs.setTabIcon(idx, QIcon(image))
        until(lambda: expected[0] in dict(rail_text(peek)), 'Stale title on visible peek')
        check_rows(expected[:4], '+2 more')
        QTest.keyClick(handle, Qt.Key.Key_Escape)
        until(lambda: not peek.isVisible(), 'Escape did not dismiss')
        badge = hover('Atlas')
        check_rows(expected[:4], '+2 more')
        event = QWheelEvent(QPointF(badge), QPointF(bar.mapToGlobal(badge)), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(bar, event)
        assert not peek.isVisible(), 'Wheel kept the preview'
        unchanged()
        assert spaces.snapshot(order) == saved
        until(lambda: not bar._zen_rail_viewport._motion.isActive() and
              not bar._zen_rail_viewport._release.isActive(), 'Short rail did not settle')
        assert not peek.isVisible(), 'The parked pointer reopened a preview during rebound'

        hover('Inbox')
        assert [text for text, _ in rail_text(peek)] == ['Inbox', 'No tabs yet']
        move(points('Inbox')[0])
        until(lambda: not peek.isVisible(), 'Leaving a badge did not dismiss')
        badge = hover('Atlas')
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=bar.mapTo(window, badge))
        assert not peek.isVisible(), 'Press did not dismiss before folder toggle'
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=bar.mapTo(window, badge))
        assert not spaces.is_folded('Atlas'), 'Count hover stole the ordinary folder click'
        move(points('Atlas')[0])
        move(points('Atlas')[1])
        QTest.qWait(550)
        assert not peek.isVisible(), 'An expanded folder showed a closed peek'
        run('space-toggle Atlas')
        # A native regular-tab drag crossing the badge is not a hover; even
        # after a full dwell it must leave both disclosure and selection alone.
        source = bar._zen_rail_rect(tabs.currentIndex()).center()
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=bar.mapTo(window, source))
        badge = points('Atlas')[1]
        move(badge)
        QTest.qWait(750)
        assert not peek.isVisible() and spaces.is_folded('Atlas')
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=bar.mapTo(window, badge))
        unchanged()
        assert spaces.snapshot(order) == saved
        run('set tabs.position right')
        until(lambda: bar.mapTo(window, QPoint()).x() > window.width() // 2, 'Rail did not move right')
        hover('Atlas')
        assert window.rect().contains(peek.geometry()) and peek.geometry().right() < bar.mapTo(window, QPoint()).x()
        run('space-toggle Atlas')
        until(lambda: not peek.isVisible(), 'Programmatic fold change kept stale preview')
        run('space-toggle Atlas')
        hover('Atlas')
        run('config-source')
        assert not bar._zen_tab_peek.isVisible(), 'Reload left a popup visible'
        hover_point = f'({position.x()}, {position.y()})'
        report.write_text(f'Native preview at window coordinate {hover_point}: icons, order, overflow, lazy split, dismissal.\nPASS\n')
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
