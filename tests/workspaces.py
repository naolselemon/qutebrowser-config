"""Exercise tab spaces and splits in a disposable, offline qutebrowser profile.

Run: python tests/workspaces.py [--config /path/to/config.py] [--capture out.png]
"""

import os
from pathlib import Path
from shlex import quote


def source_file(path):
    return 'config-source ' + quote(str(path))


def launch(script, description):
    import argparse
    import subprocess
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from tempfile import TemporaryDirectory
    from threading import Thread

    here = Path(script).resolve()
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('--config', type=Path, default=here.parents[1] / 'config/config.py')
    if here == Path(__file__).resolve():
        parser.add_argument('--capture', type=Path)
    args = parser.parse_args()
    conf = args.config.resolve()
    with TemporaryDirectory(prefix='qute-workspace-test-') as tmp:
        root = Path(tmp)
        site = root / 'site'
        site.mkdir()
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_OPENGL='software',
                   QT_QUICK_BACKEND='software', QUTE_WORKSPACE_TEST=tmp,
                   QUTE_TEST_CONFIG=str(conf), XDG_STATE_HOME=str(root / 'state'))
        # Loopback is implicitly exempt. Even a broken lazy restore cannot
        # contact an external host from the synthetic session below.
        env['QTWEBENGINE_CHROMIUM_FLAGS'] = (
            env.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --proxy-server=http://127.0.0.1:9')
        if getattr(args, 'capture', None):
            env['QUTE_TEST_CAPTURE'] = str(args.capture.resolve())
        # WebEngine's favicon database keys real page URLs; nothing leaves loopback.
        handler = partial(SimpleHTTPRequestHandler, directory=str(site))
        with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            env['QUTE_TEST_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                process = subprocess.run([
                    'qutebrowser', '--basedir', str(root / 'profile'), '--config-py', str(conf),
                    '--no-err-windows', '--override-restore', 'about:blank', ':' + source_file(here),
                ], text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, timeout=60)
            finally:
                server.shutdown()
                thread.join()
        report = root / 'report'
        text = report.read_text() if report.exists() else 'No test result.'
        if process.returncode or not text.endswith('PASS\n') or 'Traceback (most recent call last)' in process.stdout:
            raise SystemExit(text + '\n' + process.stdout)
        print(text, end='')


def until(fn, why, timeout=5):
    from time import monotonic
    from PyQt6.QtTest import QTest

    end = monotonic() + timeout
    while monotonic() < end:
        value = fn()
        if value:
            return value
        QTest.qWait(20)
    raise AssertionError(why)


def js(tab, code):
    result = []
    tab._widget.page().runJavaScript(code, result.append)
    until(lambda: bool(result), 'No JavaScript response')
    return result[0]


def rail_text(bar, *, body=False):
    """Record painted label centers; body lookups exclude the fixed station and pins."""
    from unittest.mock import patch
    from PyQt6.QtGui import QPainter
    from qutebrowser.qt.core import QPoint

    placements = []
    draw_text = QPainter.drawText

    def trace(painter, *args):
        if len(args) == 3 and hasattr(args[0], 'center') and isinstance(args[2], str):
            center = painter.boundingRect(*args).center()
            point = QPoint(round(center.x()), round(center.y()))
            if not painter.hasClipping() or painter.clipRegion().contains(point):
                placements.append((args[2], painter.worldTransform().map(point)))
        return draw_text(painter, *args)

    with patch.object(QPainter, 'drawText', trace):
        bar.grab()
    if body:
        seam = bar._zen_rail_viewport.boundary()
        return [(text, point) for text, point in placements if point.y() >= seam]
    return placements


