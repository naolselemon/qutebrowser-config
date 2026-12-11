"""Run with python tests/veto_grants.py. No WebEngine renderer is required."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from qutebrowser.qt.core import QCoreApplication, QEventLoop, QObject, QTimer, QUrl, pyqtSignal

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto import grants


class Page(QObject):
    loadFinished = pyqtSignal(bool)


class GrantTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.page = Page()
        self.source = QUrl('https://shop.example/item')
        self.target = QUrl('https://pay.example/sign-in?token=a%2Fb#checkout')
        self.generation = object()

    def remember(self):
        grants.remember(self.page, self.source, self.target, 'popup', self.generation)

    def last(self):
        return grants.arm_last(self.page, self.source, self.generation)

    def permits(self, *, url=None, page=None, source=None, kind='popup', consume=True, generation=None):
        return grants.permits(page or self.page, source or self.source, url or self.target, kind,
                              generation or self.generation, consume=consume)

    def test_no_other_tab_origin_kind_url_or_snapshot_can_spend_grant(self):
        self.remember()
        self.assertEqual(self.last(), 'popup')
        self.assertIsNone(self.last())
        self.assertFalse(self.permits(page=Page()))
        self.assertFalse(self.permits(source=QUrl('http://shop.example/item')))
        self.assertFalse(self.permits(kind='redirect'))
        self.assertFalse(self.permits(url=QUrl('https://pay.example/sign-in?token=a/b')))
        self.assertFalse(self.permits(generation=object()))
        self.assertTrue(self.permits(consume=False))  # :why is observational.
        self.assertTrue(self.permits(url=QUrl('https://pay.example/sign-in?token=a%2Fb#other')))
        self.assertFalse(self.permits())

    def test_new_document_invalidates_both_pending_and_armed_decisions(self):
        self.remember()
        grants.arm(self.page, self.source, self.target, 'popup', self.generation)
        self.page.loadFinished.emit(True)
        self.assertFalse(self.permits())
        self.assertIsNone(self.last())

    def test_deadline_expires_without_intervening_requests(self):
        with patch.object(grants, 'LIFETIME_MS', 5):
            self.remember()
            grants.arm(self.page, self.source, self.target, 'popup', self.generation)
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        self.assertFalse(self.permits())
        self.assertIsNone(self.last())


if __name__ == '__main__':
    unittest.main()
