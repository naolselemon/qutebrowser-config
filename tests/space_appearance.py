"""Exercise the native folder appearance picker in an offline browser.

Run: python tests/space_appearance.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback
from unittest.mock import patch

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QEvent, QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QColor, QCursor, QIcon
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(win.win_id).run
        run('set tabs.show always')
        win.resize(940, 680); win.show(); win.activateWindow()
        until(lambda: bar.isVisible() and bar.width() == 220, 'No compact rail')
        outside = tabs.currentWidget()
        page = root / 'brief.html'
        page.write_text('<title>Project brief</title>')
        pin = browser.tabopen(QUrl.fromLocalFile(str(page)), background=True)
        pin.set_pinned(True)
        until(lambda: tabs.page_title(tabs.indexOf(pin)) == 'Project brief', 'Pin did not load')
        order = list(browser.widgets())
        spaces.restore([{'name': 'Design', 'tabs': []},
                        {'path': ['Design', 'Docs'], 'collapsed': True, 'tabs': [tabs.indexOf(pin)]},
                        {'name': 'Music', 'tabs': []}], order)
        folds = spaces.names.copy()
        changes = []
        tabs.currentChanged.connect(changes.append)

        def heading(rail, label):
            return dict(rail_text(rail, body=True)).get(label)

        def painted(rail, label, glyph, dark, light):
            # Match the actual QIcon painted beside the heading, including its tint.
            point = heading(rail, label)
            if point is None:
                return False
            ink = QColor(light if win._zen_theme_palette['mode'] == 'light' else dark)
            icon = win._zen_space_icon(glyph, ink)
            assert not icon.pixmap(16, 16).isNull()
            hits = []
            draw = QIcon.paint

            def trace(current, painter, box, *args):
                if current.cacheKey() == icon.cacheKey():
                    hits.append(painter.worldTransform().map(box.center()))
                return draw(current, painter, box, *args)

            with patch.object(QIcon, 'paint', trace):
                rail.grab()
            return any(pt.x() < point.x() and abs(pt.y() - point.y()) < 4 for pt in hits)

        def open_picker(label):
            target = until(lambda: heading(bar, label), 'No heading: ' + label)
            QTest.mouseClick(win.windowHandle(), Qt.MouseButton.RightButton, pos=bar.mapTo(win, target))
            menu = until(QApplication.activePopupWidget, 'No picker for ' + label)
            assert menu.accessibleName() == 'Customize Space'
            return menu

        def click(menu, label):
            button, = [b for b in menu.findChildren(QToolButton) if b.accessibleName() == label and b.isVisible()]
            pos = button.mapTo(menu, button.rect().center())
            assert menu.childAt(pos) is button, ('Covered choice', label)
            QTest.mouseClick(menu.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)

        def key(code):
            QTest.keyClick(win.windowHandle(), code)

        def closed():
            return QApplication.activePopupWidget() is None

        rose = ('#ffa8bc', '#a13455')
        amber = ('#ffd091', '#86500c')
        until(lambda: painted(bar, 'Design', 'pen-nib', '#c6acff', '#7140a7'), 'Lost automatic cover')
        menu = open_picker('Design')
        click(menu, 'Star'); click(menu, 'Rose')
        if capture := os.environ.get('QUTE_PICKER_CAPTURE'):
            assert menu.grab().save(capture)
        click(menu, 'Apply')
        until(closed, 'Apply left the popup open')
        assert painted(bar, 'Design', 'star', *rose)
        assert painted(bar, 'Docs', 'folder-simple-fill', *rose), 'Unstyled child lost the cover ink'

        menu = open_picker('Docs')
        click(menu, 'Books'); click(menu, 'Amber')
        # Drive the native popup through the real browser window, not a widget shortcut.
        for _ in range(len(menu.findChildren(QToolButton))):
            if menu.focusWidget() and menu.focusWidget().accessibleName() == 'Apply':
                break
            key(Qt.Key.Key_Tab)
        else:
            raise AssertionError('Cannot reach Apply from the keyboard')
        key(Qt.Key.Key_Return)
        until(closed, 'Enter did not apply the choices')
        assert painted(bar, 'Docs', 'books', *amber)
        assert painted(bar, 'Design', 'star', *rose)
        assert spaces.names == folds and not changes and tabs.currentWidget() is outside

        run('space-focus Design/Docs')
        until(lambda: painted(bar, 'Docs', 'books', *amber), 'Focus replaced the custom glyph or ink')
        menu = open_picker('Docs')
        click(menu, 'Archive'); click(menu, 'Violet')
        key(Qt.Key.Key_Escape)
        until(closed, 'Escape did not dismiss the popup')
        assert spaces.focus_root == 'Design/Docs' and painted(bar, 'Docs', 'books', *amber)
        assert not changes and list(browser.widgets()) == order
        run('space-unfocus')
        run('space-rename Design/Docs Pages'); run('space-move Design/Pages Music')
        until(lambda: painted(bar, 'Pages', 'books', *amber), 'Move dropped nested styling')
        assert spaces.name_of(pin) == 'Music/Pages'

        manager = sessions.session_manager
        manager.save('appearance', only_window=win.win_id)
        click(open_picker('Pages'), 'Automatic')
        until(closed, 'Automatic did not dismiss the popup')
        assert painted(bar, 'Pages', 'folder-simple-fill', '#77e0c3', '#006d5a')
        assert 'Music/Pages' not in spaces.appearance
        known = set(objreg.window_registry)
        manager.load('appearance', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - known).pop()]
        rail = restored._zen_spaces.bar
        until(lambda: rail.isVisible() and painted(rail, 'Pages', 'books', *amber), 'Nested choice lost on restore')
        assert painted(rail, 'Design', 'star', *rose)
        restored.close()
        win.activateWindow()

        # Leave the window for the popup. Keep the switching rail until the menu closes.
        run('set tabs.show switching')
        handle = win.windowHandle()
        for pos in (win.rect().center(), QPoint(1, 200)):
            QCursor.setPos(handle.mapToGlobal(pos))
            QTest.mouseMove(handle, pos)
        until(lambda: bar.isVisible() and bar.x() == 0, 'Could not reveal switching rail')
        menu = open_picker('Design')
        QCursor.setPos(menu.mapToGlobal(menu.rect().topRight()))
        QApplication.sendEvent(handle, QEvent(QEvent.Type.Leave))
        QTest.qWait(420)  # Beyond both the leave delay and closing glide.
        assert bar.isVisible() and menu.isVisible(), 'Hover timed out under the picker'
        key(Qt.Key.Key_Escape)
        until(lambda: closed() and not bar.isVisible(), 'Dismissed picker kept the sidebar held')
        run('set tabs.show always')
        menu = open_picker('Design')
        click(menu, 'Books')
        run('config-source')
        until(closed, 'Reload left the picker active')
        run('set tabs.show always')
        until(lambda: painted(bar, 'Design', 'star', *rose), 'Reload applied an abandoned choice')
        assert tabs.currentWidget() is outside
        report.write_text('Native choices, focus, cancel, move, restore, reset, hover and reload passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
