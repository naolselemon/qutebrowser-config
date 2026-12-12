"""Run: python tests/aurora_latency.py. Disposable, offline qutebrowser profile."""
import os
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns, time
import traceback

from workspaces import launch, source_file, until


_QUERIES = ('g', 'gt', 'gth', 'gthb', 'git', 'github', 'githbu', 'ytbe', 'calendar',
            'northern lights', 'zzzxxx', 'field notes', 'gthb notes')


def seed(store, size):
    hosts = ('code', 'science', 'music', 'calendar', 'forum', 'engineering', 'finance', 'stories',
             'reading', 'github', 'garden', 'youtube', 'example', 'search', 'books', 'wiki')
    names = ('Open source libraries', 'Science Weekly', 'Music collection', 'App calendar',
             'Discussion threads', 'Engineer daily', 'My account', 'Short Stories', 'To read later',
             'GitHub', 'City Garden', 'YouTube', 'Examples', 'Search engine', 'Book reviews', 'Reference')
    urls = [f'https://{hosts[i % len(hosts)]}.invalid/forum/topic-{i}/index.html?locale=en' for i in range(size)]
    titles = [f'{names[i % len(names)]} — field notes and resources {i}' for i in range(size)]
    now = int(time())
    stamps = [now - 360 * i for i in range(size)]
    store.completion.insert_batch({'url': urls, 'title': titles, 'last_atime': stamps}, replace=True)
    store.insert_batch({'url': urls + urls[::8], 'title': titles + titles[::8],
                        'atime': stamps + stamps[::8], 'redirect': [0] * (size + len(stamps[::8]))})
    return size + len(stamps[::8])


def elapsed(start):
    return (perf_counter_ns() - start) / 1e6


def summary(samples):
    p95 = sorted(samples)[ceil(len(samples) * .95) - 1]
    return f'n={len(samples)} median={median(samples):.2f} ms p95={p95:.2f} ms'


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.browser import history
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.mainwindow.mainwindow import MainWindow
    from qutebrowser.qt.core import QEvent, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        if not Path(standarddir.data()).resolve().is_relative_to(root):
            raise RuntimeError('Requires disposable profile')
        win = next(iter(objreg.window_registry.values()))
        win.resize(1200, 820)
        run = CommandRunner(win.win_id).run
        size = int(os.environ.get('AURORA_BENCH_ROWS', '8192'))
        # Don't let the launcher's initial navigation land in the seeded corpus.
        tab = win.tabbed_browser.widget.currentWidget()
        until(lambda: tab.load_status().name == 'success', 'Initial about:blank did not finish')
        history.web_history.clear()
        visits = seed(history.web_history, size)
        lines = [f'{size} synthetic URLs, {visits} visits, offscreen Qt']
        # Reload the feature as if the corpus existed at startup. Keep warmup
        # separate from both opening a new palette and typing into one.
        source = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'ui/aurora_catalog.py'
        start = perf_counter_ns()
        run(source_file(source))
        store = MainWindow._zen_aurora_library.history
        until(lambda: not store.timer.isActive(), 'Index did not finish loading', timeout=15)
        lines.append(f'Feature reload through idle index ready: {elapsed(start):.2f} ms')
        assert len(store.pages.order) == size, (len(store.pages.order), size)
        start = perf_counter_ns()
        catalog = MainWindow._zen_aurora_catalog(win)
        assert catalog.pages('g', 'all')
        lines.append(f'First catalog + g: {elapsed(start):.2f} ms')
        samples = {text: [] for text in _QUERIES}
        for _ in range(10):
            for text in _QUERIES:
                start = perf_counter_ns()
                pages = catalog.pages(text, 'all')
                samples[text].append(elapsed(start))
                if text in ('gthb', 'githbu', 'gthb notes', 'ytbe', 'calendar'):
                    name = {'ytbe': 'YouTube', 'calendar': 'App calendar'}.get(text, 'GitHub')
                    assert len(pages) == min(size // 16, 256) and all(p.title.startswith(name) for p in pages), text
                elif text in ('northern lights', 'zzzxxx'):
                    assert not pages
        for text, values in samples.items():
            lines.append(f'{text:18} {summary(values)}')
        lines.append('Catalog, mixed: ' + summary([v for group in samples.values() for v in group]))
        update = []
        for i in range(12):
            history.web_history.add_url(QUrl(f'https://incremental.invalid/{i}'), f'Telescope {i}')
            start = perf_counter_ns()
            result = MainWindow._zen_aurora_catalog(win).pages('tlscpe', 'all')
            update.append(elapsed(start))
            assert result[0].title == f'Telescope {i}'
        lines.append('New palette after visit: ' + summary(update))
        run('aurora')
        panel = win._zen_aurora
        until(lambda: panel.isVisible() and panel.field.hasFocus(), 'Palette not visible')
        refresh = []
        ui = []
        for _ in range(4):
            for text in _QUERIES:
                panel.field.setText(text)
                start = perf_counter_ns()
                panel.refresh()
                refresh.append(elapsed(start))
                panel.surface.repaint()
                ui.append(elapsed(start))
        lines.append('Palette model + layout, mixed: ' + summary(refresh))
        lines.append('Palette refresh + synchronous repaint, mixed: ' + summary(ui))
        # Normal typing queues dirty regions instead of forcing the entire
        # palette to paint. Include key handling, layout and Qt delivery, not
        # a wait for a display frame or a compositor in the offscreen backend.
        typing = []
        for text in _QUERIES:
            panel.field.selectAll()
            QApplication.processEvents()
            for char in text:
                start = perf_counter_ns()
                QTest.keyClicks(panel.field, char)
                QApplication.processEvents()
                QApplication.sendPostedEvents(None, QEvent.Type.UpdateRequest)
                typing.append(elapsed(start))
            assert panel.field.text() == text and panel.query == text
        lines.append('Typing by key + queued Qt updates: ' + summary(typing))
        report.write_text('\n'.join(lines) + '\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
