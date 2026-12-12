"""Run: python tests/aurora_latency.py [--config /path/to/config.py].

Disposable, offline qutebrowser profile. AURORA_BENCH_ROWS defaults to 8192.
Latencies are wall time through Qt, not compositor frames. Memory is Python
only: neither the reachable index nor traced allocations measure process RSS,
native Qt/WebEngine memory or SQLite. Edit waves are untraced; a separate
window churn replay keeps one allocation trace across all of its GC samples.
"""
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


def _p95(samples):
    return sorted(samples)[ceil(len(samples) * .95) - 1]


def summary(samples):
    return f'n={len(samples)} median={median(samples):.2f} ms p95={_p95(samples):.2f} ms'


def _reachable_bytes(stack, seen):
    import gc
    from sys import getsizeof

    total = 0
    while stack:
        obj = stack.pop()
        if id(obj) in seen or isinstance(obj, type):
            continue
        seen.add(id(obj))
        total += getsizeof(obj)
        stack.extend(gc.get_referents(obj))
    return total


def _history_bytes(library):
    """Count the two projections, including postings and shared documents once."""
    store = library.history
    # Don't follow the database, thread pool or class dictionaries into
    # unrelated browser state. The index must be idle during traversal.
    seen = {id(store.db), id(getattr(library, 'worker', None))}
    return _reachable_bytes([store.pages, store.visits], seen)


def _cache_note(panel, library):
    cache = getattr(panel.catalog, '_refinement', None)
    if cache is None:
        return ''
    # The cache is pure data. Don't charge it for the shared indexes
    # or documents, or traverse the library or its Qt/worker state.
    seen = {id(library), id(library.worker), id(library.history)}
    for source in (library.history.pages, *library.marks):
        seen.add(id(source.index))
        seen.update(map(id, source.index.docs.values()))
    size = _reachable_bytes([cache], seen)
    return f'; active refinement at "{panel.query}" (excl. indexes/docs)={size / 1024:.1f} KiB'


def _edit_waves(panel, library, queued_updates, check, lines):
    """Keep one palette open. Each wave has the same mix of edits and bursts."""
    from PyQt6.QtTest import QTest
    from qutebrowser.qt.core import Qt

    edits = ('git', 'github', 'githbu', 'ytbe', 'calendar', 'zzzxxx', 'field notes', 'gthb notes',
             'g', 'gt', 'gth', 'gthb', 'gth', 'gt', 'g')
    field = panel.field
    field.selectAll()
    QTest.keyClicks(field, 'g')
    queued_updates()
    check('g')
    lines.append('Sustained edits through final queued Qt updates (one palette, untraced):')
    for wave in range(1, 5):
        samples = []
        for text in edits * 2:
            before = field.text()
            if text.startswith(before):
                keys = text[len(before):]
            elif text == before[:-1]:
                keys = None  # Backspace rather than replacing the prefix.
            else:
                field.selectAll()
                keys = text
            start = perf_counter_ns()
            if keys is None:
                QTest.keyClick(field, Qt.Key.Key_Backspace)
            else:
                # Supersede intermediate searches without draining Qt.
                QTest.keyClicks(field, keys)
            queued_updates()
            samples.append(elapsed(start))
            check(text)
        if wave == 1:
            first = samples
        lines.append(f'Wave {wave}: {summary(samples)}{_cache_note(panel, library)}')
    lines.append(f'Last minus first edit wave: median={median(samples) - median(first):+.2f} ms '
                 f'p95={_p95(samples) - _p95(first):+.2f} ms')


