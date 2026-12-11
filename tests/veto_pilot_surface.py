"""Single-use Qt6 WebEngine measurement surface for a disposable pilot process."""
import json
import re
from math import isfinite
from time import monotonic


_ARTICLE_PATH = r'/tech/[0-9]+/(?=[a-z0-9-]*[a-z])[a-z0-9]+(?:-[a-z0-9]+)*'

# ApplicationWorld: no content or credentials in diagnostics. The only DOM
# write is an optional scroll to a reviewed link; clicks are native below.
_PROBE = r'''((expected, destination, action, selector, popupDocument, pinned, headline) => {
    const endpoint = s => { const u = new URL(s); return u.origin + u.pathname; };
    if ((popupDocument ? endpoint(location.href) !== expected : location.href !== expected) ||
        !document.body) return 'pending';
    const rendered = e => e.checkVisibility({opacityProperty:true, visibilityProperty:true}) &&
        e.getClientRects().length && e.getBoundingClientRect().width > 0 &&
        e.getBoundingClientRect().height > 0;
    const title = document.title.trim();
    const text = document.body.innerText.trim();
    const head = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"]')]
        .find(e => rendered(e) && e.innerText.trim());
    const leading = title + '\n' + (head?.innerText || '') + '\n' + text.slice(0, 300);
    if (/just a moment|^attention required|checking your browser|verify (?:that )?you are human|performing security verification|enable javascript and cookies to continue/i.test(leading) ||
        [...document.querySelectorAll('#challenge-running,#challenge-stage,iframe[src*="challenges.cloudflare.com"],iframe[title*="reCAPTCHA"]')].some(rendered)) return 'challenge';
    if ([...document.querySelectorAll('dialog[open],[aria-modal="true"],[role="dialog"],#onetrust-banner-sdk,iframe[title*="consent" i]')].some(rendered) ||
        /^(?:before you continue|consent required|privacy preferences)/im.test(leading)) return 'consent-or-dialog';
    const editorial = pinned !== null;
    const restricted = /\b(?:paywall|(?:subscribe(?: now)?|sign in|log in) to (?:continue|(?:keep )?read(?:ing)?)|(?:article|story) is (?:only )?for subscribers|subscription required|unlock (?:this|the) (?:article|story))\b/i;
    if (editorial && (restricted.test(text) ||
        [...document.querySelectorAll('input[type="password"],input[autocomplete="username"],' +
            '[data-paywall],#paywall,.paywall')].some(rendered) ||
        /^(?:sign in|log in|subscribe|consent|privacy choices|verify your identity)(?:$| [|–-])/im.test(
            title + '\n' + (head?.innerText || ''))))
        return 'restricted-content';
    const status = performance.getEntriesByType('navigation')[0]?.responseStatus || 0;
    if (status >= 400 || /^(?:(?:error\s+)?(?:403|404|429|50[0-9])\b|access denied\b|page not found\b|site can.t be reached|service unavailable\b|bad gateway\b|error loading page\b)/im.test(leading)) return 'error';
    if (document.readyState === 'loading' || !title) return 'pending';
    const ok = status >= 200 && status < 300 ? 'http-ok' : 'dom-ok';
    const point = e => {
        const r = e.getBoundingClientRect(), left = Math.max(0,r.left), right = Math.min(innerWidth,r.right);
        const top = Math.max(0,r.top), bottom = Math.min(innerHeight,r.bottom);
        if (right-left < 2 || bottom-top < 2) return 'offscreen';
        const x = Math.floor((left+right)/2), y = Math.floor((top+bottom)/2);
        return e.contains(document.elementFromPoint(x,y)) ? [x,y] : 'link-obscured';
    };
    const normalize = s => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
    const hidden = '[inert],[hidden],[aria-hidden="true"],[aria-disabled="true"]';
    const headings = () => [...document.querySelectorAll('h1')]
        .filter(e => rendered(e) && !e.closest(hidden));
    // Compare the clicked headline across full document loads without copying
    // any editorial text out of ApplicationWorld. Compare exact text for SPA.
    const signature = s => {
        let h = 2166136261;
        for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
        return s.length + ':' + (h >>> 0);
    };
    const excluded = 'aside,footer,form,[role="dialog"],dialog,' + hidden;
    const side = 'nav,[role="navigation"],' + excluded;
    const content = 'article,main,[role="main"]';
    if (action === 'article' || action === 'spa-article') {
        const spa = action === 'spa-article';
        const name = performance.getEntriesByType('navigation')[0]?.name;
        const prior = globalThis.__vetoPilotSelection;
        if (spa ? !prior || name !== prior.document || prior.present : name !== expected)
            return 'pending';
        for (const h of headings()) {
            const title = normalize(h.innerText);
            if (signature(title) !== headline || (spa && title !== prior.title) || h.closest(side)) continue;
            const root = h.closest(content);
            if (!root) continue;
            const seen = new Set();
            let exposed = Array.isArray(point(h));
            const vocabulary = new Set();
            let chars = 0, words = 0;
            for (const p of root.querySelectorAll('p')) {
                if (p.closest(content) !== root || p.closest(side + ',header') || !rendered(p)) continue;
                const copy = p.innerText.trim();
                if (copy.length < 40 || seen.has(copy) || (spa && prior.prose.has(signature(copy))) ||
                    p.querySelector('a')?.innerText.trim() === copy ||
                    /\b(?:lorem ipsum|placeholder|loading content|javascript (?:is )?required)\b/i.test(copy))
                    continue;
                seen.add(copy);
                exposed ||= Array.isArray(point(p));
                chars += copy.length;
                const terms = normalize(copy).split(' ');
                for (const word of terms) vocabulary.add(word);
                words += terms.length;
                if (exposed && seen.size >= 2 && chars >= 180 && words >= 30 && vocabulary.size >= 16)
                    return ok;
            }
        }
        return 'pending';
    }
    if (popupDocument) {
        // No interaction, form values, body text, URLs or OAuth parameters leave this world.
        // Require a real, hit-testable provider choice or a labeled identity form.
        const identity = /\b(?:sign[ -]?in|log[ -]?in|choose an account|identify yourself)\b/i;
        for (const e of document.querySelectorAll('button,a[href],[role="button"],input')) {
            if (!rendered(e) || e.disabled || !Array.isArray(point(e))) continue;
            const label = (e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '');
            if (/\b(?:sign[ -]?in|log[ -]?in|continue)\s+(?:with|using)\s+\S/i.test(label) ||
                (identity.test(leading) && e.matches('input[type="email"],input[type="password"],' +
                    'input[autocomplete="username"],input[autocomplete="email"]'))) return ok;
        }
        return 'pending';
    }
    if (!head || text.length < 20) return 'pending';
    if (action === 'timing') {
        return performance.getEntriesByType('resource').some(e =>
            e.initiatorType === 'script' && endpoint(e.name) === endpoint(destination));
    }
    const links = document.links;
    const sectionHeading = url => {
        if (editorial) return headings().some(e => /^(?:tech|tech news)$/i.test(e.innerText.trim()));
        const words = new URL(url).pathname.split('/').filter(Boolean).pop()?.replace(/[-_]/g,' ').toLowerCase();
        return Boolean(words && [...document.querySelectorAll('h1,[role="heading"][aria-level="1"]')]
            .some(e => rendered(e) && e.innerText.toLowerCase().includes(words)));
    };
    if (action === 'category' || action === 'spa-category') {
        // A same-document transition has no new response or navigation callback.
        // Verify that the original navigation remained, and the destination's
        // section name is in a rendered heading, not just in a menu or new URL.
        if (editorial && (!sectionHeading(expected) || (action === 'category' &&
            performance.getEntriesByType('navigation')[0]?.name !== expected))) return 'pending';
        if (action === 'spa-category') {
            if (performance.getEntriesByType('navigation')[0]?.name !== destination ||
                !sectionHeading(expected)) return 'pending';
        }
        for (const a of links) {
            if (a.origin === location.origin && a.href !== expected && a.pathname !== '/' &&
                !a.closest('header,nav,footer') && rendered(a) && a.innerText.trim())
                return ok;
        }
        return 'pending';
    }
    if (action === 'ready') return ok;
    const popup = Boolean(selector);
    const candidates = popup ? document.querySelectorAll(selector) : links;
    if (popup && candidates.length !== 1) return 'link-unavailable';
    const story = editorial && expected === destination;
    const pathPattern = new RegExp('^ARTICLE_PATH_PATTERN$');
    const unsafeLabel = /\b(?:sponsored|sponsor|advert(?:isement|orial)?|paid (?:post|content|partnership)|partner content|paywall|subscribe|subscription|subscribers? only|sign in|log in|consent)\b/i;
    const unsafeContext = a => {
        if (a.closest(excluded +
            ',[rel~="sponsored" i],[rel~="nofollow" i],[rel~="ugc" i],[data-ad],[data-ad-slot],[data-sponsored],[data-paywall],' +
            'button,[role="button"],[contenteditable="true"]')) return true;
        if (unsafeLabel.test(a.innerText + ' ' + (a.getAttribute('aria-label') || '') + ' ' +
                a.pathname.replaceAll('-', ' '))) return true;
        for (let e = a; e && e !== document.body; e = e.parentElement) {
            if (/(?:^|[\s:_-])(?:ad|ads|advertisement|advertorial|sponsor(?:ed)?|paywall|consent)(?:$|[\s:_-])/i
                .test([e.id, e.className, e.getAttribute('aria-label')].join(' '))) return true;
            // A sponsorship disclosure may be a sibling label, not an attribute
            // of the link. Inspect its card even if it is plain, unclassed HTML.
            if (story && !e.matches('main,[role="main"]') && (e.matches('article,li,figure') ||
                (e.childElementCount > 1 && e.querySelectorAll('a[href]').length <= 2)) &&
                unsafeLabel.test(e.innerText)) return true;
        }
        return false;
    };
    let offscreen, obscured = false;
    for (const a of candidates) {
        if (a.hasAttribute('download') || !rendered(a) ||
            a.closest('[aria-modal="true"],[role="dialog"],dialog,[inert],[aria-disabled="true"]')) continue;
        if (popup) {
            if (a.matches('a[href]')) {
                if (!/^https?:$/.test(a.protocol) || a.username || a.password ||
                    endpoint(a.href) !== destination) continue;
            } else if (!a.matches('button,input[type="button"]') || a.disabled ||
                       (a.form && a.type !== 'button')) continue;
        } else {
            const target = (a.target || document.querySelector('base[target]')?.target || '').toLowerCase();
            if (editorial) {
                if ((target && target !== '_self') || a.origin !== location.origin ||
                    !a.matches('a[href]') || a.hasAttribute('ping') || (a.hasAttribute('role') && a.role !== 'link') ||
                    ![a.pathname, location.origin + a.pathname].includes(a.getAttribute('href')) ||
                    a.href !== location.origin + a.pathname) continue;
                if (story) {
                    const title = normalize(a.innerText);
                    if (!pathPattern.test(a.pathname) || (pinned && a.pathname !== pinned) ||
                        !a.closest(content) || a.closest('nav,[role="navigation"]') ||
                        title.length < 8 || title.length > 400 || !title.includes(' ') ||
                        /^(?:read more|click here|learn more|continue reading|coming soon|article title|loading\b|placeholder\b)/.test(title))
                        continue;
                } else if (a.href !== destination || normalize(a.innerText) !== 'tech') continue;
                if (unsafeContext(a)) continue;
            } else if (a.href !== destination || a.origin !== location.origin || (target && target !== '_self') ||
                       !a.innerText.trim()) continue;
        }
        const pos = point(a);
        if (Array.isArray(pos)) {
            if (editorial) {
                const hit = document.elementFromPoint(...pos);
                if (hit.closest('a,button,input,select,textarea,[role="button"]') !== a) continue;
                if (story) {
                    const title = normalize(a.innerText);
                    const prose = new Set();
                    for (const p of document.querySelectorAll('p')) {
                        if (p.closest(content) && rendered(p)) prose.add(signature(p.innerText.trim()));
                    }
                    globalThis.__vetoPilotSelection = {title, prose, present: headings().some(
                        h => normalize(h.innerText) === title),
                        document: performance.getEntriesByType('navigation')[0]?.name};
                    return [...pos, a.pathname, signature(title)];
                }
            }
            return [...pos, !popup && sectionHeading(destination)];
        }
        if (pos === 'offscreen') offscreen ??= a;
        else obscured = true;
    }
    if (obscured) return 'link-obscured';
    if (offscreen && action === 'find-scroll') {
        offscreen.scrollIntoView({behavior:'instant', block:'center', inline:'nearest'});
        return 'scrolled';
    }
    return 'link-unavailable';
})'''.replace('ARTICLE_PATH_PATTERN', _ARTICLE_PATH)


