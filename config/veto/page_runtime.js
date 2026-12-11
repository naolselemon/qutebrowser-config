// Runs at DocumentCreation in Veto's private Qt script world, including subframes.
// topSite, byHost and runScriptlets are supplied by pages.py; none is a page global.
if (document.contentType !== 'text/html' || self.origin === 'null' ||
    (location.protocol !== 'http:' && location.protocol !== 'https:')) return;
const ancestors = location.ancestorOrigins;
const topOrigin = self === top ? location.origin : ancestors[ancestors.length - 1];
if (!/^https?:\/\//.test(topOrigin) || (topSite !== null && topOrigin !== new URL(topSite).origin) ||
    globalThis.__vetoPageApplied) return;
if (pausedHosts.length) {
    const topHost = new URL(topOrigin).hostname.replace(/^\[|\]$|\.$/g, '');
    if (pausedHosts.includes(topHost)) return;
}
globalThis.__vetoPageApplied = true;

const selectors = new Set(), calls = new Map(), exceptCSS = new Set(), exceptJS = new Set();
const name = location.hostname.toLowerCase().replace(/\.$/, '');
// Chromium also accepts non-DNS hosts (e.g. underscores). Apply only generic
// rules there, just as the compiler's on-demand explanation does.
const host = name.length <= 253 && name.split('.').every(label =>
    /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)) ? name : '';
function visit(key) {
    if (!Object.hasOwn(byHost, key)) return;
    for (const [excluded, excepted, action] of byHost[key]) {
        if (excluded.some(h => host === h || host.endsWith('.' + h))) continue;
        if (typeof action === 'string') {
            (excepted ? exceptCSS : selectors).add(action);
        } else {
            const id = JSON.stringify(action);
            if (excepted) exceptJS.add(id); else calls.set(id, action);
        }
    }
}
visit('');
for (let part = host; part;) {
    visit(part);
    const dot = part.indexOf('.');
    if (dot < 0) break;
    part = part.slice(dot + 1);
}
for (const selector of exceptCSS) selectors.delete(selector);
if (selectors.size) {
    // A single stylesheet also covers elements inserted after the initial layout.
    const sheet = new CSSStyleSheet();
    sheet.replaceSync([...selectors].join(',\n') + '{display:none!important}');
    document.adoptedStyleSheets.push(sheet);
}
for (const id of exceptJS) calls.delete(id);
if (calls.size) runScriptlets(calls.values());
