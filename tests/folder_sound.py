"""Find and mute real Web Audio from folded folders without sending sound to a speaker."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import traceback

from workspaces import js, launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    try:
        win = next(iter(objreg.window_registry.values()))
        win.resize(980, 660); win.show(); win.activateWindow()
        run = CommandRunner(win.win_id).run
        run('set tabs.show always'); run('set content.autoplay true')
        browser, handle = win.tabbed_browser, win.windowHandle()
        tabs = browser.widget
        bar, reading = tabs.tab_bar(), tabs.currentWidget()
        spaces, sound = win._zen_spaces, win._zen_sound
        run('space-create Mix/Field'); run('space-create Mixtape')

        def page(title, folder=None):
            file = root / (title + '.html')
            file.write_text(f'<title>{title}</title>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(file)), background=False)
            until(lambda: tab.title() == title, 'Audio fixture not ready')
            if folder:
                run('space-add ' + folder)
            return tab

        def play(tab):
            js(tab, '''if (!window.ctx) {
                window.ctx = new AudioContext(); const osc = ctx.createOscillator(), gain = ctx.createGain();
                gain.gain.value = .08; osc.connect(gain); gain.connect(ctx.destination); osc.start();
            } ctx.resume(); true''')
            until(tab.audio.is_recently_audible, 'WebEngine did not report playback on the null audio device')

        def count_at(label):
            labels = rail_text(bar, body=True)
            heading = next((pt for text, pt in labels if text == label), None)
            if heading is not None:
                return next((pt for text, pt in labels if text.isdecimal() and pt.x() > heading.x()
                             and abs(pt.y() - heading.y()) < 3 and bar.rect().contains(pt)), None)

        def press_badge(point):
            QTest.mouseClick(handle, Qt.MouseButton.LeftButton, pos=bar.mapTo(win, point))

        def menu_rows():
            menu = sound.menu
            if menu is None or not menu.isVisible():
                return {}
            return {a.data(): a for a in menu.actions() if a.isEnabled() and not a.isSeparator()}

        def choose(tab):
            menu = sound.menu
            action = menu_rows()[tab.tab_id]
            assert tab.title() in action.text().replace('&&', '&')
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())

        def show_all():
            QTest.keyClick(handle, Qt.Key.Key_Comma); QTest.keyClick(handle, Qt.Key.Key_A)
            until(lambda: bool(menu_rows()), ',a did not open the sound finder')

        singer = page('Field recording', 'Mix/Field')
        mate = page('Session notes', 'Mix/Field')
        run(f'tab-split {tabs.indexOf(singer) + 1}')  # The sounding page is the hidden split mate.
        other = page('Radio', 'Mixtape'); solo = page('Loose audio')
        tabs.setCurrentWidget(reading); reading.setFocus()
        run('space-toggle Mix'); run('space-toggle Mixtape')
        badge = until(lambda: count_at('Mix'), 'Folded group count not visible')
        speaker = badge - QPoint(18, 0)
        # Compare the actual quiet and sounding paint, not the controller alone.
        def ink():
            image = bar.grab().toImage(); scale = image.devicePixelRatio()
            return tuple(image.pixelColor(round((speaker.x()+x)*scale), round((speaker.y()+y)*scale)).rgba()
                         for x in range(-6, 7) for y in range(-6, 7))
        silent = ink()
        changes = []
        tabs.currentChanged.connect(changes.append)
        play(singer); play(other); play(solo)
        until(lambda: sound.has_sound('Mix') and sound.has_sound('Mix/Field') and ink() != silent,
              'No painted speaker for a hidden descendant')
        press_badge(speaker)
        until(lambda: menu_rows().keys() == {singer.tab_id}, 'Folder menu leaked a sibling or missed the hidden mate')
        js(singer, 'ctx.suspend(); true')
        until(lambda: not sound.has_sound('Mix') and sound.menu is None and ink() == silent,
              'Quiet folder did not lose its speaker and menu', timeout=9)
        assert sound.has_sound('Mixtape') and spaces.is_folded('Mix')
        play(singer); until(lambda: sound.has_sound('Mix'), 'Resumed audio was lost')
        press_badge(speaker); until(lambda: singer.tab_id in menu_rows(), 'No folder mute action')
        choose(singer)
        until(lambda: singer.audio.is_muted() and not sound.has_sound('Mix') and ink() == silent,
              'Muting did not silence only the chosen folder')
        assert not other.audio.is_muted() and not solo.audio.is_muted()
        show_all()
        assert menu_rows().keys() == {singer.tab_id, solo.tab_id, other.tab_id}
        menu = sound.menu
        keys = menu.windowHandle()
        first = menu.activeAction()
        QTest.keyClick(keys, Qt.Key.Key_Down)
        assert menu.activeAction() is not first
        QTest.keyClick(keys, Qt.Key.Key_Up)
        assert menu.activeAction() is first
        for _ in menu.actions():
            if menu.activeAction().data() == singer.tab_id:
                break
            QTest.keyClick(keys, Qt.Key.Key_Down)
        assert menu.activeAction().data() == singer.tab_id
        QTest.keyClick(keys, Qt.Key.Key_Return)
        until(lambda: not singer.audio.is_muted() and sound.has_sound('Mix'), 'Keyboard unmute failed')
        assert not changes and tabs.currentWidget() is reading and spaces.is_folded('Mix')
        assert win._zen_splits.partner(mate) is singer
        run('space-rename Mix Studio')
        until(lambda: sound.has_sound('Studio') and not sound.has_sound('Mix'), 'Stale folder after rename')
        show_all(); browser.close_tab(solo)
        until(lambda: menu_rows().keys() == {singer.tab_id, other.tab_id}, 'Closed tab left a stale mute action')
        QTest.keyClick(sound.menu, Qt.Key.Key_Escape)
        run('open --private about:blank')
        private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None), 'No private window')
        CommandRunner(private.win_id).run('sounding-tabs')
        assert private._zen_sound.menu is None and not private._zen_sound.has_sound('Studio')
        (root/'report').write_text('Real playback, folded descendant speaker and silence, split mate, mute/unmute, ,a, native selection, rename, close and private isolation passed.\nPASS\n')
    except BaseException:
        (root/'report').write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    # Never use the workstation's speakers. Pulse/PipeWire are isolated and the
    # only ALSA device in the test namespace discards samples (not page muting).
    with TemporaryDirectory(prefix='qute-null-audio-') as tmp:
        conf = Path(tmp) / 'asound.conf'
        conf.write_text('pcm.null { type null }\npcm.!default { type null }\n')
        os.environ.update(ALSA_CONFIG_PATH=str(conf), PULSE_SERVER=f'unix:{tmp}/pulse',
                          PIPEWIRE_REMOTE=tmp+'/pipewire', QTWEBENGINE_CHROMIUM_FLAGS=os.environ.get(
                              'QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --alsa-output-device=null --autoplay-policy=no-user-gesture-required')
        launch(__file__, __doc__)