def exercise():
    import traceback
    from html import escape
    from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPolygon
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QPoint, QSize, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QStyleOptionTab
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'

    def passed(note):
        with report.open('a') as out:
            print(note, file=out, flush=True)

    def rejects(command, runner):
        try:
            runner(command)
        except cmdutils.CommandError:
            return
        raise AssertionError('Expected error: ' + command)

    # Original field-guide marks, published by the fixture pages themselves.
    # Solid areas let us identify each *rendered* icon independently of Qt's API.
    marks = {
        'map': ('#347962', [(4, 23), (12, 11), (17, 18), (22, 10), (28, 23)]),
        'log': ('#a35345', [(6, 8), (14, 10), (16, 13), (18, 10), (26, 8), (26, 23), (18, 25), (16, 27), (14, 25), (6, 23), (6, 8)]),
        'tide': ('#42769a', [(4, 19), (10, 19), (14, 13), (18, 11), (17, 16), (21, 20), (28, 20)]),
        'sun': ('#bc7339', [(5, 21), (10, 21), (10, 17), (13, 13), (18, 13), (22, 17), (22, 21), (27, 21)]),
        'compass': ('#746297', [(9, 24), (13, 12), (23, 7), (19, 20), (9, 24)]),
        'leaf': ('#799046', [(7, 25), (12, 19), (10, 14), (14, 9), (25, 7), (23, 18), (18, 22), (12, 19), (20, 12)]),
        'cairn': ('#977252', [(5, 24), (27, 24), (23, 19), (9, 19), (12, 14), (20, 14), (17, 8), (15, 8)]),
        'river': ('#438b97', [(10, 5), (20, 10), (21, 13), (11, 17), (10, 20), (21, 26)]),
    }

    def publish(filename, html):
        stem = Path(filename).stem
        site = root / 'site'
        if stem not in marks:  # A separate local page with genuinely no favicon.
            file = root / filename
            file.write_text(html)
            return QUrl.fromLocalFile(str(file))
        color, vertices = marks[stem]
        image = QImage(32, 32, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(0, 0, 32, 32, 7, 7)
        painter.setPen(QPen(QColor('#fff6de'), 2.5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPolyline(QPolygon([QPoint(x, y) for x, y in vertices]))
        painter.end()
        assert image.save(str(site / (stem + '.png')))
        link = f'<link rel="icon" type="image/png" sizes="32x32" href="{stem}.png">'
        (site / filename).write_text(html.replace('</title>', '</title>' + link, 1))
        return QUrl(os.environ['QUTE_TEST_ORIGIN'] + '/' + filename)

    def paints_mark(rail, index, stem):
        rect = rail._zen_rail_rect(index)
        if rect.isEmpty():
            return False
        image = rail.grab(rect).toImage()
        color = QColor(marks[stem][0]).rgb()
        return any(image.pixel(x, y) == color for y in range(image.height()) for x in range(image.width()))

    def icon_image(rail, icon):
        assert not icon.isNull(), 'No artwork to render'
        pixmap = icon.pixmap(QSize(32, 32), rail.devicePixelRatioF())
        assert not pixmap.isNull(), 'Artwork did not render'
        return pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    def row_logo(rail, tab):
        option = QStyleOptionTab()
        rail.initStyleOption(option, rail._tab_widget().indexOf(tab))
        return icon_image(rail, option.icon)

    def doc(filename, title, kicker, intro, sections):
        css = '''*{box-sizing:border-box}html{background:#192126;color:#e9e7dd}body{max-width:44rem;margin:0 auto;padding:3.5rem 2.4rem;font:17px/1.6 sans-serif}small{color:#9fc8b8;letter-spacing:.15em;font:12px monospace}h1,h2{font-family:serif;font-weight:normal;line-height:1.15}h1{font-size:42px}p{max-width:42ch}hr{border:0;border-top:1px solid #485552;margin:2rem 0}input{border:0;border-bottom:1px solid #5d6a69;background:none;color:inherit;padding:5px 0;width:100%;font:inherit}section{min-height:8rem}'''
        html = (f'<!doctype html><meta charset="utf-8"><title>{escape(title)}</title><style>{css}</style>'
                f'<small>{escape(kicker)}</small><h1>{escape(title)}</h1><p>{escape(intro)}</p><hr>')
        for i, (heading, body) in enumerate(sections, 1):
            html += f'<section><small>0{i}</small><h2>{escape(heading)}</h2><p>{escape(body)}</p></section>'
        html += '<label>Margin note<input id="note"></label><div style="height:120vh"></div>'
        return publish(filename, html)

    try:
        w = next(iter(objreg.window_registry.values()))
        w.resize(1370, 860); w.show(); w.activateWindow()
        b = w.tabbed_browser
        tabs, bar = b.widget, b.widget.tab_bar()
        run = CommandRunner(w.win_id).run
        run('set tabs.show always')
        run('set messages.timeout 100')
        run('space-create Field Notes'); run('space-create Archive')
        rejects('space-create Field Notes', run)
        rejects('tab-split', run)
        assert w._zen_spaces.snapshot(b.widgets()) == [
            {'name': 'Field Notes', 'tabs': []}, {'name': 'Archive', 'tabs': []}]
        def click_heading(name, *, button=Qt.MouseButton.LeftButton):
            until(lambda: bar.isVisible() and not bar.geometry().isEmpty(), 'Rail not laid out')
            point = next((pt for label, pt in rail_text(bar, body=True) if label == name), None)
            assert point is not None, ('Missing painted folder', name)
            pos = bar.mapTo(w, point)
            QTest.mouseClick(w.windowHandle(), button, pos=pos)
            QTest.qWait(35)

        def check_regular_drag(obstacles):
            # Observe every move, not just the order after idle regrouping.
            before = list(b.widgets())
            selected = tabs.currentWidget()
            QTest.keyClick(w.windowHandle(), 'O', Qt.KeyboardModifier.ShiftModifier)
            cmd = until(lambda: getattr(w, '_zen_aurora', None) and w._zen_aurora.field,
                        'Shift+O did not open Aurora')
            until(cmd.hasFocus, 'The new-tab prompt did not receive focus')
            QTest.keyClicks(cmd, 'about:blank#foreground')
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
            until(lambda: tabs.count() == len(before) + 1, 'New foreground tab did not open')
            foreground = tabs.currentWidget()
            assert list(b.widgets()) == [*before[:-1], foreground, blank]
            tabs.setCurrentWidget(selected)
            run('open --related --bg about:blank#link')
            item = tabs.widget(len(before) - 1)
            assert list(b.widgets()) == [*before[:-1], item, foreground, blank]
            assert tabs.currentWidget() is selected
            b.close_tab(foreground)
            order = list(b.widgets())
            spaces = w._zen_spaces.snapshot(order)
            handle = w.windowHandle()
            left = Qt.MouseButton.LeftButton
            guide = bar._zen_rail_drop_guide
            row = lambda tab: bar._zen_rail_rect(tabs.indexOf(tab))
            moves = []
            def moved(src, dst):
                moves.append((src, dst))
            bar.tabMoved.connect(moved)
            try:
                for obstacle in obstacles:
                    src = bar.mapTo(w, row(item).center())
                    dst = bar.mapTo(w, obstacle)
                    QTest.mousePress(handle, left, pos=src)
                    QTest.mouseMove(handle, dst)
                    QTest.qWait(25)
                    assert not moves and not guide.isVisible(), ('Shelf accepted drag', obstacle, moves)
                    QTest.mouseRelease(handle, left, pos=dst)
                    QTest.qWait(25)
                    assert not moves and list(b.widgets()) == order
                # Leaving the shelf during the same gesture enables a legal drop.
                QTest.mousePress(handle, left, pos=src)
                QTest.mouseMove(handle, dst)
                dest = row(blank)
                dst = bar.mapTo(w, QPoint(dest.center().x(), dest.bottom() - 2))
                QTest.mouseMove(handle, dst)
                until(guide.isVisible, 'No legal drop guide')
                assert not moves and guide.geometry().top() >= dest.top()
                QTest.mouseRelease(handle, left, pos=dst)
                assert list(b.widgets()) == [*before, item] and len(moves) == 1
                assert tabs.currentWidget() is selected and w._zen_spaces.snapshot(b.widgets()) == spaces
            finally:
                bar.tabMoved.disconnect(moved)
                b.close_tab(item)

        blank = tabs.currentWidget()
        until(lambda: bar.isVisible() and bar.width() > 50 and bar.tabRect(0).height() > 80,
              'Empty folders not laid out')
        assert row_logo(bar, blank) == icon_image(bar, QApplication.windowIcon()), 'Wrong about:blank artwork'
        headings = dict(rail_text(bar))
        assert 'PINNED' not in headings and 'Spaces' in headings, (headings, bar.size(), bar.tabRect(0))
        click_heading('Archive')
        assert w._zen_spaces.names['Archive'] and not w._zen_spaces.names['Field Notes']
        assert tabs.currentWidget() is blank and tabs.count() == 1
        run('space-toggle Archive')
        check_regular_drag([headings['Spaces'], headings['Archive']])
        map_url = doc('map.html', 'Reading the contour', 'ATLAS   /   FIELD SHEET 04',
                      'Two lines mark the same height. Follow their spacing to see where the ridge steepens.',
                      [('Read the slope', 'Wide contours signal an easier traverse. Tight contours call for a closer look.'),
                       ('Find the saddle', 'Look for the lower ground between two summits.')])
        log_url = doc('log.html', 'Notes from the ridge', 'JOURNAL   /   ENTRY 12',
                      'The west face looked steeper on paper. The field notes put the map in perspective.',
                      [('09:40 · West shoulder', 'The paths fork at the limestone outcrop. We took the higher line.'),
                       ('11:15 · Summit', 'A windbreak sits just below the high point.')])
        left = b.tabopen(map_url, background=False); run('space-add Field Notes')
        right = b.tabopen(log_url, background=False); run('space-add Field Notes')
        loose = b.tabopen(map_url, background=False); run('tab-pin')  # same URL, different native tab
        QTest.qWait(100)
        for tab in [left, right, loose]:
            until(lambda: js(tab, '!!document.getElementById("note")'), 'Document failed to load')
        assert all(t.data.pinned for t in [left, right, loose])
        assert abs(tabs.indexOf(left) - tabs.indexOf(right)) == 1
        assert w._zen_spaces.name_of(left) == w._zen_spaces.name_of(right) == 'Field Notes'
        assert w._zen_spaces.name_of(loose) is None
        tabs.setCurrentWidget(left)
        rejects('tab-split ' + str(tabs.indexOf(loose) + 1), run)
        run('tab-split ' + str(tabs.indexOf(right) + 1)); QTest.qWait(180)
        s = w._zen_splits
        assert s.partner(left) is right and s.partner(right) is left
        assert s.is_visible(left) and s.is_visible(right) and left.isVisible() and right.isVisible()
        assert int(bar.isTabVisible(tabs.indexOf(left))) + int(bar.isTabVisible(tabs.indexOf(right))) == 1
        assert left.x() < right.x() and abs(left.width() - right.width()) <= 2
        assert left.geometry().intersected(right.geometry()).isEmpty()
        def tile(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def click(point, button=Qt.MouseButton.LeftButton):
            QTest.mouseClick(w.windowHandle(), button, pos=bar.mapTo(w, point))

        def check_four(group, *, loose):
            cells = [tile(tab) for tab in group]
            a, b_, c, d = cells
            assert not any(rect.isEmpty() for rect in cells)
            if loose:
                assert a.top() == b_.top() == c.top() and a.right() < b_.left() and b_.right() < c.left()
                assert d.left() == a.left() and d.right() == c.right() and d.top() > a.bottom()
                assert bar._zen_rail_index(QPoint(c.center().x(), d.center().y())) == tabs.indexOf(group[3])
                hole = QPoint((a.right() + b_.left()) // 2, a.center().y())
            else:
                assert all(prev.bottom() < row.top() and row.left() == a.left() and row.width() == a.width()
                           for prev, row in zip(cells, cells[1:]))
                hole = QPoint(a.left() // 2, b_.center().y())
            for tab in group[1:3]:
                click(tile(tab).center())
                assert tabs.currentWidget() is tab, 'Click selected the wrong native page'
            assert bar._zen_rail_index(hole) == -1
            count = tabs.count()
            click(hole); click(hole, Qt.MouseButton.MiddleButton)
            assert tabs.currentWidget() is group[2] and tabs.count() == count

        extras = []
        loose_group, filed_group = [loose], [next(t for t in (left, right) if not tile(t).isEmpty())]
        for stem, title, folder in [
                ('tide', 'Tide tables', None), ('sun', 'Sun almanac', None),
                ('compass', 'Bearings', None), ('leaf', 'Leaves', 'Field Notes'),
                ('cairn', 'Trail cairns', 'Field Notes'), ('river', 'Watercourses', 'Field Notes'),
                ('ledger', 'Ledger', 'Archive')]:
            url = publish(stem + '.html', f'<!doctype html><title>{title}</title><h1>{title}</h1>')
            tab = b.tabopen(url, background=False)
            if stem == 'ledger':
                until(lambda: tab._widget.page().title() == title, 'Iconless document not loaded')
                document_logo = row_logo(bar, tab)
            run('space-add ' + folder if folder else 'tab-pin')
            extras.append((tab, stem))
            if folder != 'Archive':
                (filed_group if folder else loose_group).append(tab)
        ledger = extras[-1][0]
        until(lambda: ledger._widget.page().title() == 'Ledger', 'Iconless document not loaded')
        assert ledger._widget.page().icon().isNull()
        # The fourth loose pin wraps to a full row. Filed pins stay in a list.
        run('set tabs.width 218')
        until(lambda: bar.width() == 218 and w._zen_spaces.columns == 3, 'Compact shelf did not reflow')
        for group in (loose_group, filed_group):
            group.sort(key=tabs.indexOf)
            check_four(group, loose=group is loose_group)
        assert tile(ledger).left() == tile(filed_group[0]).left()
        assert tile(ledger).top() > tile(filed_group[-1]).bottom() > tile(loose_group[-1]).bottom()

        # Drag horizontally from column three into the leading half of column two.
        first, second, third, fourth = loose_group
        selected = tabs.currentWidget()
        src = bar.mapTo(w, tile(third).center())
        dst = bar.mapTo(w, QPoint(tile(second).left() + tile(second).width() // 4, tile(second).center().y()))
        handle = w.windowHandle()
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=src)
        QTest.mouseMove(handle, dst)
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=dst)
        assert sorted(loose_group, key=tabs.indexOf) == [first, third, second, fourth]
        assert tabs.currentWidget() is selected
        run('set tabs.width 280')
        until(lambda: bar.width() == 280 and tile(fourth).width() > 2 * tile(first).width(),
              'Fourth pin did not keep its own row on a wide rail')
        tabs.setCurrentWidget(left)
        QTest.mouseMove(handle, left.mapTo(w, QPoint(30, 40)))
        until(lambda: s.is_visible(left) and s.is_visible(right), 'Split not visible for capture')
        for tab, stem in [(loose, 'map'), *extras[:-1]]:
            until(lambda: paints_mark(bar, tabs.indexOf(tab), stem), 'Wrong painted page icon: ' + stem)
        # Probe only the favicon well, not the newly visible Ledger title.
        image = bar.grab(tile(ledger)).toImage()
        mid = image.rect().center()
        mid.setX(round(16 * image.devicePixelRatio()))
        radius = round(6 * image.devicePixelRatio())
        tones = [image.pixelColor(x, y).lightness() for x in range(mid.x() - radius, mid.x() + radius + 1)
                 for y in range(mid.y() - radius, mid.y() + radius + 1)]
        assert max(tones) - min(tones) > 24, 'Iconless tile has no visible fallback'
        passed('Loose pins wrap at three, filed pins stack; click, gutters, horizontal reorder, site icons and fallback match.')
        text = dict(rail_text(bar))
        assert 'L' not in text, 'The iconless Ledger pin painted its title initial'
        assert 'PINNED' not in text and tile(loose).bottom() < text['Spaces'].y()
        assert text['Spaces'].y() < text['Field Notes'].y() < text['Archive'].y()
        blank_address = f'{tabs.indexOf(blank) + 1:02}'
        assert bar.tabRect(tabs.indexOf(blank)).contains(text[blank_address])
        check_regular_drag([text['Archive'], text['Spaces'], tile(loose).center(), QPoint(bar.width() // 2, 0)])
        passed('Regular drags cannot enter pins, empty or populated folders, or the top gutter; legal drops still reorder.')
        capture = os.environ.get('QUTE_TEST_CAPTURE')
        if capture:
            QTest.qWait(500)  # Let the real folder-created toasts expire.
            assert w.grab().save(capture)
        for tab, marker in ((left, 'west'), (right, 'east')):
            js(tab, f'window.marker="{marker}";document.querySelector("input").value="{marker}"')
        pages = [t._widget.page() for t in [left, right]]
        # Click the heading above the visible representative, not a native tab.
        expanded = tile(blank).top()
        count = tabs.count()
        click_heading('Field Notes', button=Qt.MouseButton.MiddleButton)
        assert tabs.count() == count and not w._zen_spaces.names['Field Notes']
        click_heading('Field Notes')
        folded = tile(blank).top()
        assert all(tile(t).isEmpty() for t in (*filed_group, left, right))
        assert not tile(ledger).isEmpty() and all(not tile(t).isEmpty() for t in loose_group)
        assert folded < expanded and w._zen_spaces.names['Field Notes']
        assert bar.tabRect(tabs.indexOf(blank)).contains(dict(rail_text(bar))[blank_address])
        assert s.is_visible(left) and s.is_visible(right) and tabs.currentWidget() is left
        assert [t._widget.page() for t in (left, right)] == pages
        if capture:
            path = Path(capture)
            assert w.grab().save(str(path.with_name(path.stem + '-folded' + path.suffix)))
        click_heading('Field Notes')
        assert tile(blank).top() == expanded and not w._zen_spaces.names['Field Notes']
        assert all(not tile(t).isEmpty() for t in filed_group)
        for tab, _ in reversed(extras):
            b.close_tab(tab)
        until(lambda: tabs.count() == 4 and not tile(loose).isEmpty(), 'Temporary pins not removed')
        passed('Clicking the same heading folds and unfolds its rows without switching, closing, or rebuilding either pane.')
        divider = s.chrome
        grab = QPoint(left.width() + divider.GAP // 2, divider.height() // 2)
        QTest.mousePress(divider, Qt.MouseButton.LeftButton, pos=grab)
        QTest.mouseMove(divider, QPoint(grab.x() + 80, grab.y()))
        QTest.mouseRelease(divider, Qt.MouseButton.LeftButton, pos=QPoint(grab.x() + 80, grab.y()))
        assert left.width() > right.width() + 100
        QTest.mouseDClick(divider, Qt.MouseButton.LeftButton, pos=QPoint(left.width() + 3, grab.y()))
        assert abs(left.width() - right.width()) <= 2
        passed('Named spaces, empty folder, loose pins, single native rail entry and equal-width live panes.')

        # A real pointer press in the other pane must switch native command targets.
        pos = right.mapTo(w, QPoint(right.width() // 2, right.height() // 2))
        QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
        until(lambda: tabs.currentWidget() is right, 'Click did not select the right native tab')
        run('scroll-page 0 1'); until(lambda: js(right, 'scrollY') > 100, 'Wrong scroll target')
        assert js(left, 'scrollY') == 0
        run('split-focus'); assert tabs.currentWidget() is left
        rejects('tab-unload ' + str(tabs.indexOf(right) + 1), run)
        run('tab-next'); assert tabs.currentWidget() not in (left, right)
        assert not s.is_visible(left) and not s.is_visible(right)
        run('pinned-tab-focus 2')
        assert tabs.currentWidget() in (left, right)  # loose pin is the first visible entry
        tabs.setCurrentWidget(right); QTest.qWait(80)
        assert s.is_visible(left) and s.is_visible(right)
        passed('Pointer focus, keyboard focus, independent scrolling, visible-pane sleep protection and one-stop traversal.')

        # Test a real session reload: same URLs in different folders cannot be keys.
        click_heading('Field Notes')
        assert w._zen_spaces.names['Field Notes']
        saved = sessions.session_manager
        saved.save('workspace-test', only_window=w.win_id)
        old_windows = set(objreg.window_registry)
        saved.load('workspace-test', temp=True)
        w2 = objreg.window_registry[(set(objreg.window_registry) - old_windows).pop()]
        b2 = w2.tabbed_browser
        restored = b2.widgets()
        assert w2._zen_spaces.snapshot(restored) == w._zen_spaces.snapshot(b.widgets())
        assert w2._zen_spaces.names['Field Notes']
        assert w2._zen_splits.snapshot(restored) == s.snapshot(b.widgets())
        pair = next(t for t in restored if w2._zen_splits.partner(t) is not None)
        mate = w2._zen_splits.partner(pair)
        assert hasattr(pair, '_pinned_restore') and hasattr(mate, '_pinned_restore')
        sleeping = next(t for t in restored if t.data.pinned and w2._zen_spaces.name_of(t) is None)
        rail2 = b2.widget.tab_bar()
        until(lambda: paints_mark(rail2, b2.widget.indexOf(sleeping), 'map'),
              f'Restored pin lost site mark (saved image: {"zen-pin-png" in sleeping._pinned_restore}, '
              f'native icon: {not rail2.tabIcon(b2.widget.indexOf(sleeping)).isNull()})')
        assert hasattr(sleeping, '_pinned_restore') and sleeping._widget.page().url() != map_url
        b2.widget.setCurrentWidget(pair); QTest.qWait(120)
        assert w2._zen_splits.is_visible(pair) and w2._zen_splits.is_visible(mate)
        assert not hasattr(pair, '_pinned_restore') and not hasattr(mate, '_pinned_restore')
        until(lambda: js(mate, '!!document.querySelector("input")'), 'Restored peer never loaded')
        w2.close(); w.activateWindow(); QTest.qWait(80)
        run('config-source'); QTest.qWait(100)
        run('set tabs.show always')
        assert w._zen_splits.partner(left) is right
        assert w._zen_spaces.names['Field Notes']
        click_heading('Field Notes')
        assert not w._zen_spaces.names['Field Notes']
        assert [t._widget.page() for t in [left, right]] == pages
        run('split-separate'); assert all(bar.isTabVisible(tabs.indexOf(t)) for t in [left, right])
        assert [js(t, '[window.marker,document.querySelector("input").value]') for t in [left, right]] == [['west','west'],['east','east']]
        passed('Native save/restore, duplicate URLs, lazy pair wake-up, hot config reload and separation without page reload.')

        # Leave room for all fifteen filed rows plus both folder headers.
        w.resize(w.width(), 1120)
        many = []
        for _ in range(15):
            many.append(b.tabopen(background=False)); run('space-add Archive')
        QTest.qWait(80)
        positions = sorted(tabs.indexOf(t) for t in many)
        assert positions == list(range(positions[0], positions[0] + len(many)))
        tabs.setCurrentWidget(many[0])
        click_heading('Archive')
        assert w._zen_spaces.names['Archive'] and all(tile(t).isEmpty() for t in many)
        click_heading('Archive')
        assert not w._zen_spaces.names['Archive'] and all(not tile(t).isEmpty() for t in many)
        assert len({tile(t).top() for t in many}) == len(many)
        tabs.setCurrentWidget(many[-1])
        run('space-remove'); assert many[-1].data.pinned
        run('space-delete Archive'); assert all(t.data.pinned for t in many) and all(t in b.widgets() for t in many)
        tabs.setCurrentWidget(left); run('tab-split')
        assert w._zen_splits.partner(left) is right
        run('space-remove')
        assert all(t.data.pinned and w._zen_spaces.name_of(t) is None for t in (left, right))
        run('space-add Field Notes')
        assert all(w._zen_spaces.name_of(t) == 'Field Notes' for t in (left, right))
        b.close_tab(right); QTest.qWait(100)
        assert w._zen_splits.partner(left) is None and bar.isTabVisible(tabs.indexOf(left)) and js(left,'window.marker')=='west'
        passed('Fifteen pins in one space, remove/delete without closing, moving a pair together, survivor intact after closing its mate.')
        # Fold the pins out of view. The visible, two-digit address must still
        # select the intended regular tab, even after a move and close.
        for pin in [t for t in b.widgets() if t.data.pinned and w._zen_spaces.name_of(t) is None]:
            tabs.setCurrentWidget(pin)
            run('space-add Field Notes')
        run('space-toggle Field Notes')
        assert 'PINNED' not in dict(rail_text(bar))
        target = b.tabopen(map_url, background=False)
        spare = b.tabopen(log_url, background=False)
        tabs.setCurrentWidget(target)
        run('tab-move +')
        b.close_tab(spare)
        tabs.setCurrentWidget(blank)
        QTest.qWait(100)
        until(lambda: paints_mark(bar, tabs.indexOf(target), 'map'), 'Regular row lost the site favicon')
        row = bar.tabRect(tabs.indexOf(target))
        address, = [int(label) for label, point in rail_text(bar) if label.isdigit() and row.contains(point)]
        assert address >= 10
        run(f'tab-split {address}')
        assert w._zen_splits.partner(blank) is target
        passed('Painted regular-tab numbers target the right page after folding, moving and closing tabs.')
        run('open --private about:blank')
        private = until(lambda: next((win for win in objreg.window_registry.values()
                                      if win.is_private), None), 'Private window not created')
        private_run = CommandRunner(private.win_id).run
        private_run('space-create Private notes'); private_run('space-add Private notes')
        private_left = private.tabbed_browser.widget.currentWidget()
        private_right = private.tabbed_browser.tabopen(map_url, background=False)
        private_run('space-add Private notes'); private_run('tab-split')
        assert private._zen_splits.partner(private_left) is private_right
        assert private_left._widget.page().profile().isOffTheRecord()
        assert saved._save_all(only_window=private.win_id)['windows'] == []
        assert all(row['name'] != 'Private notes' for row in w._zen_spaces.snapshot(b.widgets()))
        private.close()
        passed('Private split panes stay in the private profile; normal sessions exclude the folder and both pages.')

        # Round-trip a real regular-tab session record. Also give its saved
        # first-party image to a known platform, where it must beat the bundle.
        regular = saved._save_tab(target, False)
        github = 'https://github.com/'
        branded_pin = github + 'custom-pin'
        branded_row = github + 'custom-row'
        lookalike = 'https://github.com.example.invalid/'
        other = 'https://unrelated.invalid/'
        internal = 'qute://version/'
        file_url = QUrl.fromLocalFile(str(root / 'report.txt')).toString()

        def record(url, title, *, pinned=False):
            return {'history': [{'url': url, 'title': title, 'active': True, 'pinned': pinned}]}

        records = [record('about:blank', 'Blank'), regular,
                   regular | record(branded_pin, 'Repository pin', pinned=True),
                   regular | record(branded_row, 'Repository row'),
                   record(github, 'Repository'), record(lookalike, 'Impostor'),
                   record(other, 'Weather'), record(file_url, 'Report'), record(internal, 'Version')]
        old_windows = set(objreg.window_registry)
        saved._load_window({'tabs': records, 'geometry': bytes(w.saveGeometry())})
        logos = objreg.window_registry[(set(objreg.window_registry) - old_windows).pop()]
        view = logos.tabbed_browser.widget
        rail = view.tab_bar()
        expected = [r['history'][0]['title'] for r in records if not r['history'][0].get('pinned')]
        assert [view.page_title(i) for i in range(view.count()) if not view.widget(i).data.pinned
                and hasattr(view.widget(i), '_pinned_restore')] == expected[1:]
        assert not hasattr(view.currentWidget(), '_pinned_restore'), 'Restore did not select the saved blank'
        sleepers = {entry['url']: tab for tab in logos.tabbed_browser.widgets()
                    for entry in getattr(tab, '_pinned_restore', {}).get('history', []) if entry.get('active')}
        assert sleepers.keys() == {map_url.toString(), branded_pin, branded_row, github, lookalike,
                                   other, file_url, internal}, ('Expected sleeping pages', sleepers.keys())
        for url in (github, lookalike, other, file_url, internal):
            assert rail.tabIcon(view.indexOf(sleepers[url])).isNull(), ('Fallback became a native favicon', url)
        expected_github = QIcon(str(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos/github.com.png'))
        github_logo = row_logo(rail, sleepers[github])
        assert github_logo == icon_image(rail, expected_github), 'Wrong GitHub artwork'
        globe = row_logo(rail, sleepers[other])
        assert row_logo(rail, sleepers[lookalike]) == globe != github_logo, (
            'A lookalike domain must have the generic web icon')
        assert row_logo(rail, sleepers[file_url]) == document_logo != globe, (
            'File icon should be a document, independent of title and distinct from the web icon')
        assert row_logo(rail, sleepers[internal]) == icon_image(rail, QApplication.windowIcon())
        for url in (map_url.toString(), branded_row, branded_pin):
            until(lambda: paints_mark(rail, view.indexOf(sleepers[url]), 'map'), 'Lost first-party favicon: ' + url)
        assert all(hasattr(t, '_pinned_restore') and t._widget.page().url() != QUrl(url)
                   for url, t in sleepers.items()), 'Rendering artwork woke a sleeping tab'
        if capture:
            local = sleepers[map_url.toString()]
            view.setCurrentWidget(local)  # Only the loopback field guide is ever awakened.
            until(lambda: js(local, '!!document.getElementById("note")'), 'Field guide did not load')
            assert logos.grab().save(str(path.with_name(path.stem + '-logos' + path.suffix)))
        logos.close()
        passed('Regular and pinned rows retain site artwork; sleeping GitHub, a lookalike, documents and internal pages have distinct offline logos.')
        passed('PASS')
    except BaseException:
        passed(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():  # qutebrowser :config-source context
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
