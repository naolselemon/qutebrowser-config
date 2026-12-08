(revision, baseCSS) => {
    'use strict';
    const previous = globalThis.__zenWebsiteTheme;
    if (previous?.revision === revision) {
        if (globalThis.__zenWebSettings) previous.configure(globalThis.__zenWebSettings);
        return;
    }
    if (previous) previous.dispose();

    const marker = 'data-zen-web';
    const readingMarker = 'data-zen-reading';
    const styleId = 'zen-website-style';
    let style = null;
    let styleText = null;
    let composedCSS = null;
    let article = null;
    let settings = null;
    let codeIslands = [];
    let codeCSS = '';
    let pending = false;
    let disposed = false;
    let scanArticle = true;
    let measureCode = false;
    let observer = null;
    let watched = null;
    const waitingForRoot = Symbol('waitingForRoot');
    const http = location.protocol === 'http:' || location.protocol === 'https:';
    const forcedColors = matchMedia('(forced-colors: active)');
    const darkAppearance = matchMedia('(prefers-color-scheme: dark)');
    const candidateSelector = 'article, [itemprop="articleBody"]';
    const articleMetadata = 'meta[property="og:type"][content="article"], [itemtype$="/Article"], [itemtype$="/NewsArticle"], [itemtype$="/BlogPosting"]';
    const editorSelector = '[role="application"], [contenteditable]:not([contenteditable="false"]), [role="textbox"]';
    const relevantSelector = `${candidateSelector}, ${articleMetadata}, ${editorSelector}`;

    function target() {
        const host = location.hostname;
        if (host === 'github.com') return 'github';
        if ((host === 'www.google.com' || host === 'google.com') &&
                (location.pathname === '/' || location.pathname === '/search' ||
                 location.pathname === '/webhp')) return 'google';
        if (host === 'www.youtube.com' || host === 'youtube.com') return 'youtube';
        if (host === 'duckduckgo.com' || host === 'start.duckduckgo.com' ||
                host === 'www.duckduckgo.com') return 'duckduckgo';
        if (host === 'www.qutebrowser.org' || host === 'qutebrowser.org') return 'qute';
        return '';
    }

    function readingArticle() {
        // An article element alone also describes chat messages and feed cards.
        // Require one substantial, titled article and reject editor/app pages.
        let node = null;
        for (const candidate of document.querySelectorAll(candidateSelector)) {
            if (candidate.parentElement?.closest(candidateSelector)) continue;
            if (node) return null;
            node = candidate;
        }
        if (!node || node.closest('nav, aside, [role="feed"], [role="list"], [role="dialog"]')) return null;
        if (document.querySelector(editorSelector)) return null;
        if ((!node.closest('main, [role="main"]') || !node.querySelector('h1')) &&
                !document.querySelector(articleMetadata)) return null;
        let count = 0;
        let size = 0;
        for (const paragraph of node.querySelectorAll('p')) {
            if (paragraph.closest('nav, aside, footer, form, pre, blockquote')) continue;
            count++;
            if (size < 1200) size += paragraph.textContent.trim().length;
            if (count >= 4 && size >= 1200) return node;
        }
        return null;
    }

    function clearMarkers() {
        document.documentElement?.removeAttribute(marker);
        if (article) article.removeAttribute(readingMarker);
        clearCode();
        article = null;
    }

    function preserveCode(node) {
        // Keep each original syntax/diff palette on its original surface.
        // This avoids guessing whether an unfamiliar highlighter is light/dark.
        const islands = [...node.querySelectorAll('pre, code, table')]
            .filter(element => !element.parentElement?.closest('pre, code, table'));
        if ((!measureCode || !islands.length) && islands.length === codeIslands.length &&
                islands.every((element, index) => element === codeIslands[index])) return;
        // Measure newly rendered SPA content with our article styles inactive.
        document.documentElement.removeAttribute(marker);
        node.removeAttribute(readingMarker);
        clearCode();
        codeIslands = islands;
        composedCSS = null;
        codeIslands.forEach((code, index) => {
            const color = getComputedStyle(code).color;
            let background = 'rgb(255, 255, 255)';
            for (let parent = code; parent; parent = parent.parentElement) {
                const value = getComputedStyle(parent).backgroundColor;
                if (value !== 'rgba(0, 0, 0, 0)' && value !== 'transparent') {
                    background = value;
                    break;
                }
            }
            code.setAttribute('data-zen-code', String(index));
            codeCSS += `@media screen and (forced-colors: none) { html[data-zen-web="article"] [data-zen-code="${index}"] { color: ${color} !important; background-color: ${background} !important; } }\n`;
        });
    }

    function clearCode() {
        if (!codeIslands.length) return;
        for (const code of codeIslands) code.removeAttribute('data-zen-code');
        codeIslands.length = 0;
        codeCSS = '';
        composedCSS = null;
    }

    function stop() {
        watch(null);
        clearMarkers();
        style?.remove();
    }

    function refresh() {
        pending = false;
        if (disposed) return;
        if (!http || !settings?.enabled || forcedColors.matches) {
            if (watched) stop();
            return;
        }
        const root = document.documentElement;
        if (!root) {
            watch(waitingForRoot);
            return;
        }
        let site = target();
        if (scanArticle) {
            scanArticle = false;
            const nextArticle = site ? null : readingArticle();
            if (article !== nextArticle) {
                article?.removeAttribute(readingMarker);
                clearCode();
                article = nextArticle;
            }
            if (article) {
                preserveCode(article);
                if (!article.hasAttribute(readingMarker)) article.setAttribute(readingMarker, '');
            }
            measureCode = false;
        }
        const knownSite = !!site;
        if (article) site = 'article';
        // Keep native page colors when its system mode conflicts with our palette:
        // dark artwork/text on a forced light canvas (or vice versa) is illegible.
        if (site && site !== 'article' && darkAppearance.matches !== (settings.scheme === 'dark')) {
            site = 'controls';
        }
        // Unknown applications receive only selection/focus, not a forced scheme.
        if (!site) site = 'controls';
        if (root.getAttribute(marker) !== site) root.setAttribute(marker, site);
        if (!style) {
            style = document.createElement('style');
            style.id = styleId;
        }
        // No DOM text serialization on refresh. A removed/replaced text node
        // or a characterData mutation invalidates the DOM copy, not the cache.
        if (composedCSS === null || !styleText?.length || style.firstChild !== styleText ||
                style.lastChild !== styleText) {
            composedCSS ??= settings.variables + '\n' + baseCSS + '\n' + codeCSS;
            style.textContent = composedCSS;
            styleText = style.firstChild;
        }
        if (!style.isConnected) {
            document.getElementById(styleId)?.remove();
            (document.head || root).appendChild(style);
        }
        watch(knownSite ? style.parentNode : document);
    }

    function schedule() {
        if (pending || disposed) return;
        pending = true;
        queueMicrotask(refresh);
    }

    function scheduleScan() {
        scanArticle = true;
        schedule();
    }

    function containsRelevant(nodes) {
        for (const node of nodes) {
            if (node.nodeType === Node.ELEMENT_NODE && node !== style &&
                    (node.matches(relevantSelector) || node.querySelector(relevantSelector))) return true;
        }
        return false;
    }

    function mutations(records) {
        if (watched === waitingForRoot) {
            if (document.documentElement) scheduleScan();
            return;
        }
        if (!style.isConnected || (watched !== document && style.parentNode !== watched) ||
                style.firstChild !== styleText || style.lastChild !== styleText) schedule();
        for (const record of records) {
            if (record.type === 'characterData' && record.target === styleText) {
                styleText = null;
                schedule();
            }
            if (watched !== document || scanArticle) continue;
            const element = record.target.nodeType === Node.ELEMENT_NODE ?
                record.target : record.target.parentElement;
            if (element === style) continue;
            if (record.type === 'attributes' || element?.closest(candidateSelector) ||
                    containsRelevant(record.addedNodes) || containsRelevant(record.removedNodes)) scheduleScan();
        }
    }

    function watch(scope) {
        if (scope === watched) return;
        observer?.disconnect();
        watched = scope;
        if (!scope) return;
        observer ??= new MutationObserver(mutations);
        if (scope === waitingForRoot) {
            // DocumentCreation can precede <html>; don't wait for blocking scripts.
            observer.observe(document, {childList: true});
        } else if (scope === document) {
            // Generic pages can become articles/editors without navigation.
            observer.observe(document, {
                childList: true, subtree: true, attributes: true, characterData: true,
                attributeFilter: ['role', 'contenteditable', 'itemtype', 'itemprop', 'property', 'content']
            });
        } else {
            // Known sites need only detect a lost style, head or document root;
            // don't subscribe to mutations in the site's application subtree.
            observer.observe(style, {childList: true, subtree: true, characterData: true});
            for (let parent = scope; parent; parent = parent.parentNode) {
                observer.observe(parent, {childList: true});
            }
        }
    }

    function configure(next) {
        if (disposed) return;
        globalThis.__zenWebSettings = next;
        if (settings?.enabled === next.enabled && settings.scheme === next.scheme &&
                settings.variables === next.variables) return;
        if (settings?.variables !== next.variables) composedCSS = null;
        if (settings?.enabled !== next.enabled) scanArticle = true;
        settings = next;
        schedule();
    }

    function appearanceChanged() {
        measureCode = true;
        scheduleScan();
    }

    function pageshow(event) {
        if (event.persisted) measureCode = true;
        if (globalThis.__zenWebSettings) configure(globalThis.__zenWebSettings);
        scheduleScan();
    }

    document.addEventListener('DOMContentLoaded', scheduleScan);
    window.addEventListener('pageshow', pageshow);
    window.addEventListener('popstate', scheduleScan);
    window.addEventListener('hashchange', scheduleScan);
    window.navigation?.addEventListener('currententrychange', scheduleScan);
    forcedColors.addEventListener('change', scheduleScan);
    darkAppearance.addEventListener('change', appearanceChanged);

    globalThis.__zenWebsiteTheme = {
        revision,
        configure,
        dispose() {
            if (disposed) return;
            disposed = true;
            document.removeEventListener('DOMContentLoaded', scheduleScan);
            window.removeEventListener('pageshow', pageshow);
            window.removeEventListener('popstate', scheduleScan);
            window.removeEventListener('hashchange', scheduleScan);
            window.navigation?.removeEventListener('currententrychange', scheduleScan);
            forcedColors.removeEventListener('change', scheduleScan);
            darkAppearance.removeEventListener('change', appearanceChanged);
            stop();
            delete globalThis.__zenWebsiteTheme;
        }
    };
    if (globalThis.__zenWebSettings) configure(globalThis.__zenWebSettings);
}
