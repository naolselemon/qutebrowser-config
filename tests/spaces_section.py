"""Exercise whole-section disclosure in a disposable native qutebrowser window.

Run: python tests/spaces_section.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QSignalSpy
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, QTimer, QUrl
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QPixmap
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs = browser.widget
        bar = tabs.tab_bar()
        view = bar._zen_rail_viewport
        run = CommandRunner(win.win_id).run
        run('set tabs.show always')
        run('set tabs.width 216')
        win.resize(960, 430)
        win.show()
        until(lambda: bar.isVisible() and bar.width() == 216, 'Rail did not settle')

        def rect(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def labels():
            return {label for label, _ in rail_text(bar, body=True)} & {'Archive', 'Notes', 'Later'}

        def hit_row(tab):
            center = rect(tab).center()
            return bar.rect().contains(center) and bar._zen_rail_index(center) == tabs.indexOf(tab)

        # Empty folders borrow an ordinary row's padding; the header is not a tab.
        first = tabs.currentWidget()
        run('space-create Archive/Notes')
        run('space-create Later')
        run('space-toggle Later')
        initial = rect(first)
        assert labels() == {'Archive', 'Notes', 'Later'}
        run('space-toggle')
        assert spaces.section_collapsed and not labels() and hit_row(first)
        assert view.boundary() <= rect(first).top() < initial.top()
        assert bar._zen_rail_index(QPoint(30, view.boundary() // 2)) == -1
        run('space-toggle')
        assert rect(first) == initial and spaces.names['Later'] and tabs.count() == 1

        # With no loose or ordinary tab left, the selected pin hosts padding only.
        run('space-add Archive/Notes')
        color = QColor(249, 15, 139)
        pixmap = QPixmap(21, 21)
        pixmap.fill(color)
        bar.setTabIcon(tabs.indexOf(first), QIcon(pixmap))

        def painted_pin():
            image = bar.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            return bytes(color.getRgb()) * 3 in image.constBits().asstring(image.sizeInBytes())

        assert hit_row(first) and painted_pin()
        pin_rect = rect(first)
        changes, moves = QSignalSpy(tabs.currentChanged), QSignalSpy(bar.tabMoved)
        run('space-toggle')
        assert tabs.currentWidget() is first and first.isVisible() and bar.isTabVisible(0)
        assert rect(first).isEmpty() and not painted_pin() and not labels()
        assert view.cabinet_top() == 0 < view.boundary() < bar.height()
        assert all(bar._zen_rail_index(QPoint(bar.width() // 2, y)) == -1 for y in range(bar.height()))
        run('space-toggle')
        assert rect(first) == pin_rect and painted_pin() and hit_row(first)
        assert not len(changes) and not len(moves) and tabs.count() == 1

        def background():
            return browser.tabopen(QUrl('about:blank'), background=True, idx=tabs.count())

        loose = background()
        loose.set_pinned(True)
        tucked = background()
        tucked.set_pinned(True)
        # Leave a viewport of content beyond the anchor even with compact platform fonts.
        regular = [background() for _ in range(24)]
        # Legacy unmarked session records must open an expanded section.
        native = list(browser.widgets())
        spaces.restore([{'path': ['Archive', 'Notes'], 'tabs': [native.index(first)]},
                        {'name': 'Later', 'collapsed': True, 'tabs': [native.index(tucked)]}], native)
        assert not spaces.section_collapsed and rect(tucked).isEmpty()
        tabs.setCurrentWidget(first)
        run(f'tab-split {tabs.indexOf(regular[0]) + 1}')
        until(lambda: first.isVisible() and regular[0].isVisible(), 'Mixed split did not open')
        order = list(browser.widgets())
        original = [(bar.isTabVisible(i), tab.data.pinned, spaces.name_of(tab)) for i, tab in enumerate(order)]
        pane_boxes = first.geometry(), regular[0].geometry()
        native_pages = first._widget.page(), regular[0]._widget.page()
        changes, moves = QSignalSpy(tabs.currentChanged), QSignalSpy(bar.tabMoved)
        run('space-toggle')
        assert spaces.section_collapsed and hit_row(loose) and hit_row(regular[1])
        assert rect(tucked).isEmpty() and rect(first).isEmpty() and rect(regular[0]).isEmpty()
        assert not labels() and not spaces.heading_slots and spaces.counts['Archive'] == 1
        assert (first.geometry(), regular[0].geometry()) == pane_boxes and first.isVisible() and regular[0].isVisible()
        assert (first._widget.page(), regular[0]._widget.page()) == native_pages and tabs.currentWidget() is first
        assert list(browser.widgets()) == order and not len(changes) and not len(moves)
        assert original == [(bar.isTabVisible(i), tab.data.pinned, spaces.name_of(tab)) for i, tab in enumerate(order)]

        # Preserve a real ordinary row at the seam across both reflows.
        anchor = regular[3]
        view.scroll_by(rect(anchor).top() - view.boundary() + 4)
        assert bar._zen_first_body_item() == (anchor, -4)
        run('space-toggle')
        assert bar._zen_first_body_item() == (anchor, -4) and spaces.names['Later']
        run('space-toggle')
        assert bar._zen_first_body_item() == (anchor, -4) and hit_row(loose)
        view.scroll_by(100000)
        assert hit_row(regular[-1]) and hit_row(loose) and not len(changes)
        view.scroll_by(-100000)
        run('set tabs.width 94')
        until(lambda: bar.width() == 94 and spaces.columns == 1, 'Single-column reflow did not finish')
        assert hit_row(loose) and rect(first).isEmpty() and hit_row(regular[1])
        run('set tabs.position right')
        assert rect(first).isEmpty() and hit_row(loose)
        run('set tabs.position left')
        run('set tabs.width 216')
        until(lambda: bar.width() == 216 and spaces.columns == 3, 'Wide rail did not return')

        run('split-focus')
        until(lambda: tabs.currentWidget() is regular[0] and hit_row(regular[0]), 'Ordinary representative not exposed')
        assert first.isVisible() and regular[0].isVisible() and rect(first).isEmpty() and spaces.section_collapsed
        run('space-focus Archive')
        assert not spaces.section_collapsed and spaces.focus_root == 'Archive' and labels() == {'Archive', 'Notes'}
        assert rect(loose).isEmpty() and rect(regular[0]).isEmpty() and tabs.currentWidget() is regular[0]
        run('space-unfocus')
        assert spaces.section_collapsed and hit_row(regular[0]) and hit_row(loose)
        run('space-toggle')
        run('space-focus Later')
        assert not spaces.section_collapsed and hit_row(tucked)
        run('space-toggle')
        assert spaces.focus_root is None and spaces.section_collapsed and rect(tucked).isEmpty()
        assert spaces.names['Later'] and tabs.currentWidget() is regular[0] and list(browser.widgets()) == order
        run('space-toggle Later')  # A path still edits its own fold while the section is closed.
        assert spaces.section_collapsed and not spaces.names['Later'] and rect(tucked).isEmpty()

        # Save during a temporary focused projection: only the durable full rail is restored.
        # A never-navigated blank has no Qt history entry on which qute stores
        # its pinned flag. Exercise session restore with two real filed documents.
        doc = report.parent / 'filed.html'
        doc.write_text('<title>Filed document</title>')
        for tab in (first, tucked):
            tab.load_url(QUrl.fromLocalFile(str(doc)))
        until(lambda: all(len(t.history) and tabs.page_title(tabs.indexOf(t)) == 'Filed document'
                          for t in (first, tucked)), 'Filed documents did not enter native history')
        run('space-focus Later')
        session = sessions.session_manager
        session.save('section', only_window=win.win_id)
        previous = set(objreg.window_registry)
        session.load('section', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - previous).pop()]
        rtabs = restored.tabbed_browser.widget
        rbar = rtabs.tab_bar()
        rrun = CommandRunner(restored.win_id).run
        outside = rtabs.currentWidget()
        assert not outside.data.pinned and restored._zen_spaces.section_collapsed and restored._zen_spaces.focus_root is None
        rrun('config-source')
        rrun('set tabs.show always')
        rs = restored._zen_spaces
        assert rs.section_collapsed and rtabs.currentWidget() is outside and not rs.heading_slots
        filed = [tab for tab in restored.tabbed_browser.widgets() if rs.name_of(tab)]
        assert len(filed) == 2 and all(rbar._zen_rail_rect(rtabs.indexOf(t)).isEmpty() for t in filed)
        rrun('space-toggle')
        assert not rs.section_collapsed and 'Later' in rs.heading_slots and rtabs.currentWidget() is outside
        assert not rbar._zen_rail_rect(rtabs.indexOf(next(t for t in filed if rs.name_of(t) == 'Later'))).isEmpty()
        report.write_text('Whole-section projection, native row hits, scroll reflow, mixed splits, focus and session reload passed.\nPASS\n')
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
