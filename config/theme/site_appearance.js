(paint, editorCSS) => {
    if (globalThis.__quteSiteAppearance) return;
    const root = document.documentElement;
    if (!root) return;
    const forced = matchMedia('(forced-colors: active)');
    const mode = 'data-color-mode';
    const observer = new MutationObserver(refresh);
    let primer = false, authoredMode, palette, extra;

    function remember(records) {
        // Our own writes are made with the observer disconnected. Even a site
        // explicitly setting dark while it's already dark is an authored choice.
        if (primer && records.some(r => r.target === root && r.attributeName === mode)) {
            authoredMode = root.getAttribute(mode);
        }
    }

    function restorePrimer() {
        if (!primer) return;
        primer = false;
        if (root.getAttribute(mode) === authoredMode) return;
        if (authoredMode === null) root.removeAttribute(mode);
        else root.setAttribute(mode, authoredMode);
    }

    function refresh(records = []) {
        remember(records);
        remember(observer.takeRecords());
        // Respect the site's native theme contract and any external theme's lock.
        observer.disconnect();
        const blocked = forced.matches || root.hasAttribute('data-darkreader-mode') ||
            root.hasAttribute('data-wp-dark-mode-preset') ||
            document.head?.querySelector('meta[name="darkreader"], meta[name="darkreader-lock"]');
        const nativePalette = root.getAttribute('data-dark-theme') && root.hasAttribute('data-light-theme') &&
            ['light', 'dark', 'auto'].includes(root.getAttribute(mode));
        if (blocked || nativePalette) {
            palette?.disable();
            palette = null;
        }
        if (!blocked && nativePalette) {
            if (!primer) authoredMode = root.getAttribute(mode);
            primer = true;
            if (root.getAttribute(mode) !== 'dark') root.setAttribute(mode, 'dark');
        } else {
            restorePrimer();
            if (!blocked && !palette) {
                extra = editorCSS();
                palette = paint(extra);
            }
        }
        // Style updates belong to the palette. Observe only native theme switches here.
        observer.observe(root, {attributes: true, attributeFilter: [
            mode, 'data-light-theme', 'data-dark-theme', 'data-darkreader-mode', 'data-wp-dark-mode-preset'
        ]});
    }

    const routeChanged = () => {
        if (palette && editorCSS() !== extra) {
            palette.disable();
            palette = null;
            refresh();
        }
    };
    const mediaChanged = () => refresh();
    function disable() {
        remember(observer.takeRecords());
        observer.disconnect();
        forced.removeEventListener('change', mediaChanged);
        window.navigation?.removeEventListener('currententrychange', routeChanged);
        palette?.disable();
        restorePrimer();
        delete globalThis.__quteSiteAppearance;
    }
    refresh();
    forced.addEventListener('change', mediaChanged);
    if (location.hostname === 'docs.google.com') window.navigation?.addEventListener('currententrychange', routeChanged);
    globalThis.__quteSiteAppearance = {disable};
}
