"""Render native split pins in an offline profile, optionally saving four shelf strips.

Run: QUTE_BADGE_CAPTURE=/tmp/pins.png python tests/pinned_split_badge.py
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, QRect, QTimer
    from qutebrowser.qt.gui import QColor, QIcon, QImage, QPainter, QPixmap, QRegion
    from qutebrowser.qt.widgets import QApplication, QWidget
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(win.win_id).run
        run('set tabs.show always'); run('set tabs.favicons.show always')
        win.resize(1000, 600); win.show()
        ordinary = tabs.currentWidget()
        pins = [browser.tabopen(background=True, related=False) for _ in range(4)]
        for pin in pins:
            pin.set_pinned(True)
        spaces.regroup()
        pins.sort(key=tabs.indexOf)
        a, b = pins[:2]
        pigment = QColor('#ef225b')
        pix = QPixmap(20, 20); pix.fill(pigment)
        fixture = QIcon(pix)
        accent = QColor(win._zen_theme_palette['accent']).rgb()
        capture = os.environ.get('QUTE_BADGE_CAPTURE')
        strips = []

        def row(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def frame():
            image = QImage(bar.size(), QImage.Format.Format_RGB32)
            image.fill(QColor(win._zen_theme_palette['background']))
            bar.render(image, QPoint(), QRegion(bar.rect()), QWidget.RenderFlag.DrawWindowBackground)
            return image

        def tile(tab, *, strip=False):
            cell = row(tab)
            assert tabs.currentWidget() is tab and bar.rect().contains(cell) and not cell.isEmpty()
            if capture and strip:
                logos = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos'
                for pin, logo in zip(pins, ('github.com', 'youtube.com', 'google.com', 'slack.com')):
                    bar.setTabIcon(tabs.indexOf(pin), QIcon(str(logos / (logo + '.png'))))
                strips.append(frame().copy(0, cell.y() - 2, bar.width(), cell.height() + 4))
            for pin in pins:
                bar.setTabIcon(tabs.indexOf(pin), fixture)
            return frame().copy(cell)

        def bounds(image, match):
            points = [(x, y) for y in range(image.height()) for x in range(image.width()) if match(x, y)]
            assert points, 'No matching native pixels'
            xs, ys = zip(*points)
            return QRect(QPoint(min(xs), min(ys)), QPoint(max(xs), max(ys)))

        def split(tab):
            run(f'tab-split {tabs.indexOf(tab) + 1}')

        # The cap holds from the narrowest three-column shelf to a wide rail.
        for width in (148, 186, 280):
            run(f'set tabs.width {width}')
            until(lambda: bar.width() == width and spaces.columns == 3, 'Loose shelf did not reflow')
            tabs.setCurrentWidget(a)
            plain = tile(a)
            split(b)
            assert row(b).isEmpty()
            left = tile(a, strip=width == 280)
            run('split-focus')
            assert row(a).isEmpty()
            right = tile(b, strip=width == 280)
            logo = bounds(left, lambda x, y: left.pixel(x, y) == pigment.rgb())
            panes = bounds(left, lambda x, y: left.pixel(x, y) != right.pixel(x, y))
            assert logo.width() >= 15 and logo.height() >= 15
            assert logo.right() + 2 <= panes.left() and panes.bottom() < left.height() - 14, (width, logo, panes)
            cy = panes.center().y()
            assert abs(cy - logo.center().y()) <= 1, (width, logo, panes)
            # The background varies vertically; compare the hollow pane with its own scanline.
            paper = left.pixel(1, cy)  # Inside the left rim and clear of the split badge.
            for x, solid, hollow in ((panes.left() + 1, left, right), (panes.right() - 1, right, left)):
                assert solid.pixel(x, cy) == accent and hollow.pixel(x, cy) == paper, 'Wrong solid/open pane'
                assert any(hollow.pixel(x, y) != hollow.pixel(1, y)
                           for y in range(cy + 1, left.height() - 14)), 'Missing window rim'
            foot = QRect(0, left.height() - 14, left.width(), 14)
            assert plain.copy(foot) == left.copy(foot) == right.copy(foot), 'Badge interfered with shortcut'

            run('space-mark')
            marked = tile(b, strip=width == 280)
            run('split-focus')
            marked_left = tile(a)
            marked_panes = bounds(marked, lambda x, y: marked.pixel(x, y) != marked_left.pixel(x, y))
            assert marked_panes.center().y() > cy and marked_panes.bottom() < foot.top()
            # The unmarked centerline falls in the clear gap below the filing ticket.
            ticket = bounds(marked, lambda x, y: y < cy and marked.pixel(x, y) == accent)
            assert all(marked.pixel(x, cy) != accent for x in range(logo.right() + 1, marked.width()))
            assert ticket.width() >= 9 and ticket.bottom() + 2 <= marked_panes.top() and ticket.left() > logo.right(), (
                width, ticket, marked_panes, logo)
            run('space-mark')
            assert tile(a) == left, 'Unmarking did not recenter the badge'
            run('split-separate')
            assert tile(a, strip=width == 280) == plain, 'Separate did not restore original pin art'

        # Mixed splits retain native placements. The ordinary representative has
        # no pin tile; when the pin represents the pair its *physical* side wins.
        split(ordinary)
        assert tile(a) == left
        run('split-focus')
        assert tabs.currentWidget() is ordinary and row(a).isEmpty()
        run('split-separate'); split(a); run('split-focus')
        assert tile(a) == right
        run('split-separate')
        assert tile(a) == plain
        if strips:
            sheet = QImage(strips[0].width(), sum(s.height() for s in strips), QImage.Format.Format_RGB32)
            painter = QPainter(sheet)
            y = 0
            for strip in strips:
                painter.drawImage(0, y, strip)
                y += strip.height()
            painter.end()
            assert sheet.save(capture), f'Could not save {capture}'
        report.write_text('Native pane direction, compact shelf, filing mark, ordinal and separation passed.\nPASS\n')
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
