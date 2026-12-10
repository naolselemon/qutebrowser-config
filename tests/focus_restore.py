"""Exercise Folder Focus scroll, fold and bookmark restoration in an offline native browser.

Run: python tests/focus_restore.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import subprocess
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QTimer
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser, spaces = window.tabbed_browser, window._zen_spaces
        tabs = browser.widget
        bar = tabs.tab_bar()
        view = bar._zen_rail_viewport
        run = CommandRunner(window.win_id).run
        window.resize(940, 440)
        run('set tabs.show always')
        run('set tabs.width 98')  # One column, enough loose pins to need a pager.
        until(lambda: bar.isVisible() and bar.width() == 98, 'Rail did not settle')

        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, idx=tabs.count()) for _ in range(23)]
        for tab in pages[:15]:
            tab.set_pinned(True)
        docs = 'Reading/Docs'
        tip = ['Cabinet', 'Empty', *('Layer' + str(n) for n in range(64)), 'Tip']
        spaces.restore([
            {'name': 'Before', 'tabs': []},
            {'path': ['Mark', 'Seat'], 'tabs': []},
            {'name': 'Reading', 'collapsed': True, 'tabs': []},
            {'path': ['Reading', 'Docs'], 'collapsed': True, 'tabs': [12]},
            {'path': ['Reading', 'Docs', 'Fold'], 'collapsed': True, 'tabs': []},
            {'path': ['Reading', 'Docs', 'Fold', 'Leaf'], 'tabs': [13]},
            {'path': ['Reading', 'Docs', *(str(n) for n in range(20))], 'tabs': []},
            {'name': 'Cabinet', 'collapsed': True, 'tabs': []},
            {'path': tip, 'tabs': []},
            {'name': 'Elsewhere', 'tabs': [14]},
        ], pages)
        current, row = pages[-1], pages[16]
        tabs.setCurrentWidget(current)
        QTest.qWait(70)

        def rect(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def button(name):
            return next((b for b in bar.findChildren(QToolButton) if b.isVisible() and b.accessibleName() == name), None)

        def compass():
            return button('Return to current tab')

        def at_seam(path):
            view.scroll_by(view._heading_top(path) - view.offset - view.boundary() + 7)
            assert bar._zen_first_body_item() == (path, -7), 'Did not place the chosen heading across the seam'

        next_page = until(lambda: button('Next loose pin page'), 'No loose-pin pager in the full rail')
        next_page.click()
        view.scroll_by(rect(row).top() - view.boundary() + 7)
        assert bar._zen_first_body_item() == (row, -7)
        parked_pin = next(tab for tab in pages[:12] if not rect(tab).isEmpty())
        assert parked_pin is not pages[0] and rect(pages[0]).isEmpty()
        offset, pin_rect, row_rect = view.offset, rect(parked_pin), rect(row)
        durable = spaces.snapshot(browser.widgets())
        native = [(tab, bar.isTabVisible(i)) for i, tab in enumerate(browser.widgets())]
        changes = []
        tabs.currentChanged.connect(changes.append)

        # Enter during an unfinished glide. Remember the presented frame, not
        # the target, and do not follow the real current ordinary tab into it.
        view._glide_to(0)
        assert view._motion.isActive(), 'Fixture did not start a glide'
        spaces.focus_folder(docs)
        QTest.qWait(100)
        assert view.offset == 0 and not view._motion.isActive() and not compass()
        assert rect(parked_pin).isEmpty() and not button('Previous loose pin page')
        assert rect(current).isEmpty() and not rect(pages[12]).isEmpty() and rect(pages[13]).isEmpty()
        spaces.toggle(docs + '/Fold')
        assert not rect(pages[13]).isEmpty() and spaces.snapshot(browser.widgets()) == durable

        # No ordinary row below the deepest empty heading, even though there
        # are many real tabs (including pins) outside this projection.
        spaces.focus_folder('Cabinet/Empty')
        assert view.offset == 0
        view.scroll_by(100000)
        assert view.offset > 100 and not compass()
        tip_y = view._heading_top('/'.join(tip)) - view.offset
        _, tail, _, _, _, heading = window._zen_rail_metrics
        assert bar.height() - tip_y == heading + tail, 'Blank tab space below the last empty heading'
        for y in range(view.boundary(), bar.height(), 9):
            assert bar._zen_rail_index(QPoint(bar.width() // 2, y)) == -1, 'Empty heading hosted a clickable tab'
        deep_offset = view.offset
        view.scroll_to_station('Cabinet')  # Not a navigable heading while focused on its child.
        view._return_to_current()
        QTest.qWait(70)
        assert view.offset == deep_offset and not compass() and not changes
        assert [(tab, bar.isTabVisible(i)) for i, tab in enumerate(browser.widgets())] == native

        spaces.leave_focus()
        QTest.qWait(55)
        assert view.offset == offset and rect(row) == row_rect and rect(parked_pin) == pin_rect
        assert rect(pages[0]).isEmpty() and button('Previous loose pin page').isEnabled()
        assert spaces.is_folded('Reading') and spaces.snapshot(browser.widgets()) == durable
        assert tabs.currentWidget() is current and not changes

        # Same place after a real edit, not the old pixel offset. Keep the
        # canonical rekey, and land on the parent if the bookmarked leaf dies.
        at_seam('Mark/Seat')
        old = view.offset
        spaces.focus_folder(docs)
        spaces.rename('Mark', 'New mark')
        spaces.create('Before/Inserted')
        spaces.leave_focus()
        assert bar._zen_first_body_item() == ('New mark/Seat', -7) and view.offset > old
        spaces.focus_folder(docs)
        spaces.delete('New mark/Seat')
        spaces.leave_focus()
        assert bar._zen_first_body_item() == ('New mark', 0)
        assert not changes and tabs.currentWidget() is current

        # The full rail had been following a selection before entry. An
        # explicit selection inside focus stays selected, but must not steal
        # the saved position on exit (including a subsequent queued layout).
        tabs.setCurrentWidget(row)
        tabs.setCurrentWidget(current)
        until(lambda: rect(current).bottom() < bar.height(), 'Selection did not reveal last tab')
        offset = view.offset
        spaces.focus_folder(docs)
        tabs.setCurrentWidget(pages[13])  # Belongs to a folded descendant.
        QTest.qWait(40)
        view.scroll_by(100000)
        cue = until(compass, 'Missing compass for an in-scope, folded active pin')
        assert docs + '/Fold' in cue.accessibleDescription()
        cue.click()
        until(lambda: not compass(), 'Compass did not reveal the folded heading')
        assert rect(pages[13]).isEmpty() and spaces.is_folded(docs + '/Fold')
        spaces.leave_focus()
        QTest.qWait(60)
        assert tabs.currentWidget() is pages[13] and view.offset == offset and compass()
        tabs.setCurrentWidget(row)
        until(lambda: view.boundary() <= rect(row).top() < bar.height(), 'Following did not resume on selection')

        # A closed bookmarked page falls back to its folder rather than
        # dereferencing a deleted Qt object or jumping to the new selection.
        doomed = pages[14]
        view.scroll_by(rect(doomed).top() - view.boundary() + 8)
        assert bar._zen_first_body_item() == (doomed, -8)
        spaces.focus_folder(docs)
        browser.close_tab(doomed)
        until(lambda: doomed not in browser.widgets(), 'Bookmarked pin was not closed')
        spaces.leave_focus()
        assert bar._zen_first_body_item() == ('Elsewhere', 0) and tabs.currentWidget() is row

        report.write_text('Full-rail bookmark, pager, glide, deep empty focus, folds and mutation fallbacks passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix='qute-focus-motion-') as scratch:
        os.environ.update(GSETTINGS_BACKEND='keyfile', XDG_CONFIG_HOME=scratch, QT_SCALE_FACTOR='1')
        os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
        subprocess.run(['gsettings', 'set', 'org.gnome.desktop.interface', 'enable-animations', 'true'], check=True)
        launch(__file__, __doc__)