class _Unavailable(Exception):
    """Only controlled, aggregate-friendly reason codes may leave the surface."""


def visit(tab, home, destination, tag_url, *, timeout=15, flow='link', trigger='', landing='',
          article_path='') -> dict:
    """Measure one normal blank tab after mode activation; quit the process next.

    The launcher owns isolation, strict TLS, unknown-scheme and permission
    settings and an outer process deadline. Safety hooks deliberately survive
    return, including on failure: the still-live document must never regain
    the ability to spawn a window, download, or navigate during teardown.
    """
    from PyQt6.QtTest import QTest
    from qutebrowser.extensions import interceptors
    from qutebrowser.misc import objects
    from qutebrowser.qt import sip
    from qutebrowser.qt.core import QPoint, Qt, QUrl
    from qutebrowser.qt.webenginecore import QWebEngineLoadingInfo as Loading, QWebEngineSettings
    from qutebrowser.utils import message, objreg

    if not (isfinite(timeout) and timeout > 0):
        raise ValueError('invalid pilot deadline')
    end = monotonic() + timeout
    article = flow == 'article'
    result = dict(home_ok=False, flow_ok=False, requests=0, blocked=0, tag_seen=0,
                  tag_blocked=0, popup_attempts=0, nav_guard=0, download_guard=0,
                  home_tag_seen=0, home_tag_blocked=0, tag_labeled=bool(tag_url), home_tag_timing=None,
                  popup_unexpected=0, popup_veto_denied=0, popup_guard=0, popup_verified=False,
                  media_guard=0, method_guard=0, reason='ok')
    if article:
        result.update(section_ok=False, article_ok=False, article_path='')
    view = tab._widget
    page = view.page()
    profile = page.profile()
    if profile.isOffTheRecord() or page.url().toString() not in ('', 'about:blank'):
        return {**result, 'reason': 'requires-fresh-normal-tab'}
    popup = flow == 'popup'
    if (flow not in ('link', 'popup', 'article') or bool(trigger) != popup or (landing and not popup) or
            (article_path and (not article or not re.fullmatch(_ARTICLE_PATH, article_path)))):
        raise ValueError('invalid pilot flow')
    home, destination = map(QUrl, (home, destination))
    tag = QUrl(tag_url) if tag_url else None
    final = QUrl(landing) if landing else destination
    encoded = QUrl.ComponentFormattingOption.FullyEncoded

    def origin(url):
        return url.scheme(), url.host(), url.port(443 if url.scheme() == 'https' else 80)

    def endpoint(url):
        return (origin(url), url.path(encoded) or '/') if url is not None and not url.userInfo() else None

    if (any(not u.isValid() or u.scheme() not in ('http', 'https') or not u.host() or
            u.userInfo() or u.hasFragment() for u in (home, destination, final, tag) if u is not None) or
            (not popup and origin(home) != origin(destination)) or home == destination or
            (popup and (destination.hasQuery() or final.hasQuery() or (landing and final == destination)))):
        raise ValueError('invalid pilot endpoints')
    if article and (home.path() != '/' or destination.path(encoded) != '/tech' or
                    home.hasQuery() or destination.hasQuery() or
                    (home.scheme() != 'https' and not (home.host().endswith('.test') or
                     home.host() in ('localhost', '127.0.0.1', '::1')))):
        raise ValueError('invalid article flow endpoints')
    article_url = None
    headline = ''
    tag_key = endpoint(tag)
    first_key, final_key = endpoint(destination), endpoint(final)
    popup_keys = (first_key, final_key) if popup else ()
    expected, admitted, sealed = home, False, False
    prompt = False
    opener_load = child_load = None
    child = child_page = None
    child_step = 0  # 0: blank, 1: first approved URL, 2: optional approved HTTP redirect.
    first_child_attempt = False
    popup_issue = None
    source_has_heading = False
    grant_until = 0.0
    native_accept = type(page).acceptNavigationRequest
    native_create = type(view).createWindow
    nav = page.NavigationType
    slot = objects._veto_slot
    native_policy = slot.navigation

    def policy(owner, source, url, kind):
        nonlocal popup_issue
        denied = native_policy(owner, source, url, kind)
        if denied and kind == 'popup' and owner is page:
            if not popup or endpoint(url) != first_key:
                result['popup_veto_denied'] += 1
            else:
                popup_issue = 'popup-veto-denied'
        elif denied and popup and kind == 'redirect' and owner is child_page and endpoint(url) == final_key:
            popup_issue = 'popup-veto-denied'
        return denied

    def accept(owner, url, kind, main):
        nonlocal admitted, child_step, first_child_attempt, popup_issue
        if sealed or kind == nav.NavigationTypeFormSubmitted:
            result['nav_guard'] += 1
            if not sealed and popup and owner is child_page:
                result['popup_guard'] += 1
                popup_issue = 'popup-form-guard'
            return False
        if not main:
            if url.scheme() in ('http', 'https', 'about', 'blob', 'data'):
                return native_accept(owner, url, kind, main)
        elif owner is page:
            if not admitted and url == expected and (expected == home or kind == nav.NavigationTypeLinkClicked):
                admitted = native_accept(owner, url, kind, main)
                return admitted
        elif owner is child_page:
            if url == QUrl('about:blank') and not first_child_attempt:
                return native_accept(owner, url, kind, main)
            initial = not first_child_attempt
            first_child_attempt = True
            allowed = (popup and
                       ((initial and endpoint(url) == first_key) or
                        (child_step == 1 and landing and kind == nav.NavigationTypeRedirect and
                         endpoint(url) == final_key)))
            if url.scheme() in ('http', 'https') and not url.userInfo():
                if initial and not allowed:
                    result['popup_unexpected'] += 1
                # Real qute and Veto decisions get first refusal on the URL,
                # but no unreviewed destination can leave the throttle.
                if not native_accept(owner, url, kind, main):
                    if popup and popup_issue is None:
                        popup_issue = 'popup-native-denied' if allowed else 'popup-unexpected-destination'
                    return False
                if allowed:
                    child_step += 1
                    return True
            result['popup_guard'] += 1
            if popup:
                popup_issue = 'popup-navigation-guard'
        result['nav_guard'] += 1
        return False

    def live_tabs():
        return {t for w in objreg.window_registry.values() for t in w.tabbed_browser.widgets()}

    def create(owner, kind):
        nonlocal grant_until, child, child_page
        result['popup_attempts'] += 1
        if sealed or owner is not view or page.url() != home or monotonic() >= grant_until:
            result['popup_guard'] += 1
            return None
        # Chromium's automatic-tab permission is OFF. A single native press
        # admits at most one shell, even if its URL is later denied or it closes.
        grant_until = 0.0
        previous = live_tabs()
        created = native_create(owner, kind)
        if created is None:
            return None
        new = next((t for t in live_tabs() - previous if t._widget is created), None)
        if new is None or created.page().profile() is not profile:
            result['popup_guard'] += 1
            return None
        child, child_page = new, created.page()
        child_page.loadingChanged.connect(loading_child)
        return created

    def deny_download(item):
        result['download_guard'] += 1
        item.cancel()

    def deny_prompt(*args, **kwargs):
        nonlocal prompt
        prompt = True
        return None  # No answers, credentials or consent; stop the visit.

    # Disconnect before qute can prompt, dispatch a file or accept a PDF.
    manager = objreg.get('webengine-download-manager')
    profile.downloadRequested.disconnect(manager.handle_download)
    profile.downloadRequested.connect(deny_download, Qt.ConnectionType.DirectConnection)
    slot.navigation = policy
    type(view).createWindow = create
    type(page).acceptNavigationRequest = accept
    message.ask = deny_prompt
    message.ask_async = deny_prompt

    def measured(u):
        return u in (home, destination) or (article_url is not None and u == article_url) or (
            popup and endpoint(u) in popup_keys)

    def observe(request):
        url = request.request_url
        kind = request.resource_type
        main = kind in (interceptors.ResourceType.main_frame, interceptors.ResourceType.preload_main_frame)
        if url.scheme() in ('http', 'https') and (measured(request.first_party_url) or (main and measured(url))):
            # Registered last, AFTER stock and Veto. No inference from a failed
            # fetch, total third-party volume, or hypothetical rule match.
            result['requests'] += 1
            result['blocked'] += int(request.is_blocked)
            if tag is not None and kind == interceptors.ResourceType.script and endpoint(url) == tag_key:
                result['tag_seen'] += 1
                result['tag_blocked'] += int(request.is_blocked)
                if phase == 'home' and request.first_party_url == home:
                    # Actual pre-click request, even if a consent dialog stops the DOM probe.
                    result['home_tag_seen'] += 1
                    result['home_tag_blocked'] += int(request.is_blocked)
        # Separate experiment containment; these are NOT blocker decisions.
        if url.scheme() in ('http', 'https') and bytes(request._webengine_info.requestMethod()) not in (
                b'GET', b'HEAD', b'OPTIONS'):
            result['method_guard'] += 1
            request.block()
        elif main and (sealed or (url != expected and not (popup and child_step and
                endpoint(url) == (final_key if child_step == 2 else first_key)))):
            result['nav_guard'] += 1
            request.block()
        elif kind == interceptors.ResourceType.media and not request.is_blocked:
            result['media_guard'] += 1
            request.block()

    interceptors.register(observe)

    def loading(info):
        nonlocal opener_load
        if info.url() == expected:
            opener_load = info.status(), info.isErrorPage(), info.errorCode()

    def loading_child(info):
        nonlocal child_load
        if endpoint(info.url()) == final_key:
            child_load = info.status(), info.isErrorPage(), info.errorCode()

    page.loadingChanged.connect(loading)

    def tick():
        if popup_issue is not None:
            raise _Unavailable(popup_issue)
        if result['download_guard']:
            raise _Unavailable('download-attempt')
        if monotonic() >= end:
            if popup and phase == 'flow':
                if not result['popup_attempts']:
                    raise _Unavailable('popup-unobserved')
                if child is None:
                    raise _Unavailable('popup-shell-guard' if result['popup_guard'] else 'popup-no-native-shell')
                raise _Unavailable('popup-identity-unverified' if child_step else 'popup-destination-unobserved')
            raise _Unavailable('timeout')
        if prompt:
            raise _Unavailable('browser-prompt')
        QTest.qWait(20)

    def probe(action='ready', *, identity=False):
        if sip.isdeleted(page) or tab.pending_removal or (identity and
                (sip.isdeleted(child_page) or child.pending_removal)):
            raise _Unavailable('tab-closed')
        observed = final if identity else expected
        compare = tag if action == 'timing' else home if action == 'spa-category' else destination
        args = [observed.toString(encoded), compare.toString(encoded), action, trigger, identity,
                article_path if article else None, headline]
        answers = []
        (child if identity else tab).run_js_async(
            _PROBE + '(' + ','.join(map(json.dumps, args)) + ')', answers.append)
        while not answers:
            tick()
        value = answers[0]
        load = child_load if identity else opener_load
        if isinstance(value, str) and value in ('challenge', 'consent-or-dialog', 'restricted-content', 'error'):
            raise _Unavailable(value)
        if load and (load[1] or load[2] >= 400 or load[0] in
                     (Loading.LoadStatus.LoadFailedStatus, Loading.LoadStatus.LoadStoppedStatus)):
            raise _Unavailable('load-error')
        return value

    def ready(*, identity=False):
        while True:
            tick()
            if identity and (child is None or child_step != (2 if landing else 1)):
                continue
            section = expected == destination and not popup
            action = ('category' if admitted else 'spa-category') if section else 'ready'
            if article_url is not None and expected == article_url:
                action = 'article' if admitted else 'spa-article'
            value = probe(action, identity=identity)
            load = child_load if identity else opener_load
            if identity:
                at_target = endpoint(child_page.url()) == final_key and page.url() == home
            else:
                at_target = page.url() == expected and (
                    admitted or (action == 'spa-category' and not source_has_heading) or action == 'spa-article')
            dom_complete = action in ('spa-category', 'spa-article') or (
                load and load[0] == Loading.LoadStatus.LoadSucceededStatus)
            if at_target and (value == 'http-ok' or (value == 'dom-ok' and dom_complete)):
                return
            # Slow images shouldn't monopolize the visit. An interactive DOM plus
            # Navigation Timing's successful HTTP status proves the main document.
            for _ in range(4):
                tick()

    def dwell():
        until = monotonic() + 1.0
        while monotonic() < until:
            tick()

    def click():
        nonlocal expected, admitted, opener_load, grant_until, source_has_heading, article_url, headline
        story = article and expected == destination
        point = probe('find-scroll')
        if point == 'scrolled':
            tick()
            point = probe('find')
        if not isinstance(point, list) or len(point) != (4 if story else 3):
            raise _Unavailable('link-obscured' if point == 'link-obscured' else 'link-unavailable')
        if view.settings().testAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows):
            raise _Unavailable('automatic-popups-enabled')
        target = view.focusProxy()
        scale = view.zoomFactor()
        pos = QPoint(round(point[0] * scale), round(point[1] * scale))
        window = view.window()
        if (target is None or not view.isVisible() or
                window.childAt(view.mapTo(window, pos)) is not target):
            raise _Unavailable('browser-link-obscured')
        # One gesture per reviewed hop. No setUrl, DOM click, events or reload.
        if story:
            path, headline = point[2:]
            if not isinstance(path, str) or not re.fullmatch(_ARTICLE_PATH, path) or (
                    article_path and article_path != path):
                raise _Unavailable('link-unavailable')
            article_url = QUrl(destination)
            article_url.setPath(path)
            expected, admitted, opener_load = article_url, False, None
            result['article_path'] = path
        elif not popup:
            source_has_heading = point[2]
            expected, admitted, opener_load = destination, False, None
        if not article:
            grant_until = monotonic() + 1
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.mapFrom(view, pos))

    def follow():
        nonlocal grant_until
        click()
        ready(identity=popup)
        grant_until = 0.0
        dwell()
        ready(identity=popup)

    phase = 'home'
    try:
        tab.load_url(home)
        ready()
        dwell()
        ready()
        result['home_ok'] = True
        if tag is not None:
            timing = probe('timing')
            if isinstance(timing, bool):
                result['home_tag_timing'] = timing
        phase = 'flow'
        follow()
        if article:
            result['section_ok'] = True
            phase = 'article'
            follow()
            result['article_ok'] = True
        if popup:
            ready()  # The original tab must still show its intact reviewed home.
            result['popup_verified'] = True
        result['flow_ok'] = True
    except _Unavailable as exc:
        result['reason'] = f'{phase}-{exc}'
    finally:
        sealed = True  # Fail closed until the disposable process exits.
    return result.copy()
