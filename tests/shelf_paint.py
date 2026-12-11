"""Compare damaged native shelf paints with complete frames in a disposable profile.

Run: python tests/shelf_paint.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback
from unittest.mock import patch

from workspaces import launch, until


def exercise():
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QEvent, QObject, QPoint, QRect, QTimer
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QPainter, QPixmap, QRegion
    from qutebrowser.qt.widgets import QApplication, QWidget
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs, spaces = browser.widget, window._zen_spaces
        bar = tabs.tab_bar()
        run = CommandRunner(window.win_id).run
        run('set tabs.show always')
        run('set tabs.width 280')
        window.resize(1000, 920)
        window.show()

        class Damage(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.Paint:
                    self.regions.append(event.region())
                return False

        observer = Damage()

        def render(region, backing='#ff00ff'):
            image = QImage(bar.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor(backing))
            observer.regions = []
            bar.installEventFilter(observer)
            try:
                # Qt maps the source's bounding top-left to the target offset.
                # Exclude children (scroll buttons, shadows and animated overlays).
                bar.render(image, region.boundingRect().topLeft(), region,
                           QWidget.RenderFlag.DrawWindowBackground)
            finally:
                bar.removeEventFilter(observer)
            assert observer.regions == [region], ('Unexpected native paint region', observer.regions, region)
            return image

        def full_frame():
            # Pixel equality alone could agree on two blank frames or equally
            # misnumbered tiles. Capture the actual text ink locations as well.
            labels = {}
            draw = QPainter.drawText

            def trace(painter, *args):
                if len(args) == 3 and hasattr(args[0], 'center') and isinstance(args[2], str):
                    center = painter.boundingRect(*args).center()
                    labels[args[2]] = QPoint(round(center.x()), round(center.y()))
                return draw(painter, *args)

            with patch.object(QPainter, 'drawText', trace):
                frame = render(QRegion(bar.rect()))
            return frame, labels

        def matches(frame, *pieces):
            region = QRegion()
            for piece in pieces:
                assert not piece.isEmpty() and bar.rect().contains(piece), ('Invalid fixture damage', piece, bar.rect())
                region |= QRegion(piece)
            partial = render(region)
            for piece in pieces:
                assert partial.copy(piece) == frame.copy(piece), ('Damaged pixels differ', piece, bar.size())

        def strip(point):
            return QRect(point.x() - 1, point.y() - 5, 3, 11)

        # All-empty folders initially borrow height from the regular page;
        # damage the middle of one heading, not the row carrying the padding.
        records = [{'name': name, 'tabs': []} for name in ('Fold', 'Gap', 'Open', 'End')]
        loose = tabs.currentWidget()
        spaces.restore(records, [loose])
        until(lambda: bar.isVisible() and bar.tabRect(0).height() > 150, 'Empty shelf not laid out')
        frame, labels = full_frame()
        # Moving a page behind the rail must not change its colors.
        assert render(QRegion(bar.rect()), '#00ff00') == frame, 'Sidebar let the backing show through'
        assert labels['Spaces'].y() < labels['Fold'].y() < labels['Gap'].y() < labels['End'].y()
        assert labels['End'].y() - labels['Fold'].y() == 3 * window._zen_rail_metrics[-1]
        matches(frame, strip(labels['Spaces']), strip(labels['Fold']))
        matches(frame, strip(labels['Gap']), strip(labels['End']))

        # No fixture websites: the additional native tabs have no load_url.
        # Restore the same ordering as a saved session, then form a real split.
        pages = [loose] + [browser.tabopen(background=True, related=False) for _ in range(7)]
        for tab in pages:
            tab.set_pinned(True)
        records[0].update(tabs=[1, 2], collapsed=True)
        records[2]['tabs'] = list(range(3, 8))
        spaces.restore(records, pages)
        tabs.setCurrentWidget(pages[1])
        run(f'tab-split {tabs.indexOf(pages[2]) + 1}')
        tabs.setCurrentWidget(loose)
        assert sum(bar.isTabVisible(tabs.indexOf(tab)) for tab in pages[1:3]) == 1
        assert all(bar._zen_rail_rect(tabs.indexOf(tab)).isEmpty() for tab in pages[1:3])

        group = sorted(pages[3:], key=tabs.indexOf)
        colors = [QColor(color) for color in ('#dc3023', '#10bc68', '#9e37bd', '#1b9eb0', '#ddb91b')]
        titles = ('Oak', 'Elm', 'Ash', 'Yew', 'Fir')
        for tab, color, title in zip(group, colors, titles):
            tabs.set_page_title(tabs.indexOf(tab), title)
            icon = QPixmap(20, 20)
            icon.fill(color)
            bar.setTabIcon(tabs.indexOf(tab), QIcon(icon))

        def tiles():
            return [bar._zen_rail_rect(tabs.indexOf(tab)) for tab in group]

        widths = ((280, 3), (220, 3), (186, 3), (126, 2), (92, 1))
        for width, columns in widths:
            run(f'set tabs.width {width}')
            until(lambda: bar.width() == width and spaces.columns == columns, 'Rail did not reflow')
            frame, labels = full_frame()
            cells = tiles()
            for n, (cell, color) in enumerate(zip(cells, colors)):
                if n:
                    assert cell.top() > cells[n - 1].bottom() and cell.left() == cells[0].left()
                # Only 01 (loose) and 02 (one visible but folded pin) precede
                # this group. The hidden split mate must not use a shortcut.
                number = labels[f'{n + 3:02}']
                assert cell.contains(number) and number.x() > cell.center().x()
                assert abs(number.y() - cell.center().y()) <= 1, ('Shortcut off the row baseline', n, cell, number)
                assert frame.pixelColor(cell.left() + 16, cell.center().y()) == color, ('Missing row icon', n, cell)
                if width == 280:
                    assert cell.contains(labels[titles[n]]) and labels[titles[n]].x() < number.x()

            # Damage a disjoint set of rows, a number, and the card's side margins.
            matches(frame, cells[0], cells[-1])
            matches(frame, cells[1].adjusted(1, 8, -1, -16), strip(labels['07']))
            middle = cells[2].center().y()
            matches(frame, QRect(0, middle, cells[2].left(), 3), QRect(cells[2].right(), middle, width - cells[2].right(), 3))
            if width == 280:
                assert labels['Fold'].y() < labels['Gap'].y() < labels['Open'].y() < cells[0].top()
                assert cells[-1].bottom() < labels['End'].y()
                matches(frame, strip(labels['Gap']), strip(labels['End']), cells[2])

        # Release the same pins onto the shelf. A split consumes just one cell.
        spaces.restore([], pages)
        for width, columns in widths:
            run(f'set tabs.width {width}')
            until(lambda: bar.width() == width and spaces.columns == columns, 'Loose grid did not reflow')
            frame, labels = full_frame()
            cells = tiles()
            for n, (cell, color) in enumerate(zip(cells, colors), 3):
                number = labels[f'{n:02}']
                assert cell.contains(number) and number.y() > cell.center().y()
                assert abs(number.x() - cell.center().x()) <= 1, ('Shortcut not centered below icon', n, cell, number)
                assert frame.pixelColor(cell.center().x(), cell.top() + 14) == color, ('Missing tile icon', n, cell)
                if n > 3:
                    prev = cells[n - 4]
                    if (n - 1) % columns:
                        assert cell.top() == prev.top() and cell.left() > prev.right()
                    else:
                        assert cell.top() > prev.bottom() and cell.left() == bar._zen_rail_rect(0).left()
            matches(frame, cells[0], cells[-1], strip(labels['04']))
            assert cells[-1].right() == bar.width() - 1 - bar._zen_rail_rect(0).left()
            matches(frame, QRect(cells[-1].right() + 2, cells[-1].top() + 1, 3, cells[-1].height() - 2))

        # Add empty headings ahead of the group so even a compositor minimum
        # window size cannot fit the shelf. Selecting the last tile must
        # bring the complete tile back inside the visible rail.
        spaces.restore(records, pages)
        old_y = tiles()[-1].top()
        extra = [{'name': f'File {n}', 'tabs': []} for n in range(18)]
        spaces.restore(records[:2] + extra + records[2:], pages)
        window.resize(900, 340)
        tabs.setCurrentWidget(group[-1])
        until(lambda: bar.rect().contains(tiles()[-1]) and tiles()[-1].top() != old_y,
              'Selected shelf tile was not revealed')
        frame, labels = full_frame()
        last = tiles()[-1]
        assert last.top() != old_y and last.contains(labels['07'])
        assert frame.pixelColor(last.left() + 16, last.center().y()) == colors[-1]
        matches(frame, last.adjusted(0, 2, 0, -14), strip(labels['07']))
        report.write_text('Native sparse damage, shortcut/icon pixels, empty and folded headers, reflow and scroll passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():  # qutebrowser :config-source context
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
    launch(__file__, __doc__)
