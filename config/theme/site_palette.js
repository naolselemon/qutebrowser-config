(extraCSS) => {
    // Read the cascade the browser actually used. This includes imported, opaque
    // cross-origin and adopted sheets without inspecting or fetching any of them.
    const mark = 'data-qute-paint-' + Math.random().toString(36).slice(2);
    const sample = mark + '-sample', bridge = mark + '-source';
    const sheet = new CSSStyleSheet();
    // Expose authored inheritance at the menu boundary, not at the document root.
    // The editor layer uses ID selectors. Its sampling rule must undo those
    // too, without reverting any rule from the site's own layers.
    sheet.replaceSync(`@layer qute-site-source, qute-site-overrides, qute-site-paint;
        @layer qute-site-source { [${bridge}] {} }
        @layer qute-site-overrides { ${extraCSS}
            ${extraCSS ? `:is([${sample}], #qute-a#qute-b#qute-c) {all:revert-layer!important}` : ''}
        }
        @layer qute-site-paint { @media screen {
            /* In a frame, match the embedding element's preferred scheme.
               A scheme mismatch makes Chromium paint a normally clear canvas. */
            :root { color-scheme: ${window === window.top ? 'dark' : 'light dark'} !important; }
            ::selection { background-color: #264f78 !important; color: #f0f6fc !important; }
            ::placeholder { color: #a5afbc !important; }
        } }`);
    const sourceStyle = sheet.cssRules[1].cssRules[0].style;
    const rules = sheet.cssRules[3].cssRules[0];
    const tokens = new Map(), mapped = new Map();
    const staticRuleCount = rules.cssRules.length, sweepStep = 256;
    let nextId = 0, sweepAt = sweepStep, retiredNodes = 0, sweepTask = null;
    const roots = new Map(), dirty = new Set();
    const actionable = 'button,input,select,textarea,summary,a[href],[role="button"],[role="switch"],' +
        '[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="option"],' +
        '[role="checkbox"],[role="radio"],[role="link"],[role="tab"],[role="treeitem"]';
    const rows = 'li,[role="listitem"],[role="row"]';
    const inactive = ':disabled:not(fieldset),[aria-disabled="true"]';
    let frame = 0, converter;
    let interactionOnly = true, hoverGroup, sourceGroup;
    let readMark = mark;
    const inherited = ['color', '-webkit-text-fill-color', 'color-scheme', 'fill', 'stroke'];
    const nativePaint = [];
    const groupWitness = [];
    const hoveredGroups = new Set();
    const earlyToggles = new WeakMap();

    function channels(value) {
        const rgb = /^rgba?\(([\d.]+), ([\d.]+), ([\d.]+)(?:, ([\d.]+))?\)$/.exec(value);
        if (rgb) return [+rgb[1], +rgb[2], +rgb[3], rgb[4] === undefined ? 1 : +rgb[4]];
        // CSS Color 4 may retain its original color space in computed style.
        // Convert *only* a CSS color swatch, never a page image or canvas.
        if (!CSS.supports('color', value)) return null;
        if (!converter) {
            const swatch = document.createElement('canvas');
            swatch.width = swatch.height = 1;
            converter = swatch.getContext('2d', {willReadFrequently: true});
        }
        converter.clearRect(0, 0, 1, 1);
        converter.fillStyle = value;
        converter.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = converter.getImageData(0, 0, 1, 1).data;
        return [r, g, b, a / 255];
    }

    function color(value, role) {
        if (!value || value === 'rgba(0, 0, 0, 0)' || value === 'transparent') return '';
        const key = role + value;
        if (mapped.has(key)) return mapped.get(key);
        const rgba = channels(value);
        if (!rgba || !rgba[3]) return '';
        const [r, g, b, alpha] = rgba;
        const lo = Math.min(r, g, b), hi = Math.max(r, g, b), chroma = hi - lo;
        // Both extremes are primary: light paper/dark ink and dark paper/light
        // ink. Intermediate grays become raised surfaces or secondary ink.
        const mid = 1 - Math.abs((lo + hi) / 255 - 1);
        const tint = Math.min(1, Math.max(0, (chroma - 16) / 64));
        const foreground = role === 'ink' || role === 'muted';
        const rgb = [r, g, b].map((c, i) => {
            const hue = chroma ? (c - lo) / chroma : 0;
            let neutral, accent;
            if (foreground) {
                neutral = [240, 246, 252][i] - [88, 80, 74][i] * mid;
                accent = 156 + 92 * hue;
            } else if (role === 'surface' || role === 'control') {
                // A translucent black hover wash over white becomes a light
                // wash over dark. Opaque controls still use the surface scale.
                const wash = role === 'control' ? 1 - alpha : 0;
                neutral = [13, 17, 23][i] + [42, 44, 48][i] * mid + 180 * wash;
                accent = 22 + 51 * hue + 153 * wash;
            } else {
                neutral = [80, 92, 107][i] + 28 * mid;
                accent = 94 + 80 * hue;
            }
            const channel = neutral + tint * (accent - neutral);
            // Pale disabled text on white is secondary, not primary white ink.
            return Math.round(role === 'muted' ?
                Math.min(channel, [184, 196, 208][i] + 72 * (1 - alpha)) : channel);
        });
        // Preserve the ordering of muted/disabled ink without compositing
        // already-dim ink at the low alphas intended for black on white.
        const opacity = foreground ? alpha * (2 - alpha) : alpha;
        const result = `rgba(${rgb.join(',')},${opacity})`;
        if (mapped.size >= 4096) mapped.clear();
        mapped.set(key, result);
        return result;
    }

    // Intern identical declarations instead of allocating a stylesheet rule per
    // element. One private attribute per painted node; author styles stay intact.
    function token(property, value, pseudo) {
        if (!value) return '';
        const decl = `${property}:${value}!important`, key = pseudo + decl;
        let id = tokens.get(key);
        if (!id) {
            // Never give a retired mark (e.g. on a detached clone) a new meaning.
            id = 'p' + (nextId++).toString(36);
            rules.insertRule(`[${mark}~="${id}"]${pseudo}{${decl}}`, rules.cssRules.length);
            tokens.set(key, id);
        }
        return ' ' + id;
    }

    function sweepRules() {
        sweepTask = null;
        const marks = new Set(), live = new Set();
        for (const root of roots.keys()) {
            if (root.host && (!root.host.isConnected || root.host.ownerDocument !== document)) continue;
            for (const el of root.querySelectorAll(`[${mark}]`)) marks.add(el.getAttribute(mark));
        }
        // Rows often share the entire attribute; split each distinct value once.
        for (const value of marks) for (const id of value.split(/[\t\n\f\r ]+/)) live.add(id);

        // Map insertion order matches the generated suffix of the media rule.
        // Delete from the end to keep CSSOM indices valid without rebuilding live rules.
        const dead = [];
        let index = staticRuleCount;
        for (const [key, id] of tokens) {
            if (!live.has(id)) {
                dead.push(index);
                tokens.delete(key);
            }
            index++;
        }
        for (let i = dead.length - 1; i >= 0; i--) rules.deleteRule(dead[i]);
        retiredNodes = 0;
        sweepAt = tokens.size + Math.max(sweepStep, Math.ceil(tokens.size / 2));
    }

    function scheduleSweep() {
        if (sweepTask !== null) return;
        sweepTask = window.requestIdleCallback ? window.requestIdleCallback(sweepRules, {timeout: 1000}) :
            setTimeout(sweepRules, 0);
    }

    function compact(style) {
        const w = parseFloat(style.width), h = parseFloat(style.height);
        return w > 0 && w <= 48 && h > 0 && h <= 48 &&
            style.width.endsWith('px') && style.height.endsWith('px');
    }

    function paints(el, style, pseudo, control, parentInk, inkRole) {
        const ink = style.color, bg = style.backgroundColor;
        // Equal inherited paints should follow their themed parent too. This
        // lets a site-specific dialog/disabled color flow through label spans.
        let result = token('color', ink === parentInk ? 'inherit' : color(ink, inkRole), pseudo);
        if (style.webkitTextFillColor !== ink) {
            result += token('-webkit-text-fill-color', color(style.webkitTextFillColor, inkRole), pseudo);
        }
        const image = style.backgroundImage;
        const surface = control ? 'control' : 'surface';
        const empty = pseudo ? style.content === '""' : !el.firstChild;
        let fill = '';
        if (bg !== 'rgba(0, 0, 0, 0)') {
            const mask = style.maskImage;
            // A sprite mask cuts a compact, solid fill into a foreground
            // glyph. A fade on a label or panel instead masks its surface.
            const sprite = mask.startsWith('url(') && !mask.includes('gradient(');
            // Matching RGB alone is ambiguous: a blank label or cell can
            // share its text color. Require a compact swatch/shape as well.
            const swatch = bg === ink && mask === 'none' && (style.clipPath !== 'none' ||
                !control && (el.localName === 'i' || style.borderRadius === '50%'));
            const glyph = empty && image === 'none' && (sprite || swatch) && compact(style);
            fill = glyph && bg === ink ? 'currentColor' : color(bg, glyph ? inkRole : surface);
            result += token('background-color', fill, pseudo);
        }
        // Only rewrite solid stops in a pure gradient; leave all media layers intact.
        if (image.includes('gradient(') && !image.includes('url(') && !image.includes('image-set(')) {
            const gradient = image.replace(/rgba?\([^()]*\)/g, c => color(c, 'surface') || c);
            if (gradient !== image) result += token('background-image', gradient, pseudo);
        }
        for (const side of ['top', 'right', 'bottom', 'left']) {
            const prop = 'border-' + side;
            if (style.getPropertyValue(prop + '-style') === 'none') continue;
            const edge = style.getPropertyValue(prop + '-color');
            // A border matching the fill is not a new frame. Rotated strokes
            // and zero-size CSS triangles, on the other hand, are often ink.
            const stroke = edge === ink && empty && (pseudo || !control) &&
                (style.transform !== 'none' || style.width === '0px' || style.height === '0px');
            result += token(prop + '-color', edge === bg ? fill :
                stroke ? 'currentColor' : color(edge, 'line'), pseudo);
        }
        if (style.outlineStyle !== 'none') {
            result += token('outline-color', color(style.outlineColor, 'ink'), pseudo);
        }
        return result;
    }

    function observe(root) {
        if (roots.has(root)) return;
        const observer = new MutationObserver(records => changed(records, root));
        roots.set(root, observer);
        root.adoptedStyleSheets.push(sheet);
        observer.observe(root, {subtree: true, childList: true, attributes: true, characterData: true});
        for (const event of events) root.addEventListener(event, interactive, true);
    }

    function release(root) {
        roots.get(root).disconnect();
        roots.delete(root);
        for (const event of events) root.removeEventListener(event, interactive, true);
        const index = root.adoptedStyleSheets.indexOf(sheet);
        if (index !== -1) root.adoptedStyleSheets.splice(index, 1);
    }

    // Use the same exclusion at queue time and during recursive scans.
    const unpainted = /^(?:head|script|style|link|meta|template|img|picture|video|canvas|object|embed|iframe)$/;

    function clearMarks(tree) {
        const descendants = tree.querySelectorAll(`[${mark}]`);
        const ownMark = tree.nodeType === Node.ELEMENT_NODE && tree.hasAttribute(mark);
        if (ownMark) tree.removeAttribute(mark);
        for (const el of descendants) el.removeAttribute(mark);
        return descendants.length + Number(ownMark);
    }

    function scan(el, writes, parentInk, muted, deep = true) {
        const name = el.localName;
        if (unpainted.test(name)) return;
        const startsMuted = !muted && el.matches(inactive);
        muted ||= startsMuted;
        const inkRole = muted ? 'muted' : 'ink';
        // Preserve illustrations, color pickers and document SVGs. Only small
        // functional icons inside interactive controls need neutral glyph paint.
        if (el.namespaceURI === 'http://www.w3.org/2000/svg') {
            if (name !== 'svg' || !el.closest(actionable) || el.closest('[class*="swatch" i]')) return;
            const size = getComputedStyle(el);
            const w = parseFloat(size.width), h = parseFloat(size.height);
            if (!(w > 0 && w <= 40 && h > 0 && h <= 40)) return;
            for (const glyph of el.querySelectorAll('path,use,line,polyline,polygon,circle,ellipse,rect,text')) {
                // Black and white are data in a mask, not ink.
                if (glyph.closest('defs,mask,clipPath,pattern,marker,symbol')) continue;
                const paint = getComputedStyle(glyph);
                let value = '';
                for (const prop of ['fill', 'stroke']) {
                    const v = paint[prop];
                    if (!/^rgba?\(/.test(v)) continue;
                    const [r, g, b] = channels(v);
                    if (Math.max(r, g, b) - Math.min(r, g, b) <= 24) {
                        value += token(prop, color(v, inkRole), '');
                    }
                }
                value = value.trimStart();
                if (value !== (glyph.getAttribute(readMark) || '')) writes.push([glyph, value]);
            }
            return;
        }
        const style = getComputedStyle(el), ink = style.color;
        if (el.assignedSlot) parentInk = getComputedStyle(el.assignedSlot).color;
        const control = el.matches(actionable) || el.matches(rows);
        let value = paints(el, style, '', control, startsMuted ? null : parentInk, inkRole);
        // A native modal's dimmer is a top-layer pseudo-element, not a DOM
        // node. Recolor only its pigment; keep its alpha, filters and events.
        if (name === 'dialog' && el.matches(':modal')) {
            const backdrop = getComputedStyle(el, '::backdrop');
            value += token('background-color', color(backdrop.backgroundColor, 'surface'), '::backdrop');
        }
        // The control often delegates its glyph to a nested span's pseudo.
        for (const pseudo of ['::before', '::after']) {
            const part = getComputedStyle(el, pseudo);
            if (part.content !== 'none' && part.content !== 'normal') {
                value += paints(el, part, pseudo, control, ink, inkRole);
            }
        }
        value = value.trimStart();
        if (value !== (el.getAttribute(readMark) || '')) writes.push([el, value]);
        if (!deep) return;
        if (el.shadowRoot) {
            observe(el.shadowRoot);
            for (const child of el.shadowRoot.children) scan(child, writes, ink, muted);
        }
        for (let child = el.firstElementChild; child; child = child.nextElementSibling) scan(child, writes, ink, muted);
    }

    // Move only our private token while sampling. Every normal page paint
    // keeps the original single-attribute selectors.
    function expose(el) {
        const value = el.getAttribute(mark);
        el.setAttribute(sample, value || '');
        if (value) el.removeAttribute(mark);
    }

    function cover(el) {
        const value = el.getAttribute(sample);
        if (value) el.setAttribute(mark, value);
        el.removeAttribute(sample);
    }

    // A group may itself change ink or color-scheme through :has(:hover),
    // without a mutation. Compare its live, unmasked values before reusing
    // the authored boundary. Do not inspect (possibly cross-origin) CSSOM.
    function sameBoundary(remember) {
        expose(sourceGroup);
        try {
            const style = getComputedStyle(sourceGroup);
            for (let i = 0; i < inherited.length; i++) {
                const value = style.getPropertyValue(inherited[i]);
                if (remember) groupWitness[i] = value;
                else if (groupWitness[i] !== value) return false;
            }
            return true;
        } finally {
            cover(sourceGroup);
        }
    }

    function primeBoundary() {
        // Restore only color and color-scheme. Copying resolved SVG or text
        // fills would turn inherited currentColor into a fixed RGB for children.
        const group = sourceGroup;
        expose(group);
        group.setAttribute(bridge, '');
        try {
            const style = getComputedStyle(group);
            if (inherited.some((prop, i) => style.getPropertyValue(prop) !== nativePaint[i])) sourceGroup = null;
        } finally {
            group.removeAttribute(bridge);
            cover(group);
        }
        if (sourceGroup) sameBoundary(true);
    }

    function canSampleGroup() {
        if (!interactionOnly || !sourceGroup || hoverGroup !== sourceGroup || roots.size !== 1) return false;
        if (!sourceGroup.isConnected) return false;
        // A nested link and its enclosing list row can both be dirty. Only
        // sample if every affected branch starts at a row we'll expose.
        for (let node of dirty) {
            while (node && node.parentElement !== sourceGroup) node = node.parentElement;
            if (!node || !dirty.has(node)) return false;
        }
        if (sameBoundary(false)) return true;
        dirty.add(sourceGroup);  // Its own authored state changed as well as the row's.
        return false;
    }

    function flush() {
        frame = 0;
        let writes;
        const local = canSampleGroup();
        const marked = local ? [] : null;
        // Read all authored paints together, then write without interleaving
        // style calculations. No timer loop or scroll handler.
        try {
            if (local) {
                sourceGroup.setAttribute(bridge, '');
                expose(sourceGroup);
                readMark = sample;
                // Hide only our rules, not the row. :hover, CSS variables,
                // intrinsic sizes and nested icon selectors remain live.
                for (const row of dirty) {
                    if (row.parentElement !== sourceGroup) continue;
                    expose(row);
                    marked.push(row);
                    for (const child of row.querySelectorAll(extraCSS ? '*' : `[${mark}]`)) {
                        expose(child);
                        marked.push(child);
                    }
                }
            } else {
                // A mixed batch or a first entry can change the group's own
                // :has() paint. Visit the whole group only if that paint changed.
                for (const group of hoveredGroups) {
                    if (!group.parentElement || group.getRootNode() !== document || dirty.has(group)) continue;
                    if (!writes) {
                        writes = [];
                        sheet.disabled = true;
                    }
                    const parent = group.parentElement;
                    scan(group, writes, getComputedStyle(parent).color, !!parent.closest(inactive), false);
                    if (writes.length) {
                        dirty.add(group);
                        writes.pop(); // The recursive scan will emit this write.
                    }
                }
            }
            for (const node of dirty) {
                if (!node.isConnected || node.ownerDocument !== document) continue;
                const source = node.parentElement || node.getRootNode().host;
                let parent = source, muted = false;
                while (parent && !dirty.has(parent)) {
                    muted ||= parent.matches(inactive);
                    parent = parent.parentElement || parent.getRootNode().host;
                }
                if (parent) continue;
                // All queued roots may have disappeared before this frame.
                if (!writes) {
                    writes = [];
                    if (!local) sheet.disabled = true;
                }
                scan(node, writes, source && getComputedStyle(source).color, muted);
            }
            if (!local) {
                sourceGroup = undefined;
                if (writes && hoveredGroups.has(hoverGroup) && hoverGroup.isConnected && roots.size === 1) {
                    // First entry, a new group, focus, and DOM/style changes
                    // all take the full reference path before reusing it.
                    const style = getComputedStyle(hoverGroup);
                    for (let i = 0; i < inherited.length; i++) {
                        const prop = inherited[i], value = style.getPropertyValue(prop);
                        nativePaint[i] = value;
                        if ((prop === 'color' || prop === 'color-scheme') && sourceStyle.getPropertyValue(prop) !== value) {
                            sourceStyle.setProperty(prop, value, 'important');
                        }
                    }
                    sourceGroup = hoverGroup;
                }
            }
        } finally {
            dirty.clear();
            hoveredGroups.clear();
            interactionOnly = true;
            if (local) {
                sourceGroup.removeAttribute(bridge);
                readMark = mark;
                cover(sourceGroup);
                for (const el of marked) cover(el);
            } else if (writes) sheet.disabled = false;
        }
        if (!writes) return;
        for (const [el, value] of writes) {
            if (value) el.setAttribute(mark, value);
            else el.removeAttribute(mark);
        }
        if (!local && sourceGroup) primeBoundary();
        if (tokens.size >= sweepAt) scheduleSweep();
    }

    function queueRoot(el, interaction) {
        const root = el.ownerSVGElement || el;
        if (!unpainted.test(root.localName) && root.isConnected && root.ownerDocument === document) {
            dirty.add(root);
            if (!interaction) interactionOnly = false;
        }
    }

    function enqueue(node, interaction = false) {
        if (!node) return;
        if (node.nodeType === Node.ELEMENT_NODE) queueRoot(node, interaction);
        else for (const child of node.children) queueRoot(child, interaction);
        if (dirty.size && !frame) frame = requestAnimationFrame(flush);
    }

    const events = ['load', 'beforetoggle', 'toggle', 'change', 'focusin', 'focusout', 'pointerover',
        'pointerout', 'pointerdown', 'pointerup', 'pointercancel'];
    function interactive(event) {
        const el = event.target;
        if (!(el instanceof Element)) return;
        // A custom element can attach its open root after insertion. Discover
        // it on interaction without patching attachShadow or polling the DOM.
        if (el.shadowRoot && !roots.has(el.shadowRoot)) enqueue(el);
        if (event.type === 'load') {
            if (el.matches('link[rel~="stylesheet"]')) enqueue(el.getRootNode());
        } else if (event.type === 'beforetoggle') {
            // Enqueue before the browser presents the new state. The actual
            // reads happen in rAF, alongside the click's focus and DOM changes.
            earlyToggles.set(el, event.newState);
            enqueue(el);
        } else if (event.type === 'toggle') {
            const queued = earlyToggles.has(el) && earlyToggles.get(el) === event.newState;
            earlyToggles.delete(el);
            if (!queued) enqueue(el);  // <details> and engines without beforetoggle.
        } else if (event.type === 'change') enqueue(el);
        else {
            // A row may use :hover/:focus-within while its nested link uses
            // :hover/:focus. Refresh each whose state could have changed.
            // Press and focus may reuse the same verified row boundary. Any
            // accompanying mutation still promotes the entire batch to a full read.
            const row = el.closest(rows), control = el.closest(actionable);
            const parent = (row || control)?.parentElement;
            const group = parent instanceof HTMLElement && parent !== document.body &&
                parent !== document.documentElement && parent.getRootNode() === document ? parent : null;
            if (event.type === 'pointerover') {
                hoverGroup = group;
            } else if (event.type === 'pointerout' &&
                       (!(event.relatedTarget instanceof Node) || !hoverGroup?.contains(event.relatedTarget))) {
                hoverGroup = null;
            }
            for (const target of [row, control]) {
                if (target && !(event.relatedTarget instanceof Node && target.contains(event.relatedTarget))) {
                    enqueue(target, true);
                    if (group) hoveredGroups.add(group);
                }
            }
        }
    }

    function changed(records, root) {
        let detached = false;
        for (const change of records) {
            const el = change.target;
            if (change.type === 'attributes') {
                if (change.attributeName !== mark && change.attributeName !== sample && change.attributeName !== bridge) {
                    enqueue(el.matches('style,link[rel~="stylesheet"]') ? root : el);
                }
            } else if (change.type === 'characterData') {
                if (el.parentElement?.localName === 'style') enqueue(root);
            } else {
                if (el.localName === 'style') enqueue(root);
                // The first child added or the last one removed can turn
                // a paint-only glyph into a labeled surface, or vice versa.
                if (el.nodeType === Node.ELEMENT_NODE && !change.previousSibling && !change.nextSibling) enqueue(el);
                for (const child of change.addedNodes) {
                    if (child.nodeType === Node.ELEMENT_NODE) enqueue(child.localName === 'style' ? root : child);
                }
                for (const child of change.removedNodes) {
                    if (child.nodeType !== Node.ELEMENT_NODE) continue;
                    if (child.matches('style,link[rel~="stylesheet"]')) enqueue(root);
                    if (!child.isConnected || child.ownerDocument !== document) {
                        retiredNodes += clearMarks(child);
                        detached = true;
                    }
                }
            }
        }
        if (detached && hoverGroup && !hoverGroup.isConnected) hoverGroup = sourceGroup = null;
        if (detached) for (const scope of roots.keys()) {
            if (scope.host && (!scope.host.isConnected || scope.host.ownerDocument !== document)) {
                retiredNodes += clearMarks(scope);
                release(scope);
            }
        }
        // A large panel can disappear without introducing another color.
        if (detached && tokens.size >= sweepStep && retiredNodes >= Math.max(sweepStep, tokens.size / 2)) {
            scheduleSweep();
        }
    }

    function forgetGroup() {
        sourceGroup = undefined;
    }
    window.addEventListener('resize', forgetGroup);
    observe(document);
    dirty.add(document.documentElement);
    interactionOnly = false;
    flush();
    return {disable() {
        if (sweepTask !== null) {
            if (window.requestIdleCallback) window.cancelIdleCallback(sweepTask);
            else clearTimeout(sweepTask);
        }
        window.removeEventListener('resize', forgetGroup);
        for (const [root, observer] of roots) {
            // A site can detach a marked subtree just before the toggle, then
            // keep it in JS and reinsert it after the observer has gone away.
            for (const change of observer.takeRecords()) for (const node of change.removedNodes) {
                if (node.nodeType === Node.ELEMENT_NODE && (!node.isConnected || node.ownerDocument !== document)) {
                    clearMarks(node);
                }
            }
            release(root);
            clearMarks(root);
        }
        cancelAnimationFrame(frame);
        dirty.clear();
    }};
}
