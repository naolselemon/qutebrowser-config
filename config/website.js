/* One isolated-world owner per document, replaced cleanly on config-source. */
(() => {
    'use strict';
    const previous = globalThis.__zenWebsiteTheme;
    if (previous) previous.dispose();

    const marker = 'data-zen-web';
    const readingMarker = 'data-zen-reading';
    const styleId = 'zen-website-style';
    let style = null;
    let article = null;
    let settings = {enabled: false, css: ''};
    let codeIslands = [];
    let codeCSS = '';
    let pending = false;
    let disposed = false;
    const forcedColors = matchMedia('(forced-colors: active)');
    const darkAppearance = matchMedia('(prefers-color-scheme: dark)');
    const candidateSelector = 'article, [itemprop="articleBody"]';

    function target() {
        if (!/^https?:$/.test(location.protocol)) return '';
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
        if (document.querySelector('[role="application"], [contenteditable]:not([contenteditable="false"]), [role="textbox"]')) {
            return null;
        }
        const candidates = [...document.querySelectorAll(candidateSelector)]
            .filter(node => !node.parentElement?.closest(candidateSelector));
        if (candidates.length !== 1) return null;
        const node = candidates[0];
        if (node.closest('nav, aside, [role="feed"], [role="list"], [role="dialog"]')) return null;
        const metadata = document.querySelector('meta[property="og:type"][content="article"], [itemtype$="/Article"], [itemtype$="/NewsArticle"], [itemtype$="/BlogPosting"]');
        if (!metadata && (!node.closest('main, [role="main"]') || !node.querySelector('h1'))) return null;
        const paragraphs = [...node.querySelectorAll('p')]
            .filter(p => !p.closest('nav, aside, footer, form, pre, blockquote'));
        if (paragraphs.length < 4) return null;
        if (paragraphs.reduce((size, p) => size + p.textContent.trim().length, 0) < 1200) return null;
        return node;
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
        if (islands.length === codeIslands.length &&
                islands.every((element, index) => element === codeIslands[index])) return;
        // Measure newly rendered SPA content with our article styles inactive.
        node.removeAttribute(readingMarker);
        clearCode();
        codeIslands = islands;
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
        for (const code of codeIslands) code.removeAttribute('data-zen-code');
        codeIslands = [];
        codeCSS = '';
    }


    function refresh() {
        pending = false;
        if (disposed || !document.documentElement) return;
        if (!settings.enabled || forcedColors.matches) {
            clearMarkers();
            style?.remove();
            style = null;
            return;
        }
        let site = target();
        const nextArticle = !site && /^https?:$/.test(location.protocol) ? readingArticle() : null;
        if (article !== nextArticle) {
            article?.removeAttribute(readingMarker);
            clearCode();
            article = nextArticle;
        }
        if (article) {
            preserveCode(article);
            site = 'article';
            if (!article.hasAttribute(readingMarker)) article.setAttribute(readingMarker, '');
        }
        // Keep native page colors when its system mode conflicts with our palette:
        // dark artwork/text on a forced light canvas (or vice versa) is illegible.
        if (site && site !== 'article' && darkAppearance.matches !== (settings.scheme === 'dark')) {
            site = 'controls';
        }
        // Unknown applications receive only selection/focus, not a forced scheme.
        if (!site && /^https?:$/.test(location.protocol)) site = 'controls';
        if (!site) {
            clearMarkers();
            style?.remove();
            style = null;
            return;
        }
        if (document.documentElement.getAttribute(marker) !== site) {
            document.documentElement.setAttribute(marker, site);
        }
        if (!style || !style.isConnected) {
            document.getElementById(styleId)?.remove();
            style = document.createElement('style');
            style.id = styleId;
            style.textContent = settings.css + codeCSS;
            (document.head || document.documentElement).appendChild(style);
        } else if (style.textContent !== settings.css + codeCSS) {
            style.textContent = settings.css + codeCSS;
        }
    }

    function schedule() {
        if (pending || disposed) return;
        pending = true;
        queueMicrotask(refresh);
    }

    const observer = new MutationObserver(records => {
        if (!settings.enabled || forcedColors.matches) return;
        // Known SPA surfaces are styled by selectors, not rescanned on each
        // thumbnail/chat update. Native url_changed handles pushState routes.
        if (!style?.isConnected || (article && !article.isConnected)) {
            schedule();
            return;
        }
        if (target()) return;
        const relevant = `${candidateSelector}, [role="application"], [contenteditable], [role="textbox"], meta[property="og:type"]`;
        for (const record of records) {
            if (record.type === 'attributes' ||
                (record.target.nodeType === Node.ELEMENT_NODE &&
                 record.target.closest(candidateSelector)) ||
                [...record.addedNodes, ...record.removedNodes].some(node =>
                    node.nodeType === Node.ELEMENT_NODE &&
                    (node.matches(relevant) || node.querySelector(relevant)))) {
                schedule();
                return;
            }
        }
    });
    observer.observe(document, {
        childList: true, subtree: true, attributes: true,
        attributeFilter: ['role', 'contenteditable', 'itemtype', 'content']
    });
    document.addEventListener('DOMContentLoaded', schedule);
    window.addEventListener('pageshow', schedule);
    window.addEventListener('popstate', schedule);
    forcedColors.addEventListener('change', schedule);
    darkAppearance.addEventListener('change', schedule);

    globalThis.__zenWebsiteTheme = {
        configure(next) {
            settings = next;
            refresh();
        },
        dispose() {
            disposed = true;
            observer.disconnect();
            document.removeEventListener('DOMContentLoaded', schedule);
            window.removeEventListener('pageshow', schedule);
            window.removeEventListener('popstate', schedule);
            forcedColors.removeEventListener('change', schedule);
            darkAppearance.removeEventListener('change', schedule);
            clearMarkers();
            style?.remove();
        }
    };
})();
