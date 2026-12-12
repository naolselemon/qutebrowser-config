"""Initialize new qutebrowser 3.7 windows once, before their first tab opens.

Feature scripts publish their current installers on MainWindow (config.source
uses separate namespaces). Each also upgrades its own live windows when it is
sourced. Loading this file only replaces the constructor hook; it never
replays those upgrades.
"""
from qutebrowser.mainwindow.mainwindow import MainWindow


# A live browser can still have the old deck and status constructor wrappers.
# Restore their actual native targets, not another copy of the wrappers.
if hasattr(MainWindow._init_completion, '_centered_original'):
    MainWindow._init_completion = MainWindow._init_completion._centered_original
_native = MainWindow._connect_signals
_native = getattr(_native, '_zen_lifecycle_original', _native)
_native = getattr(_native, '_zen_status_original', _native)


def _connect_signals(window):
    # Completion, mode manager and overlays now exist. Replace the native
    # status slots before qutebrowser captures them, and attach navigation
    # observers before the caller can open or restore any tabs.
    MainWindow._zen_veto_install(window)
    MainWindow._zen_chrome_install(window)
    MainWindow._zen_hover_install(window)
    MainWindow._zen_status_install(window, connected=False)
    MainWindow._zen_web_install(window)
    MainWindow._pinned_tabs_install(window)
    MainWindow._zen_trails_install(window)
    MainWindow._zen_spaces_install(window)
    MainWindow._zen_sound_install(window)
    MainWindow._zen_splits_install(window)
    MainWindow._zen_reload_install(window)
    MainWindow._zen_aurora_install(window)
    MainWindow._zen_command_install(window)

    # The native constructor already created the toast stack via MessageView;
    # this connects its bridge, flushes queued messages, and wires fullscreen.
    _native(window)
    MainWindow._zen_download_install(window)  # transfers the native fullscreen slot
    # Glance and batch filing create UI on demand, never for an idle window.


_connect_signals._zen_lifecycle_original = _native
MainWindow._connect_signals = _connect_signals
