"""Tint local Phosphor icons (@phosphor-icons/core 2.1.1, see space-icons/LICENSE)."""

from functools import lru_cache
from pathlib import Path

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import Qt
from qutebrowser.qt.gui import QIcon, QPixmap


_symbols = {path.stem: path.read_bytes() for path in Path(__file__).with_name('space-icons').glob('*.svg')}


@lru_cache(maxsize=128)
def _icon(name, ink):
    image = QPixmap()
    image.loadFromData(_symbols[name].replace(b'currentColor', ink.encode('ascii')), 'SVG')
    return QIcon(image.scaledToWidth(64, Qt.TransformationMode.SmoothTransformation))


def _space_icon(name, color):
    return _icon(name, color.name())


MainWindow._zen_space_icon = staticmethod(_space_icon)
