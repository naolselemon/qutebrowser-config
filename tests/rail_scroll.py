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
    from unittest.mock import patch
    from PyQt6.QtGui import QPainter
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QPointF, Qt, QTimer, QUrl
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

        def compass():
            return next((b for b in bar.findChildren(QToolButton)
                         if b.isVisible() and b.accessibleName() == 'Return to current tab'), None)

        assert scroll_handle() is None, 'A single tab got a scrollbar'

        # No extra web engines need to load a page. Unique real QIcons let us
        # locate a tab on the actual rendered surface, independently of both
        # the native and custom geometry/hit-test implementations.
        pages = [tabs.currentWidget()] + [browser.tabopen(background=True, idx=tabs.count()) for _ in range(43)]
        loose, filed, first, last = pages[0], pages[2], pages[3], pages[-1]
        for tab in pages[:3]:
            tab.set_pinned(True)
        spaces.restore([{'name': 'Index', 'tabs': []}, {'name': 'Filed', 'tabs': [1, 2]}], pages)
        tabs.setCurrentWidget(loose)
        QTest.qWait(75)
        patterns, icons = {}, {}
        for n, tab in enumerate(pages):
            color = QColor(229, 25 + n * 5, 113)
            pixmap = QPixmap(20, 20)
            pixmap.fill(color)
            icons[tab] = QIcon(pixmap)
            bar.setTabIcon(tabs.indexOf(tab), icons[tab])
            patterns[tab] = bytes((*color.getRgb()[:3], 255))

        def frame():
            return bar.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)

        def marks(*items):
            image = frame()
            # Look for the actual tab, not its duplicate favicon in the return button.
            if (cue := compass()) is not None:
                p = QPainter(image)
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                p.fillRect(cue.geometry(), Qt.GlobalColor.transparent)
                p.end()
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

        view = bar._zen_rail_viewport

        def label(text):
            return next((p for name, p in rail_text(bar, body=True) if name == text and bar.rect().contains(p)), None)

        def stations():
            labels = [(name, p) for name, p in rail_text(bar)
                      if view.cabinet_top() <= p.y() < view.boundary()]
            return sorted(labels, key=lambda entry: entry[1].x())

        def root_title():
            return next((p for name, p in stations() if name == 'Spaces'), None)

        def path_labels():
            labels = [(name, p) for name, p in stations() if not name.isdecimal()]
            assert not labels or max(p.y() for _, p in labels) - min(p.y() for _, p in labels) <= 2, labels
            return tuple(name for name, _ in labels)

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
        title, heading = root_title(), label('Filed')
        assert [name for name, _ in stations()] == ['Spaces', '02']
        changes = []
        tabs.currentChanged.connect(changes.append)
        # Hit the trailing chevron through the actual window, not button.click().
        # Loose pins stay fixed and the ordinary rows fill the released space.
        disclosure = next(b for b in bar.findChildren(QToolButton) if b.accessibleName() == 'Collapse Spaces')
        click(disclosure.geometry().center())
        assert disclosure.isChecked() and disclosure.accessibleName() == 'Expand Spaces'
        assert mark(loose) == pin and mark(filed) is None and label('Filed') is None
        assert root_title() == title and mark(first).y() < row.y() and not changes
        QTest.keyClick(disclosure, Qt.Key.Key_Space)
        assert not disclosure.isChecked() and disclosure.accessibleName() == 'Collapse Spaces'
        assert marks(loose, filed, first) == [pin, tile, row] and label('Filed') == heading and not changes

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
        assert mark(last) and mark(loose) == pin and root_title() == title
        move(start)
        QTest.mouseRelease(window.windowHandle(), left, pos=bar.mapTo(window, start))
        assert mark(first) == row and not changes and list(browser.widgets()) == pages
        wheel(start, pixels=-6, receiver=grip)
        assert row.y() - mark(first).y() >= 84, 'Wheel over the handle lost the fast sidebar swipe'
        wheel(start, pixels=6, receiver=grip)
        move(pin)

        # Real Qt trackpad phases over a fixed pin. Even a small displacement
        # moves the folder heading, filed pin and regular row by the same amount.
        wheel(pin, phase=Qt.ScrollPhase.ScrollBegin)
        wheel(pin, pixels=-2, phase=Qt.ScrollPhase.ScrollUpdate)
        wheel(pin, phase=Qt.ScrollPhase.ScrollEnd)
        until(lambda: mark(first) != row, 'Pixel scrolling did not move the body')
        QTest.qWait(250)
        p, t, r = marks(loose, filed, first)
        shift = row.y() - r.y()
        assert shift > 0 and t.y() == tile.y() - shift and label('Filed').y() == heading.y() - shift
        assert p == pin and root_title() == title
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
        changes.clear()
        pitch = mark(pages[4]).y() - row.y()
        def painted_offset():
            # A fast notch can take the original icon completely out of view.
            # Read a fully visible ordinary icon instead of tracking a single row.
            probe = QPoint(row.x(), bar.height() - 30)
            index = bar._zen_rail_index(probe)
            assert index >= tabs.indexOf(first), 'No ordinary tab at probe'
            return row.y() + (index - tabs.indexOf(first)) * pitch - mark(tabs.widget(index)).y()
        origin = painted_offset()
        wheel(title, angle=-120)
        samples = set()
        for _ in range(32):
            QTest.qWait(10)
            samples.add(painted_offset())
        assert len(samples) > 1 and max(samples) > origin, ('Wheel notch did not animate', samples)
        assert mark(loose) == pin and root_title() == title and not changes

        # Reverse an in-flight burst before Qt can paint the queued notches.
        # The first changed frame must move with the new input, in either direction.
        for sign in (1, -1):
            y = painted_offset()
            wheel(title, angle=sign * 60)
            until(lambda: painted_offset() != y, 'Initial wheel motion never started')
            for _ in range(3):
                wheel(title, angle=sign * 120)
            turn_y = painted_offset()
            wheel(title, angle=-sign * 60)

            def reversed_frame():
                distance = sign * (painted_offset() - turn_y)
                assert distance >= 0, 'Rail continued in the old direction after reversal'
                return distance > 0

            until(reversed_frame, 'Rail did not reverse')
        assert not changes and mark(loose) == pin

        # Park a regular tab at known distances from the fold using actual
        # trackpad input. Compare ink, not internal animation state.
        resume = view.offset
        wheel(title, pixels=10000)
        until(lambda: mark(first) == row, 'Top-edge stretch did not return to the original row')
        home = mark(first)
        seam = view.boundary()
        assert home is not None
        inlet_strip = (home.x() - 12, seam - 10, 36, 28)
        def pose(distance):
            grip.setValue(home.y() - seam - distance)
            return frame().copy(*inlet_strip)

        entering, tucked, gone = (pose(d) for d in (1, -8, -18))
        accent = QColor(window._zen_theme_palette['accent'])

        def thread_center(image):
            ink = []
            for y in range(image.height()):
                for x in range(image.width()):
                    pixel = image.pixelColor(x, y)
                    if pixel != gone.pixelColor(x, y) and max(abs(a - b) for a, b in
                            zip(pixel.getRgb()[:3], accent.getRgb()[:3])) < 32:
                        ink.append((x, y))
            assert ink, 'The incoming connector vanished before reaching the inlet'
            return tuple(sum(axis) / len(ink) for axis in zip(*ink))

        arriving, docking = thread_center(entering), thread_center(tucked)
        assert docking[1] < arriving[1] - 3, ('Connector did not climb under the header', arriving, docking)
        assert pose(-8) == tucked and pose(1) == entering, 'Thread did not retrace the same painted positions'
        assert mark(loose) == pin and root_title() == title and not changes
        pose(-8)
        subprocess.run(MOTION + ['false'], check=True)
        until(lambda: not window._zen_desktop_animations().enabled, 'Reduced motion was not delivered')
        assert frame().copy(*inlet_strip) != tucked, 'Disabling motion left the thread on screen'
        grip.setValue(resume)
        before = painted_offset()
        wheel(title, angle=120)
        immediate = painted_offset()
        QTest.qWait(120)
        assert immediate < before and immediate == painted_offset(), 'Reduced wheel motion did not snap'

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
        assert mark(loose) == pin and root_title() == title and not changes
        click(point)
        assert tabs.currentWidget() is last
        run(f'bind <F6> tab-focus {tabs.indexOf(first) + 1}')
        run(f'bind <F7> tab-focus {tabs.indexOf(last) + 1}')
        steady_key(Qt.Key.Key_F6, first)
        assert mark(first).y() > title.y()
        steady_key(Qt.Key.Key_F7, last)
        assert mark(loose) == pin and mark(first) is None

        # Four consecutive empty folders provide four known item centers
        # without selecting a tab. Continue into ordinary rows past the pile's
        # capacity: new pages should still slip behind the existing edges.
        names = ('Elm', 'Ash', 'Yew', 'Oak')
        spaces.restore([{'name': name, 'tabs': []} for name in names], pages)
        wheel(title, pixels=10000)
        seam, top = view.boundary(), view.cabinet_top()
        centers = [label(name).y() - seam for name in names]
        regular = [mark(tab).y() - seam for tab in (first, pages[4])]
        step = (centers[1] - centers[0]) // 4
        pin_at_home, title_at_home = mark(loose), root_title()
        travel = grip.setValue

        def backing():
            return frame().copy(0, top, bar.width(), 16)

        # Reduced motion holds each completed sheet for the whole next item.
        # Count changed pixels relative to home: merely recoloring a single
        # edge must not stand in for progressively accumulating more paper.
        base = backing()
        settled = []
        for center in centers:
            travel(center - step)
            layer = backing()
            travel(center + step)
            assert backing() == layer, 'Reduced motion still interpolates a page'
            settled.append(layer)
        footprint = [sum(image.pixel(x, y) != base.pixel(x, y)
                         for x in range(base.width()) for y in range(base.height())) for image in settled]
        assert footprint[0] == 0 < footprint[1] < footprint[2] < footprint[3], footprint
        # Both the front and the accumulating sheets have a raised index tab
        # at the top left, rather than a straight slab with a dangling foot.
        def skyline(image, x):
            return next(y for y in range(image.height()) if image.pixel(x, y) != image.pixel(4, y))

        crest, shoulder = base.width() // 5, base.width() * 2 // 3
        for image in (base, settled[-1]):
            assert skyline(image, crest) + 4 <= skyline(image, shoulder), 'No upright folder silhouette'
        assert skyline(settled[-1], crest) < skyline(base, crest), 'Upper tabs did not accumulate'
        # A single growing slab also covers more pixels. Distinct paper rims
        # alternate light and dark across a vertical cut through the pile.
        column = [settled[-1].pixelColor(base.width() // 2, y).lightness() for y in range(base.height())]
        slopes = [b > a for a, b in zip(column, column[1:]) if a != b]
        assert sum(a != b for a, b in zip(slopes, slopes[1:])) >= 3, ('No distinct stacked rims', column)

        travel(0)
        subprocess.run(MOTION + ['true'], check=True)
        until(lambda: window._zen_desktop_animations().enabled, 'Backing motion was not enabled')
        changes.clear()
        move(QPoint(bar.width() + 20, seam))  # Compare paper ink, not station hover.
        # End where the independently measured moving flap starts, not at
        # its old resting rim. The labels, buttons and station dots stay fixed.
        station_face = frame().copy(12, top + 16, bar.width() - 24, seam - 10 - (top + 16))
        pins_at_home = frame().copy(0, 0, bar.width(), top)
        # Measure the actual ink between the front edge and connector. Both
        # words need paper above and below, and room at the outside edges.
        mid = station_face.width() // 2
        face_paper = station_face.pixel(mid, 2)
        track_y = next(y for y in range(3, station_face.height())
                       if station_face.pixel(mid, y) != face_paper)
        for xs in (range(mid), range(mid, station_face.width())):
            glyph_pixels = [(x, y) for y in range(2, track_y - 4) for x in xs
                            if station_face.pixel(x, y) != face_paper]
            assert glyph_pixels, 'Missing header label'
            assert all(6 <= x < station_face.width() - 6 and 3 <= y <= track_y - 7
                       for x, y in glyph_pixels), 'Header label crowds the paper edge or track'
        # In a four-folder cabinet the count has four separate ink marks
        # opposite the origin station. Sample above/below the connector line.
        def dot_runs(y):
            background = station_face.pixel(station_face.width() // 2, y)
            occupied = [station_face.pixel(x, y) != background
                        for x in range(station_face.width() // 2, station_face.width())]
            return sum(on and (i == 0 or not occupied[i - 1]) for i, on in enumerate(occupied))

        assert 4 in [dot_runs(y) for y in range(track_y - 2, track_y + 3)], 'Missing station dots below count'
        # A passing row parts the straight lower edge only at the rail.
        # Label, station targets and the far end of the edge stay put.
        paper = QColor(window._zen_theme_palette['lighter_background']).rgba()

        def lip(image):
            return [next(y for y in range(seam - 10, seam + 6) if image.pixel(x, y) != paper)
                    for x in range(14, bar.width() - 14)]

        closed_profile = lip(frame())
        assert min(closed_profile) == max(closed_profile), 'Resting edge is not straight'
        clearance = (centers[1] - centers[0] + 1) // 2
        late = clearance - 3
        positions = [0, *(center + dx for center in centers + regular
                          for dx in (-step, 0, step, late, clearance))]
        outward, profiles = {}, {}
        for position in positions:
            travel(position)
            image = frame()
            outward[position] = image.copy(0, top, bar.width(), base.height())
            assert mark(loose) == pin_at_home and root_title() == title_at_home
            assert image.copy(0, 0, bar.width(), top) == pins_at_home
            current_face = image.copy(12, top + 16, station_face.width(), station_face.height())
            assert current_face == station_face, 'Opening the flap shifted the header'
            profiles[position] = lip(image)
        for center in centers + regular:
            opened = profiles[center]
            crest = min(opened)
            throat = [x + 14 for x, y in enumerate(opened) if y == crest]
            mouth_x = (throat[0] + throat[-1]) / 2
            assert opened[-len(opened) // 2:] == closed_profile[-len(opened) // 2:], 'Whole edge moved'
            assert max(opened) - crest >= 4 and abs(inlet_strip[0] + docking[0] - mouth_x) < 4, (
                'Flap missed the incoming rail', mouth_x, docking)
            col = round(mouth_x) - 14
            assert opened[col] + 7 <= closed_profile[col], 'Closed tab did not lift clear of the row'
            assert opened[col] < profiles[center - step][col] < closed_profile[col], 'Flap snapped open'
            assert all(abs(b - a) <= 2 for a, b in zip(opened, opened[1:])), 'Jagged shoulder'
            if center in centers:
                assert opened[col] < profiles[center + late][col] < closed_profile[col], 'Flap snapped shut'
                assert profiles[center + clearance] == closed_profile, 'Flap did not reseat after the row passed'
        for n, center in enumerate(centers[:3]):
            assert any(outward[center + dx] not in settled[n:n + 2] for dx in (-step, 0, step)), (
                'A page appeared all at once instead of sliding in', names[n])
        for center in regular:
            assert any(outward[center + dx] != outward[center] for dx in (-step, step)), (
                'Deep ordinary rows stopped moving the backing', center)
        for position in reversed(positions):
            travel(position)
            assert backing() == outward[position], ('Page edges did not retrace', position)
            assert lip(frame()) == profiles[position], ('Flap did not retrace the same opening', position)
        assert mark(first).y() == seam + regular[0] and not changes and tabs.currentWidget() is last

        # Keep the same ordinary row halfway through the inlet. Its folded
        # face and the projected rows must not jump when the mouth goes flat.
        def closes_in_place():
            marker = mark(pages[5])
            assert marker is not None
            until(lambda: lip(frame()) == closed_profile, 'Inlet stayed open over a parked tab')
            assert mark(pages[5]) == marker, 'Closing the inlet moved the rail'

        travel(regular[0])
        assert lip(frame()) == profiles[regular[0]]
        closes_in_place()
        for delta in (-1, 1):
            wheel(title, phase=Qt.ScrollPhase.ScrollBegin)
            assert lip(frame()) == closed_profile, 'An empty wheel phase opened the inlet'
            wheel(title, pixels=delta, phase=Qt.ScrollPhase.ScrollUpdate)
            assert min(lip(frame())) < min(closed_profile), 'Restarting pixel scroll did not open the inlet'
            wheel(title, phase=Qt.ScrollPhase.ScrollEnd)
            closes_in_place()
        grip.setValue(grip.value() + 1)
        assert min(lip(frame())) < min(closed_profile), 'A scrollbar seek left the inlet shut'
        closes_in_place()
        wheel(title, angle=1)  # Keep the destination inside the same row, away from the fold's gap.
        until(lambda: min(lip(frame())) < min(closed_profile), 'Wheel glide left the inlet shut')
        until(lambda: lip(frame()) == closed_profile, 'Inlet stayed open after the wheel glide')
        travel(0)
        subprocess.run(MOTION + ['false'], check=True)
        until(lambda: not window._zen_desktop_animations().enabled, 'Backing motion was not disabled')
        travel(centers[0])
        assert lip(frame()) == closed_profile, 'Reduced motion unfolded the flap'
        travel(0)

        # Use painted coordinates, not tab indices: several pins can share a
        # row, and an empty folder can share a native band with another heading.
        spaces.restore([{'name': 'Index', 'tabs': []}, {'name': 'Filed', 'tabs': [1]},
                        {'path': ['Filed', 'Child'], 'tabs': [2]}, {'name': 'Later', 'tabs': []}], pages)
        wheel(title, pixels=10000)
        seam = bar._zen_rail_viewport.boundary()

        # Target actual rendered headings and icons. The active tab is the last
        # ordinary tab throughout; selection must not determine the path.
        stops = [(label('Filed'), ('Spaces',)), (mark(pages[1]), ('Spaces', 'Filed')),
                 (label('Child'), ('Spaces', 'Filed')), (mark(filed), ('Spaces', 'Filed', 'Child')),
                 (label('Later'), ('Spaces',)), (mark(first), ('Spaces',))]
        changes.clear()
        for point, expected in stops + stops[::-1]:
            grip.setValue(point.y() - seam)
            assert root_title() == title and path_labels() == expected, (expected, stations(), point)
        assert not changes and tabs.currentWidget() is last and mark(loose) == pin
        wheel(title, pixels=10000)
        grip.setValue(mark(first).y() - seam - 4)
        reference = mark(pages[4])
        assert reference is not None and not label('Filed')
        for command in ('space-toggle Filed', 'space-toggle Filed',
                        'space-create Index/Notes', 'space-delete Index/Notes'):
            run(command)
            QTest.qWait(25)  # Allow pending selection/layout signals to settle.
            assert mark(pages[4]) == reference, (command, 'moved the visible unpinned rows')

        wheel(title, pixels=10000)
        grip.setValue(label('Filed').y() - seam - 8)
        parent = label('Filed')
        click(label('Child'))
        assert mark(filed) is None and label('Filed') == parent, 'A fold below moved the heading above it'
        click(label('Child'))
        assert mark(filed) is not None and label('Filed') == parent

        # The first visible row is now a pin inside the nested folder. Closing
        # its ancestor should show that ancestor at the seam, not a random row.
        grip.setValue(grip.value() + mark(filed).y() - seam - 4)
        assert mark(filed) is not None and label('Filed') is None
        run('space-toggle Filed')
        QTest.qWait(25)
        folded = label('Filed')
        assert folded and seam <= folded.y() < seam + 25 and mark(filed) is None
        click(folded)
        assert label('Filed') == folded and mark(filed) is not None
        assert tabs.currentWidget() is last and mark(loose) == pin

        # A nested active pin belongs to the closest visible folder heading.
        # Returning must not open either folder, even if its parent is closed.
        tabs.setCurrentWidget(filed)
        QTest.qWait(25)
        for folder in ('Child', 'Filed'):
            run('space-toggle ' + ('Filed/Child' if folder == 'Child' else folder))
            QTest.qWait(25)
            wheel(title, pixels=-10000)
            cue = until(compass, 'No compass for active pin in a collapsed folder')
            assert cue.text().startswith('↑') and folder in cue.accessibleDescription()
            changes.clear()
            click(cue.geometry().center())
            trail = path_labels()
            assert trail == ('Spaces',) or (folder == 'Child' and trail == ('Spaces', 'Filed'))
            assert label(folder) and not compass() and not mark(filed) and not changes
        tabs.setCurrentWidget(last)
        QTest.qWait(25)

        # Literal separators in folder names are not extra levels. At the
        # normal width the full trail fits; a compact rail preserves its leaf.
        parent_name, leaf = 'W › X', 'A/B%'
        article = report.parent / 'reading.html'
        article.write_text('<title>Reading list</title><body style="height:6000px">Article</body>')

        def start_reading(tab):
            tab.load_url(QUrl.fromLocalFile(str(article)))
            until(lambda: bar.page_title(tabs.indexOf(tab)) == 'Reading list', 'Reading fixture did not load')
            tab.scroller.to_perc(y=65)
            until(lambda: tab.scroller.pos_px().y() > 500, 'Fixture did not scroll')
            return tab.scroller.pos_px()

        reading = start_reading(last)
        bar.setTabIcon(tabs.indexOf(last), icons[last])
        spaces.restore([{'name': 'Closed', 'tabs': [], 'collapsed': True},
                        {'path': [parent_name, leaf], 'tabs': [1, 2]}], pages)
        saved_folders = spaces.snapshot(browser.widgets())
        changes.clear()

        def heading_tops():
            # Measure the body headings' own painted rectangles at home, not
            # the offsets or hit regions computed by the station controller.
            tops = {}
            draw = QPainter.drawText

            def trace(p, *args):
                if (len(args) == 3 and hasattr(args[0], 'top') and args[0].top() >= view.boundary()
                        and args[1] & Qt.AlignmentFlag.AlignLeft.value):
                    for name in (parent_name, leaf):
                        text = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(args[0].width()))
                        if args[2] == text:
                            tops[name] = int(args[0].top())
                return draw(p, *args)

            with patch.object(QPainter, 'drawText', trace):
                bar.grab()
            return tops

        def station_dots():
            dots = []
            draw = QPainter.drawEllipse

            def trace(p, *args):
                if (len(args) == 3 and isinstance(args[0], QPointF)
                        and (not p.hasClipping() or p.clipRegion().contains(args[0].toPoint()))):
                    center = p.worldTransform().map(args[0]).toPoint()
                    if view.cabinet_top() <= center.y() < view.boundary():
                        dots.append(center)
                return draw(p, *args)

            with patch.object(QPainter, 'drawEllipse', trace):
                bar.grab()
            return sorted(dots, key=lambda dot: dot.x())

        for width in (186, 116):
            run(f'set tabs.width {width}')
            until(lambda: bar.width() == width, 'Sidebar did not resize')
            wheel(title, pixels=10000)
            home_tops = heading_tops()
            home_marker = mark(first)
            grip.setValue(mark(filed).y() - view.boundary())
            trail = path_labels()
            assert trail[-1] == leaf and (width != 186 or trail == ('Spaces', parent_name, leaf)), (width, trail)
            deep = grip.value()
            dots = station_dots()
            labels = dict(stations())
            blank = QPoint(bar.width() // 2, view.cabinet_top() + 1)
            click(blank)
            click(dots[-1] - QPoint(8, 0))  # Bare connector just before the leaf.
            assert grip.value() == deep, 'Clicking the connector navigated'
            QTest.mousePress(window.windowHandle(), left, pos=bar.mapTo(window, labels[leaf]))
            move(blank)
            QTest.mouseRelease(window.windowHandle(), left, pos=bar.mapTo(window, blank))
            assert grip.value() == deep and path_labels() == trail, 'Background or cancelled click navigated'

            # The wide rail is still in reduced motion; every release must
            # land immediately. Compact mode also exercises a real glide.
            if width == 116:
                subprocess.run(MOTION + ['true'], check=True)
                until(lambda: window._zen_desktop_animations().enabled, 'Station motion was not enabled')
            targets = [(dots[-1], leaf), (dots[0], None)]
            if width == 186:
                targets += [(labels[parent_name], parent_name), (labels['Spaces'], None)]
            else:
                targets.append((labels[leaf], leaf))
            for point, name in targets:
                grip.setValue(deep)
                dest = 0 if name is None else home_tops[name] - view.boundary()
                click(point)
                if width == 116:
                    until(lambda: dest < grip.value() < deep, 'Station click did not glide')
                    until(lambda: grip.value() == dest, 'Station glide missed its heading')
                assert grip.value() == dest and mark(first) == home_marker - QPoint(0, dest), (
                    'Station did not land at the painted heading or root', name, dest, grip.value())
                assert tabs.currentWidget() is last and not changes and last.scroller.pos_px() == reading
                assert spaces.snapshot(browser.widgets()) == saved_folders
        subprocess.run(MOTION + ['false'], check=True)
        until(lambda: not window._zen_desktop_animations().enabled, 'Station motion was not disabled')
        run('set tabs.width 218')
        until(lambda: bar.width() == 218, 'Sidebar width was not restored')

        # Loose-only shelf: no ghost Spaces strip. The body still scrolls
        # independently even when the wheel gesture starts over its fixed pins.
        spaces.restore([], pages)
        until(lambda: root_title() is None and all(marks(loose, filed)), 'Loose-only shelf not laid out')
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
        cue = until(compass, 'No return button for a pin on another shelf page')
        assert cue.text().startswith('→')
        click(cue.geometry().center())
        assert mark(end_pin) and tabs.currentWidget() is end_pin and not compass()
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
        spaces.restore([{'path': ['Empty', 'Inside'], 'tabs': []}], pages)
        wheel(title, pixels=10000)
        grip.setValue(label('Inside').y() - view.boundary())
        assert path_labels() == ('Spaces', 'Empty')
        wheel(title, pixels=-1000)
        assert path_labels() == ('Spaces',), 'An empty shelf left a folder station over ordinary tabs'
        spaces.restore([], pages)
        tabs.setCurrentWidget(top)
        # Real document at a nonzero reading position. Clicks on either edge
        # must affect neither the selected tab nor the document scroll offset.
        reading_position = start_reading(top)
        bar.setTabIcon(tabs.indexOf(top), icons[top])
        for _ in range(80):
            wheel(bar.rect().center(), angle=120)
        assert mark(top) and not mark(end)
        changes.clear()
        for _ in range(80):
            wheel(bar.rect().center(), angle=-120)
        assert not mark(top) and mark(end) and not changes
        cue = until(compass, 'Missing upper return button')
        assert cue.text() == '↑' and 'Reading list' in cue.accessibleDescription()
        assert abs(cue.geometry().center().x() - bar.rect().center().x()) <= 1
        def cue_shows(tab):
            image = cue.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            return patterns[tab] * 3 in image.constBits().asstring(image.sizeInBytes())
        assert cue_shows(top), 'Return cue did not paint the selected tab favicon'
        tabs.setTabIcon(tabs.indexOf(top), icons[end])
        assert cue_shows(end) and not cue_shows(top), 'Offscreen cue kept the stale favicon'
        tabs.setTabIcon(tabs.indexOf(top), icons[top])
        assert cue.y() < bar.height() // 2 and not cue.geometry().intersects(scroll_handle().geometry())
        tabs.set_page_title(0, 'Books & notes')
        assert 'Books & notes' in cue.accessibleDescription()
        wheel(cue.geometry().center(), pixels=17, receiver=cue)
        assert grip.maximum() - grip.value() >= 238, 'Wheel over the compass lost the fast sidebar swipe'
        click(cue.geometry().center())
        assert mark(top) and not compass() and not changes and top.scroller.pos_px() == reading_position
        grip.setValue(grip.value() + 10)  # Leave the active row clipped but its icon visible.
        assert mark(top) and not compass(), 'A partly visible row got a return button'
        wheel(bar.rect().center(), pixels=-10000)
        click(mark(end))
        assert tabs.currentWidget() is end
        QTest.qWait(25)
        subprocess.run(MOTION + ['true'], check=True)
        until(lambda: window._zen_desktop_animations().enabled, 'Motion was not restored')
        wheel(bar.rect().center(), pixels=10000)
        cue = until(compass, 'Missing lower return button')
        assert cue.text().startswith('↓') and cue.y() > bar.height() // 2
        changes.clear()
        click(cue.geometry().center())
        until(lambda: 0 < grip.value() < grip.maximum(), 'Return did not glide')
        until(lambda: mark(end) and not compass(), 'Return did not reveal the last tab')
        assert not changes and tabs.currentWidget() is end
        window.resize(1000, 2200)
        until(lambda: scroll_handle() is None and mark(top) and mark(end), 'Scrollbar remained when all rows fit')
        assert not compass(), 'Return button remained when all rows fit'
        report.write_text('Switchyard station navigation, progressive and reversible backing, compass, smooth lip, quiet handle, anchoring and reduced motion passed.\nPASS\n')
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
