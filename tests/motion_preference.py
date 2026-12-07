"""Exercise the real GSettings watcher in an isolated, offline qutebrowser.

Run: python tests/motion_preference.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import subprocess
import traceback

from workspaces import launch, until


_KEY = ('org.gnome.desktop.interface', 'enable-animations')


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as runtime
    from qutebrowser.qt.core import QPoint, QRect, Qt, QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        pref = window._zen_desktop_animations()
        calls = Path(os.environ['QUTE_MOTION_CALLS'])

        def reads():
            return calls.read_text().splitlines()

        def set_motion(on):
            subprocess.run([os.environ['QUTE_TEST_GSETTINGS'], 'set', *_KEY, str(on).lower()], check=True)
            until(lambda: pref.enabled == on, 'Desktop change not delivered by monitor')

        def toggle():
            for key in (Qt.Key.Key_Comma, Qt.Key.Key_Z):
                QTest.keyClick(window.windowHandle(), key)

        until(lambda: reads().count('monitor') == 1, 'No desktop monitor')
        assert reads().count('get') == 1 and pref.enabled
        toggle()
        until(lambda: window.status.isVisible() and not window.status.graphicsEffect().isEnabled(),
              'Docked chrome did not finish its fade')
        browser = window.tabbed_browser
        for name in ('first', 'second', 'third'):
            (root / 'site' / (name + '.html')).write_text(f'<title>{name}</title><link rel="icon" href="data:,">')
            run('open ' + os.environ['QUTE_TEST_ORIGIN'] + '/' + name + '.html')
            until(lambda: browser.widget.currentWidget()._widget.page().title() == name and
                  window.status.prog.toolTip() == 'Page loaded', f'{name} never finished loading')

        def crop(ring):
            return window.grab(QRect(ring.mapTo(window, QPoint()), ring.size())).toImage()

        def drop_width(image):
            # Measure the blue liquid on the rendered neutral fixture, not the
            # timer or the frame counter: neither proves WebEngine shows it.
            columns = []
            for x in range(image.width()):
                for y in range(image.height()):
                    color = image.pixelColor(x, y)
                    if color.blue() > 145 and color.blue() - color.red() > 35:
                        columns.append(x)
                        break
            return columns[-1] - columns[0] + 1 if columns else 0

        def refresh():
            ring = window._zen_reload_ring
            assert not ring.isVisible(), 'Ordinary navigation must not show the reload ring'
            QTest.keyClick(window.windowHandle(), Qt.Key.Key_R)
            until(ring.isVisible, 'Normal-mode r did not show the reload ring')
            tab = browser.widget.currentWidget()
            center = ring.mapTo(window, ring.rect().center())
            assert center == tab.mapTo(window, tab.rect().center())
            assert not ring.hasFocus() and window.childAt(center) is not ring
            assert drop_width(crop(ring)) > 0, 'Capillary obscured by web content'
            return ring

        ring = refresh()
        initial = drop_width(crop(ring))
        until(lambda: ring.isVisible() and 0 < drop_width(crop(ring)) < initial - 2,
              'Five drops did not draw together on refresh')
        until(lambda: not ring.isVisible(), 'Fast refresh did not dismiss')

        # Drive intermediate native progress deterministically; loopback pages
        # above can complete before Qt paints even one frame.
        capsule = window.status.prog
        browser.cur_load_started.emit()
        browser.cur_progress.emit(80)
        until(lambda: 0 < capsule._display_progress < 80, 'Enabled capsule did not animate')
        set_motion(False)
        assert capsule._display_progress == 80
        browser.cur_progress.emit(90)
        assert capsule.isVisible() and capsule._display_progress == 90 and '90%' in capsule.toolTip()
        ring = refresh()
        still = crop(ring)
        QTest.qWait(100)
        assert ring.isVisible() and crop(ring) == still and not ring.tick.isActive()
        until(lambda: not ring.isVisible(), 'Static refresh cue did not dismiss')
        toggle()
        assert runtime.val.tabs.show == 'switching' and not window.status.isVisible()
        toggle()
        assert window.status.isVisible() and not window.status.graphicsEffect().isEnabled()

        set_motion(True)
        toggle()
        assert window.status.graphicsEffect().isEnabled(), 'Restoring motion did not restore fades'
        toggle()  # Reverse while the first fade is still running.
        until(lambda: not window.status.graphicsEffect().isEnabled(), 'Reversed fade did not settle')
        assert window.status.isVisible() and runtime.val.tabs.show == 'always'

        run('config-source ' + os.environ['QUTE_TEST_CONFIG'])
        run('open -w about:blank')
        until(lambda: len(objreg.window_registry) == 2, 'Second window did not open')
        # Losing the service must settle existing fades and leave ,z usable.
        run('zen-toggle-ui')
        pref._monitor.terminate()
        until(lambda: not pref.enabled and all(w.status.isVisible() and
              not w.status.graphicsEffect().isEnabled() for w in objreg.window_registry.values()),
              'Monitor loss left chrome mid-fade')
        run('zen-toggle-ui')
        assert runtime.val.tabs.show == 'switching' and runtime.val.statusbar.show == 'in-mode'
        assert sorted(reads()) == ['get', 'monitor'], reads()
        report.write_text('Three real loads, seven toggles, a config reload and two windows: '
                          'one initial gsettings get and one monitor in total. Live preference changes passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    from shutil import which
    from tempfile import TemporaryDirectory

    real = which('gsettings')
    if real is None:
        raise SystemExit('This desktop-preference test requires gsettings.')
    with TemporaryDirectory(prefix='qute-motion-test-') as scratch:
        # GKeyfileSettingsBackend keeps both the writer and the real monitor
        # off the user's desktop settings. The shim counts starts, then execs GLib.
        path = Path(scratch)
        shim = path / 'gsettings'
        shim.write_text('#!/bin/sh\nif [ "$2/$3" = "org.gnome.desktop.interface/enable-animations" ]; then\n'
                        '  printf "%s\\n" "$1" >> "$QUTE_MOTION_CALLS"\nfi\nexec "$QUTE_TEST_GSETTINGS" "$@"\n')
        shim.chmod(0o755)
        os.environ.update(GSETTINGS_BACKEND='keyfile', XDG_CONFIG_HOME=str(path / 'config'),
                          QUTE_MOTION_CALLS=str(path / 'calls'), QUTE_TEST_GSETTINGS=real,
                          PATH=scratch + os.pathsep + os.environ['PATH'])
        subprocess.run([real, 'set', *_KEY, 'true'], check=True)
        launch(__file__, __doc__)
