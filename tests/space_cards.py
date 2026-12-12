"""Exercise the compact sidebar with local pages and bundled favicons.

Run: QUTE_SPACES_CAPTURE=/tmp/spaces.png python tests/space_cards.py
"""

import os
from pathlib import Path
import shutil
import traceback
from unittest.mock import patch

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QIcon
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(win.win_id).run
        run('set tabs.show always'); run('set tabs.favicons.show always')
        win.resize(1080, 720); win.show(); win.activateWindow()
        until(lambda: bar.isVisible() and bar.width() == 220, 'Expected a 220px sidebar')

        pages = [
            ('Gmail', 'mail.google.com'), ('Drive', 'drive.google.com'),
            ('qutebrowser-config', 'github.com'), ('Sidebar interactions', 'atlassian.net'), ('Preview deployments', 'penpot.app'),
            ('API reference', 'google.com'), ('Project wiki', 'github.com'), ('Search docs', 'duckduckgo.com'),
            ('Prototype', 'penpot.app'), ('Feedback', 'slack.com'), ('Assets', 'drive.google.com'),
            ('Design critique', 'discord.com'), ('Roadmap', 'atlassian.net'),
            ('Slack', 'slack.com'), ('Discord', 'discord.com'),
            ('Wikipedia', 'wikipedia.org'), ('Reddit', 'reddit.com'), ('Articles', 'linkedin.com'), ('Research', 'duckduckgo.com'),
            ('Listening room', 'discord.com'), ('YouTube', 'youtube.com'),
            ('qutebrowser quickstart', 'qute'), ('ArchWiki', 'atlassian.net'), ('ChatGPT', 'chatgpt.com'),
        ]
        site = root / 'site'
        logos = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos'
        assert QApplication.windowIcon().pixmap(32, 32).save(str(site / 'qute.png'))
        for i, (title, host) in enumerate(pages):
            icon = host + '.png'
            if not (site / icon).exists():
                shutil.copyfile(logos / icon, site / icon)
            (site / f'{i}.html').write_text(f'<title>{title}</title><link rel="icon" href="{icon}">')
            tab = browser.tabopen(background=True, idx=i) if i else tabs.currentWidget()
            tab.load_url(QUrl(f'{os.environ["QUTE_TEST_ORIGIN"]}/{i}.html'))
            if i < 21:
                tab.set_pinned(True)
        until(lambda: all(tabs.page_title(i) == title and not bar.tabIcon(i).isNull()
                          for i, (title, _) in enumerate(pages)), 'Local titles and favicons did not load in order', timeout=15)

        order = list(browser.widgets())
        rect = bar._zen_rail_rect

        def check_rows(rail, sizes):
            start = 0
            for size in sizes:
                cells = [rail._zen_rail_rect(i) for i in range(start, start + size)]
                first, last = cells[0], cells[-1]
                assert first.left() == rail.width() - 1 - last.right() < 16
                assert all(cell.top() == first.top() and cell.width() == first.width() for cell in cells)
                assert all(0 < b.left() - a.right() < 12 for a, b in zip(cells, cells[1:]))
                if start:
                    assert first.top() > rail._zen_rail_rect(start - 1).bottom()
                for i, cell in enumerate(cells, start):
                    for x in (cell.left() + 3, cell.center().x(), cell.right() - 3):
                        assert rail._zen_rail_index(QPoint(x, cell.center().y())) == i
                start += size

        # Each row uses all available space, even after filing leaves a partial row.
        for n in (1, 2, 3, 4, 5):
            spaces.restore([{'name': 'Filed', 'tabs': list(range(n, 21)), 'collapsed': True}], order)
            check_rows(bar, [min(3, n - start) for start in range(0, n, 3)])

        folders = [('Development', 2, 5), ('Development/Docs', 5, 8), ('Design', 8, 15),
                   ('Reading list', 15, 19), ('Music', 19, 21)]
        spaces.restore([dict({'path': name.split('/')} if '/' in name else {'name': name},
                             tabs=list(range(start, end)), collapsed=start != 2)
                        for name, start, end in folders], order)
        tabs.setCurrentWidget(order[2])
        QTest.mouseMove(win.windowHandle(), pos=QPoint(500, 200))
        until(lambda: bar.rect().contains(rect(23)) and not rect(23).isEmpty(), 'Last ordinary tab is clipped')
        assert list(browser.widgets()) == order and not bar._zen_rail_viewport.offset
        assert rect(0).width() == rect(1).width() and rect(0).top() == rect(1).top()
        assert all(rect(i).isEmpty() for i in range(5, 21))
        assert all(rect(i).bottom() < rect(i + 1).top() for i in (2, 3, 21, 22))
        assert rect(2).width() > rect(0).width() and rect(2).left() > rect(0).left()

        labels = rail_text(bar)
        points = dict(labels)
        for i in (*range(5), 21, 22, 23):
            assert rect(i).contains(points[f'{i + 1:02}']), ('Wrong painted ordinal', i)
        for i in range(2, 5):
            title = pages[i][0]
            assert any(rect(i).contains(pt) and label.startswith(title[:8]) and title.startswith(label.rstrip('…'))
                       for label, pt in labels), ('Missing row title', title)
        assert rect(1).bottom() < points['Spaces'].y() < points['Development'].y() < rect(2).top()
        assert rect(4).bottom() < points['Docs'].y() < points['Music'].y() < rect(21).top()
        controls = {b.accessibleName(): b for b in bar.findChildren(QToolButton) if b.isVisible()}
        assert {'Create Space', 'Manage Spaces', 'Collapse Spaces', 'Search tabs', 'New tab'} <= controls.keys()

        # Observe the actual painted icons, not just the list of preview candidates.
        painted = []
        draw = QIcon.paint
        def trace(icon, painter, box, *args):
            if hasattr(box, 'center'):
                painted.append((painter.worldTransform().map(box.center()), icon.cacheKey()))
            return draw(icon, painter, box, *args)
        with patch.object(QIcon, 'paint', trace):
            frame = bar.grab()
        if capture := os.environ.get('QUTE_SPACES_CAPTURE'):
            assert frame.save(capture), capture
        for name, start, end in folders:
            title = points[name.split('/')[-1]]
            count = 6 if name == 'Development' else end - start
            badge, = [pt for text, pt in labels if text == str(count) and abs(pt.y() - title.y()) < 4]
            previews = sorted((pt.x(), key) for pt, key in painted if title.x() < pt.x() < badge.x()
                              and abs(pt.y() - title.y()) < 4)
            expected = [] if start == 2 else [bar.tabIcon(i).cacheKey() for i in range(start, min(start + 3, end))]
            assert [key for _, key in previews] == expected, ('Wrong folded preview', name, previews)

        for i in (0, 1, 3, 4, 2):
            QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton, pos=bar.mapTo(win, rect(i).center()))
            assert tabs.currentWidget() is order[i], ('Wrong native row selected', i)

        def click(name):
            button = controls[name]
            pos = button.mapTo(win, button.rect().center())
            assert win.childAt(pos) is button, ('Covered control', name)
            QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)

        def prompt(command):
            cmd = win.status.cmd
            until(lambda: cmd.hasFocus() and cmd.text() == command, 'Missing prompt: ' + command)
            QTest.keyClick(win.windowHandle(), Qt.Key.Key_Escape)
            until(lambda: not cmd.hasFocus(), 'Could not dismiss prompt')

        click('Create Space')
        prompt(':space-create ')
        for name in ('Search tabs', 'New tab'):
            click(name)
            panel = until(lambda: getattr(win, '_zen_aurora', None), 'Missing Aurora picker')
            assert panel.field.hasFocus()
            if name == 'Search tabs':
                assert panel.filters['tabs'].isChecked()
            else:
                assert panel.destination_button.text() == 'New tab'
            QTest.keyClick(win.windowHandle(), Qt.Key.Key_Escape)
            until(lambda: win._zen_aurora is None, 'Could not dismiss Aurora')
        click('Manage Spaces')
        menu = until(QApplication.activePopupWidget, 'Manage Spaces did not open')
        assert menu.accessibleName() == 'Manage Spaces'
        focus = next(action for action in menu.actions() if action.text() == 'Focus Space…')
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(focus).center())
        prompt(':space-focus ')
        assert list(browser.widgets()) == order and tabs.currentWidget() is order[2]

        spaces.restore([{'name': 'Filed', 'tabs': list(range(8, 21)), 'collapsed': True}], order)
        run('pin-rows 3 2 3')
        check_rows(bar, (3, 2, 3))
        for invalid in ('0', '1 4 2', '1 two', '1 auto'):
            try:
                run('pin-rows ' + invalid)
            except cmdutils.CommandError:
                pass
            else:
                raise AssertionError('Accepted invalid pin layout: ' + invalid)
        check_rows(bar, (3, 2, 3))
        run('pin-rows 3 1 2')
        check_rows(bar, (3, 1, 2, 2))
        click('Manage Spaces')
        menu = until(QApplication.activePopupWidget, 'Manage Spaces did not reopen')
        edit = next(action for action in menu.actions() if action.text() == 'Pin rows…')
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(edit).center())
        prompt(':pin-rows 3 1 2 ')
        run('pin-rows auto')
        check_rows(bar, (3, 3, 2))
        assert list(browser.widgets()) == order and tabs.currentWidget() is order[2]

        # A window without any folders must still retain its layout.
        spaces.restore([], order)
        run('pin-rows 1 2 3')
        layout = spaces.snapshot(order)
        run('pin-rows auto')
        spaces.restore(layout, order)
        check_rows(bar, (1, 2, 3, 3))
        spaces.restore([{'name': name, 'tabs': list(range(start, end)), 'collapsed': True}
                        for name, start, end in [('Development', 6, 8), *folders[2:]]], order)
        run('pin-rows 1 2 3')
        check_rows(bar, (1, 2, 3))
        if capture := os.environ.get('QUTE_PIN_ROWS_CAPTURE'):
            assert bar.grab().save(capture)
        manager = sessions.session_manager
        manager.save('pin-rows', only_window=win.win_id)
        windows = set(objreg.window_registry)
        run('pin-rows auto')
        manager.load('pin-rows', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - windows).pop()]
        restored_bar = restored.tabbed_browser.widget.tab_bar()
        until(lambda: restored_bar.width() == 220 and restored_bar.isVisible(), 'Restored rail did not show')
        check_rows(restored_bar, (1, 2, 3))
        assert restored_bar._zen_rail_rect(6).isEmpty(), 'Filed pin escaped its folded folder'
        check_rows(bar, (3, 3))
        restored.close()
        report.write_text('Automatic and mixed pin rows, menu, native restore, tab hits and folded previews passed.\nPASS\n')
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