def _sessions(win, library, settle, lines):
    """Trace only the churn phase, never the latency samples or heap walk."""
    import gc
    import tracemalloc
    import weakref
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.mainwindow.mainwindow import MainWindow
    from qutebrowser.qt.core import QEvent
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    def flush():
        QApplication.processEvents()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def session(window, typed):
        CommandRunner(window.win_id).run('aurora')
        panel = window._zen_aurora
        palettes.append(weakref.ref(panel))
        catalogs.append(weakref.ref(panel.catalog))
        for text in ('field notes', 'zzzxxx', 'gthb'):
            if typed:
                panel.field.selectAll()
                QTest.keyClicks(panel.field, text)
            else:
                panel.field.setText(text)
                panel.refresh()
            settle(panel)
        assert panel.pages[0].title.startswith('GitHub')
        panel.dismiss()
        flush()

    def batch(count, new_window, typed):
        for _ in range(count):
            if new_window:
                run('open -w about:blank')
                peer = until(lambda: next((w for w in objreg.window_registry.values() if w is not win), None),
                             'New window did not open')
                windows.append(weakref.ref(peer))
                session(peer, typed)
                win_id = peer.win_id
                peer.close()
                del peer
                flush()
                until(lambda: win_id not in objreg.window_registry, 'Window did not close')
            else:
                session(win, typed)
            assert MainWindow._zen_aurora_library.history is library.history
        flush()
        gc.collect()

    def survivors():
        counts = {name: sum(ref() is not None for ref in refs)
                  for name, refs in (('panels', palettes), ('catalogs', catalogs), ('windows', windows)) if refs}
        live = ', '.join(f'{name}={count}/{len(palettes)}' for name, count in counts.items())
        assert not counts['panels'] and not counts['catalogs'], live
        return live

    run = CommandRunner(win.win_id).run
    flush()
    gc.collect()
    lines.append('New Python allocations across the browser during churn (includes harness); '
                 'live weakrefs after deferred deletes + GC:')
    for new_window, count in ((False, 12), (True, 4)):
        palettes, catalogs, windows = [], [], []
        tracemalloc.start()
        try:
            batch(count, new_window, typed=False)
            retained, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        mode = 'new windows' if new_window else 'same window'
        lines.append(f'{count} palettes × 3 searches ({mode}): retained={retained / 1024:.1f} KiB '
                     f'peak={peak / 1024:.1f} KiB; {survivors()}')

    lines.append('Window waves (one new window × 3 typed bursts each; cumulative trace and weakrefs):')
    palettes, catalogs, windows = [], [], []
    tracemalloc.start()
    try:
        for wave in range(1, 5):
            batch(1, new_window=True, typed=True)
            retained, peak = tracemalloc.get_traced_memory()
            if wave == 1:
                first = retained
            lines.append(f'Wave {wave}: retained={retained / 1024:.1f} KiB '
                         f'peak={peak / 1024:.1f} KiB; {survivors()}')
    finally:
        tracemalloc.stop()
    lines.append(f'Last minus first post-GC retained: {(retained - first) / 1024:+.1f} KiB')


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.browser import history
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.mainwindow.mainwindow import MainWindow
    from qutebrowser.qt.core import QEvent, QEventLoop, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg, standarddir

    # Let Qt block until there is real work, not a fixed polling interval.
    # A single-shot deadline also wakes the dispatcher if delivery breaks.
    deadline = QTimer()
    deadline.setSingleShot(True)

    def settle(panel):
        if getattr(panel, '_pending', None) is not None:
            deadline.start(5000)
            while panel._pending is not None:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.WaitForMoreEvents)
                assert deadline.isActive(), f'Search did not settle: {panel.query}'
            deadline.stop()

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
        loaded = elapsed(start)
        library = MainWindow._zen_aurora_library
        store = library.history
        turns = []
        deadline.start(15000)
        while store.timer.isActive():
            tick = perf_counter_ns()
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.WaitForMoreEvents)
            turns.append(elapsed(tick))
            assert deadline.isActive(), 'Index did not finish loading'
        deadline.stop()
        queued = elapsed(start)
        worker = getattr(library, 'worker', None)
        if worker is not None:
            worker.barrier()
        lines.append(f'Feature reload through idle index ready: {elapsed(start):.2f} ms '
                     f'(reload returned at {loaded:.2f} ms, Qt scan done at {queued:.2f} ms)')
        if turns:
            lines.append('Qt event turns during idle build: ' + summary(turns))
        assert len(store.pages.order) == size, (len(store.pages.order), size)
        start = perf_counter_ns()
        catalog = MainWindow._zen_aurora_catalog(win)
        assert catalog.pages('g', 'all')
        lines.append(f'First catalog + g: {elapsed(start):.2f} ms')
        lines.append(f'Reachable Python history index (pages + visits): {_history_bytes(library) / 2**20:.2f} MiB')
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
        # Compare final destinations, in order, against the synchronous API.
        # Capture after the inserts, which can evict the oldest seeded URLs.
        expected = {text: [p.url for p in catalog.pages(text, 'all')] for text in _QUERIES}
        run('aurora')
        panel = win._zen_aurora
        until(lambda: panel.isVisible() and panel.field.hasFocus(), 'Palette not visible')

        def check(text):
            assert panel.field.text() == text and panel.query == text
            assert [p.url for p in panel.pages] == expected[text], text

        submit = []
        refresh = []
        ui = []
        for _ in range(4):
            for text in _QUERIES:
                panel.field.setText(text)
                start = perf_counter_ns()
                panel.refresh()
                submit.append(elapsed(start))
                settle(panel)
                refresh.append(elapsed(start))
                panel.surface.repaint()
                ui.append(elapsed(start))
                check(text)
        lines.append('Palette refresh call, mixed: ' + summary(submit))
        lines.append('Palette through final model + layout, mixed: ' + summary(refresh))
        lines.append('Palette through final model + forced repaint, mixed: ' + summary(ui))
        # Normal typing queues dirty regions instead of forcing the entire
        # palette to paint. Include key handling, layout and Qt delivery, not
        # a wait for a display frame or a compositor in the offscreen backend.
        def queued_updates():
            settle(panel)
            QApplication.processEvents()
            QApplication.sendPostedEvents(None, QEvent.Type.UpdateRequest)

        handling = []
        typing = []
        for text in _QUERIES:
            panel.field.selectAll()
            QApplication.processEvents()
            for char in text:
                start = perf_counter_ns()
                QTest.keyClicks(panel.field, char)
                handling.append(elapsed(start))
                queued_updates()
                typing.append(elapsed(start))
            check(text)
        lines.append('Single key handling: ' + summary(handling))
        lines.append('Single key through final queued Qt updates: ' + summary(typing))

        # No event-loop drain between edits. Include delivery of the final
        # result, not just submission of a burst of now-obsolete searches.
        dispatch, burst, tail = [], [], []
        for _ in range(4):
            for text in ('githbu', 'ytbe', 'zzzxxx', 'field notes', 'gthb notes'):
                panel.field.selectAll()
                QApplication.processEvents()
                start = perf_counter_ns()
                QTest.keyClicks(panel.field, text[:-1])
                last = perf_counter_ns()
                QTest.keyClicks(panel.field, text[-1])
                dispatch.append(elapsed(start))
                queued_updates()
                tail.append(elapsed(last))
                burst.append(elapsed(start))
                check(text)
        lines.append('Burst key handling: ' + summary(dispatch))
        lines.append('Burst through final queued Qt updates: ' + summary(burst))
        lines.append('Last key of burst through final queued Qt updates: ' + summary(tail))
        _edit_waves(panel, library, queued_updates, check, lines)
        panel.dismiss()
        del panel
        _sessions(win, library, settle, lines)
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
