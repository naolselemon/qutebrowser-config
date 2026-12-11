(extraCSS) => {
    // Read the cascade the browser actually used, including imported, opaque
    // cross-origin and adopted sheets. Never fetch a site's stylesheets.
    const mark = 'data-qute-paint-' + Math.random().toString(36).slice(2);
    const sample = mark + '-sample', branch = mark + '-branch', bridge = mark + '-source';
    const sheet = new CSSStyleSheet();
    // Expose authored inheritance at the menu boundary, not at the document root.
    // The editor layer uses ID selectors. Its sampling rule must undo those
    // too, without reverting any rule from the site's own layers.
    sheet.replaceSync(`@layer qute-site-source, qute-site-overrides, qute-site-paint;
        @layer qute-site-source {
            [${bridge}] {}
            :where([${branch}]) {}
        }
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
    const [sourceStyle, rowFloor] = Array.from(sheet.cssRules[1].cssRules, rule => rule.style);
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
    let interactionOnly = true, focusBatch = false, activeGroup, sourceGroup;
    let sampling = false;
    const inherited = ['color', '-webkit-text-fill-color', 'color-scheme', 'fill', 'stroke'];
    const nativePaint = [];
    const groupWitness = [];
    const nativeVars = new Map();
    let knownVars, needsBridge;
    const touchedGroups = new Set();
    const groupProbe = [];
    const hidden = new Map();
    let focusPaint;
    const earlyToggles = new WeakMap();
    const activeIds = new WeakMap();
    const opaqueSheets = new WeakSet();
    let activeChange;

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
        if (el.hasAttribute('aria-activedescendant')) activeIds.set(el, el.getAttribute('aria-activedescendant'));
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
                if (value !== previousPaint(glyph)) writes.push([glyph, value]);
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
        if (value !== previousPaint(el)) writes.push([el, value]);
        if (!deep) return;
        if (el.shadowRoot) {
            observe(el.shadowRoot);
            // attachShadow() need not emit a DOM mutation. If a row gained a
            // root since priming, flush will retry before publishing its paints.
            if (sampling) return;
            for (const child of el.shadowRoot.children) scan(child, writes, ink, muted);
        }
        for (let child = el.firstElementChild; child; child = child.nextElementSibling) scan(child, writes, ink, muted);
    }

    function previousPaint(el) {
        return (sampling ? hidden.get(el) : el.getAttribute(mark)) || '';
    }

    function expose(el) {
        const value = el.getAttribute(mark);
        hidden.set(el, value);
        if (value) el.removeAttribute(mark);
        if (extraCSS) el.setAttribute(sample, '');
    }

    function cover(el, value = hidden.get(el)) {
        if (value) el.setAttribute(mark, value);
        if (extraCSS) el.removeAttribute(sample);
        hidden.delete(el);
    }

    // A group may itself change ink or color-scheme through :has(:hover),
    // without a mutation. Compare its live, unmasked values before reusing
    // the authored boundary. Do not inspect (possibly cross-origin) CSSOM.
    function sameBoundary(remember, focus) {
        expose(sourceGroup);
        let keepExposed = false;
        try {
            const style = getComputedStyle(sourceGroup);
            for (let i = 0; i < inherited.length; i++) {
                const value = style.getPropertyValue(inherited[i]);
                if (remember) groupWitness[i] = value;
                else if (groupWitness[i] !== value) return false;
            }
            // A menu can change its own surface or pseudo-icon via :has(:focus),
            // even when every inherited color stays the same. Probe only the
            // group, not its rows. Pointer-only frames keep their cheaper check.
            if (focus) {
                scan(sourceGroup, groupProbe, null, false, false);
                const paint = groupProbe.pop()?.[1] || '';
                if (remember) focusPaint = paint;
                else if (paint !== focusPaint) return false;
            }
            keepExposed = !remember;  // A successful local read closes the same boundary in flush().
            return true;
        } finally {
            if (!keepExposed) cover(sourceGroup);
        }
    }

    function primeBoundary(focus) {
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
        focusPaint = undefined;
        if (sourceGroup) {
            sameBoundary(true, focus);
            needsBridge = groupWitness[0] !== nativePaint[0] || groupWitness[2] !== nativePaint[2];
        }
    }

    function touchesShadow(group) {
        // Only on the full read. A sibling widget cannot supply this group's
        // inherited paint; a host inside it or an ancestor with slots can.
        if (roots.size > 1) for (const root of roots.keys()) {
            if (root.host && (group.contains(root.host) || root.host.contains(group))) return true;
        }
        return false;
    }

    function canSampleGroup(entireMenu) {
        if (!interactionOnly || !sourceGroup || activeGroup !== sourceGroup) return false;
        if (!sourceGroup.isConnected) return false;
        // A newly attached ancestor can project this menu through a slot
        // without moving any of its light DOM. Discover it on this interaction.
        for (let el = sourceGroup; el; el = el.parentElement) {
            if (el.shadowRoot) {
                if (!roots.has(el.shadowRoot)) dirty.add(el);
                return false;
            }
        }
        // A nested link and its enclosing list row can both be dirty. Only
        // sample if every affected branch starts at a row we'll expose.
        for (let node of dirty) {
            if (entireMenu && sourceGroup.contains(node)) continue;
            while (node && node.parentElement !== sourceGroup) node = node.parentElement;
            if (!node || !dirty.has(node)) return false;
        }
        if (sameBoundary(false, focusBatch)) return true;
        dirty.add(sourceGroup);  // Its own authored state changed as well as the row's.
        return false;
    }

    // Registered custom properties can resolve colors at the parent rather
    // than at the option. Only move inheritance down when those inputs agree.
    // CSSOM lists custom properties after the built-in longhands.
    function variableInputs(style, save) {
        let count = 0;
        for (let i = style.length - 1; i >= 0; i--) {
            const name = style.item(i);
            if (!name.startsWith('--')) break;
            if (++count > 32) return false;
            const value = style.getPropertyValue(name);
            if (save) nativeVars.set(name, value);
            else if (nativeVars.get(name) !== value) return false;
        }
        return save || nativeVars.size === count;
    }

    // A row-local inheritance floor avoids two restyles of the entire menu.
    // Use it only where ordinary author rules outrank the floor and the row
    // doesn't explicitly depend on its parent's ink/scheme. Inspect readable
    // rules for this shortcut only; opaque/complex CSS still uses live samples.
    function rowCascade(group, move) {
        if (extraCSS || !knownVars) return false;
        // Reject opaque/large sheets by length before touching computed style.
        // Read small sheets live: CSSOM edits need not produce DOM mutations.
        let remaining = Math.min(64, 16 + group.childElementCount);
        const lists = [];
        let topCount = 0;
        for (const sheets of [document.styleSheets, document.adoptedStyleSheets]) {
            if (sheets.length > remaining + 1) return false;
            for (const css of sheets) {
                if (css === sheet || css.disabled) continue;
                if (opaqueSheets.has(css) || css.href && new URL(css.href).origin !== location.origin) return false;
                try {
                    const list = css.cssRules;
                    if ((topCount += list.length) > remaining) return false;
                    lists.push(list);
                } catch (error) {
                    if (error.name !== 'SecurityError') throw error;
                    opaqueSheets.add(css);
                    return false;
                }
            }
        }
        if (!variableInputs(getComputedStyle(group), false)) return false;
        const targets = [];
        for (const el of dirty) if (el.parentElement === group) targets.push(el);
        if (!targets.length || targets.some(el => !/^(div|li|span)$/.test(el.localName))) return false;
        function contextual(style) {
            return style.all || style.animationName || style.transitionProperty ||
                style.webkitTextFillColor || style.fill || style.stroke;
        }
        for (let el = group; el; el = el.parentElement) {
            if (contextual(el.style) || el.getAnimations().length) return false;
        }
        if (move && /attr\(|\\/i.test(group.style.cssText)) return false;
        function safe(style, matches) {
            if (contextual(style)) return false;
            if (!style.color && !style.colorScheme) return true;
            // A literal color is independent of inherited color. System colors,
            // explicit inherit, relative colors and variables aren't necessarily.
            return ((!style.color || /^(?:rgba?\([\d., %]+\)|#[\da-f]+)$/i.test(style.color)) &&
                !style.colorScheme) || !matches();
        }
        if (targets.some(el => el.getAnimations().length || !safe(el.style, () => true))) return false;
        const groupHas = group.id && `#${CSS.escape(group.id)}:has(`;
        function visit(rules) {
            if (rules.length > remaining) return false;
            remaining -= rules.length;
            for (const rule of rules) {
                if (rule instanceof CSSMediaRule || rule instanceof CSSSupportsRule) {
                    if (!visit(rule.cssRules)) return false;
                } else if (rule instanceof CSSStyleRule && !rule.cssRules.length) {
                    const selector = rule.selectorText;
                    if (move) {
                        if (/[+~]|:nth-|\\/.test(selector)) return false;
                        if (selector.includes(':has(') && selector.split(',').some(part => {
                            part = part.trim();
                            return part.includes(':has(') && !(groupHas && part.startsWith(groupHas) &&
                                /^[^()]*\)(?:::(?:before|after))?$/.test(part.slice(groupHas.length)));
                        })) return false;
                        // An ID-specific selector can paint *other* rows too.
                        // Only skip it when neither the old nor new ID matches.
                        const rest = selector.replace(/\[aria-activedescendant=(?:"([\w-]+)"|([\w-]+))\]/gi,
                            (match, quoted, bare) => (quoted || bare) === move.from || (quoted || bare) === move.to ? match : '');
                        if (/aria-activedescendant/i.test(rest) || /attr\(|\\/i.test(rule.style.cssText)) return false;
                    }
                    if (!safe(rule.style, () => targets.some(el => el.matches(selector)))) return false;
                } else if (!(rule instanceof CSSFontFaceRule)) return false;
            }
            return true;
        }
        return lists.every(visit);
    }

    function flush() {
        frame = 0;
        const focus = focusBatch;
        const move = activeChange;
        activeChange = null;
        const plain = focus && activeGroup && sourceGroup === activeGroup && interactionOnly &&
            (!move || move.owner === activeGroup) && rowCascade(activeGroup, move);
        const entireMenu = move && !plain && move.owner === activeGroup && !extraCSS;
        if (move && !plain) dirty.add(move.owner);
        let writes;
        const local = canSampleGroup(entireMenu);
        const initialRoots = roots.size;
        // Read all authored paints together, then write without interleaving
        // style calculations. No timer loop or scroll handler.
        try {
            sampling = local;
            if (local) {
                if (!plain && needsBridge) sourceGroup.setAttribute(bridge, '');
                // Opaque sheets and owner-dependent selectors can affect every
                // option. Scan that menu, not the surrounding page. Omit the
                // group itself: its source paint was just checked.
                for (const row of dirty) {
                    if (entireMenu ? row !== sourceGroup : row.parentElement !== sourceGroup) continue;
                    if (plain) row.setAttribute(branch, '');
                    if (!entireMenu) expose(row);
                    for (const child of row.querySelectorAll(extraCSS ? '*' : `[${mark}]`)) {
                        expose(child);
                    }
                }
            } else {
                // A mixed batch or a first entry can change the group's own
                // :has() paint. Visit the whole group only if that paint changed.
                for (const group of touchedGroups) {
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
                if (local && entireMenu && node === sourceGroup) {
                    // The unchanged menu's own paint was just checked. Only
                    // descendants need re-reading under its native inheritance.
                    muted ||= node.matches(inactive);
                    for (const child of node.children) scan(child, writes, nativePaint[0], muted);
                } else scan(node, writes, local ? nativePaint[0] : source && getComputedStyle(source).color, muted);
            }
            if (!local) {
                sourceGroup = undefined;
                if (writes && touchedGroups.has(activeGroup) && activeGroup.isConnected && !touchesShadow(activeGroup)) {
                    // Prime from the destination of either input method, after
                    // the full read for first entry or a changed boundary.
                    const style = getComputedStyle(activeGroup);
                    nativeVars.clear();
                    knownVars = focus && variableInputs(style, true);
                    for (let i = 0; i < inherited.length; i++) {
                        const prop = inherited[i], value = style.getPropertyValue(prop);
                        nativePaint[i] = value;
                        if ((prop === 'color' || prop === 'color-scheme') && sourceStyle.getPropertyValue(prop) !== value) {
                            sourceStyle.setProperty(prop, value, 'important');
                            rowFloor.setProperty(prop, value);
                        }
                    }
                    sourceGroup = activeGroup;
                }
            } else if (writes && roots.size === initialRoots) {
                // Restore the new token directly; don't publish partial samples
                // or briefly restore an obsolete paint on the moving row.
                for (const [el, value] of writes) hidden.set(el, value);
            }
        } finally {
            sampling = false;
            if (local && plain) for (const el of dirty) {
                if (el.parentElement === sourceGroup) el.removeAttribute(branch);
            }
            dirty.clear();
            touchedGroups.clear();
            focusBatch = false;
            interactionOnly = true;
            if (local) {
                sourceGroup.removeAttribute(bridge);
                for (const [el, value] of hidden) cover(el, value);
            } else if (writes) sheet.disabled = false;
        }
        if (local && roots.size !== initialRoots) {
            // Sampling light DOM cannot unmask a newly discovered shadow tree.
            // Discard these reads and repaint this group with the sheet off.
            dirty.add(sourceGroup);
            interactionOnly = false;
            flush();
            return;
        }
        if (!writes) return;
        if (!local) for (const [el, value] of writes) {
            if (value) el.setAttribute(mark, value);
            else el.removeAttribute(mark);
        }
        if (!local && sourceGroup) primeBoundary(focus);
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
            // Press and focus can reuse a verified row boundary. Unrelated
            // mutations still promote the batch to a full read.
            const row = el.closest(rows), control = el.closest(actionable);
            const parent = (row || control)?.parentElement;
            const group = parent instanceof HTMLElement && parent !== document.body &&
                parent !== document.documentElement && parent.getRootNode() === document ? parent : null;
            const focus = event.type === 'focusin' || event.type === 'focusout';
            if (event.type === 'pointerover' || event.type === 'focusin') {
                activeGroup = group;
            } else if ((event.type === 'pointerout' || event.type === 'focusout') && activeGroup === group &&
                       !(event.relatedTarget instanceof Node && group?.contains(event.relatedTarget))) {
                activeGroup = null;
            }
            for (const target of [row, control]) {
                if (target && !(event.relatedTarget instanceof Node && target.contains(event.relatedTarget))) {
                    enqueue(target, true);
                    focusBatch ||= focus;
                    if (group) touchedGroups.add(group);
                }
            }
        }
    }

    function changed(records, root) {
        let detached = false;
        // Focus can remain on a listbox for the entire navigation. Resolve
        // both IDs before processing its accompanying selected/class changes,
        // regardless of the order in which the application wrote them.
        for (const record of records) if (record.attributeName === 'aria-activedescendant') {
            const owner = record.target, from = activeIds.get(owner), to = owner.getAttribute(record.attributeName);
            activeIds.set(owner, to);
            const old = from && root.getElementById(from), next = to && root.getElementById(to);
            if (old) enqueue(old, true);
            if (next) enqueue(next, true);
            if (root !== document || owner !== document.activeElement || !old || !next ||
                old.parentElement !== owner || next.parentElement !== owner || (activeChange && activeChange.owner !== owner)) {
                enqueue(owner);
                // A focused combobox can own a popup elsewhere in the DOM.
                // An owner-ID selector may change siblings of either option.
                for (const item of [old, next]) if (item && !owner.contains(item)) {
                    enqueue(item.closest('[role="listbox"],[role="menu"],[role="tree"],[role="grid"]') ||
                        item.parentElement);
                }
            } else {
                activeGroup = owner;
                activeChange = {owner, from: activeChange?.from || from, to};
                touchedGroups.add(owner);
                focusBatch = true;
            }
        }
        for (const change of records) {
            const el = change.target;
            if (change.type === 'attributes') {
                if (change.attributeName === 'aria-activedescendant') continue;
                if (focusBatch && dirty.has(el) &&
                    /^(?:tabindex|class|aria-selected|aria-checked)$/.test(change.attributeName)) continue;
                if (change.attributeName !== mark && change.attributeName !== sample &&
                    change.attributeName !== bridge && change.attributeName !== branch) {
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
        if (detached && activeGroup && !activeGroup.isConnected) activeGroup = sourceGroup = null;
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
