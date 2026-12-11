() => {
    // Empty/srcdoc editing frames inherit their embedding document's identity.
    // A Sheets/Slides/picker frame has its own URL: never borrow its parent's path.
    let frame = window;
    try {
        while (frame !== frame.parent &&
               (/^about:(?:blank|srcdoc)(?:[?#]|$)/.test(frame.location.href) || frame.location.protocol === 'blob:')) {
            frame = frame.parent;
        }
        const {hostname, pathname, protocol} = frame.location;
        if (!['https:', 'http:'].includes(protocol) || hostname !== 'docs.google.com' ||
            !/^\/(?:a\/[^/]+\/)?document(?:\/|$)/.test(pathname)) return '';
    } catch (error) {
        if (error.name === 'SecurityError') return '';
        throw error;
    }

    // Menus and dialogs are portaled outside #docs-editor. Target the UI
    // widgets themselves, not every descendant (which can include previews,
    // font samples, color swatches, and the user's document).
    const panel = `:is(.goog-menu, .docs-menu, [role="menu"], [role="listbox"],
        dialog, [role="dialog"], [role="alertdialog"], .modal-dialog, .docs-dialog,
        .modal-dialog-title, .modal-dialog-content, .modal-dialog-buttons,
        .docs-dialog-title, .docs-dialog-content, .docs-dialog-buttons,
        .docs-material-dialog-title, .docs-material-dialog-content, .docs-material-dialog-actions)`;
    // Docs reuses menuitem for the editor menubar AND document outlines. A
    // menu role alone must never give a navigation row a floating panel.
    const item = `:is(.goog-menuitem, .goog-submenu, :where(.goog-menu, .docs-menu, [role="menu"])
        :is([role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"]))`;
    const toolbar = ':is(.goog-toolbar, .docs-toolbar, [role="toolbar"])';
    const chromeButton = `:is(#docs-menubar .menu-button, #docs-toolbar-wrapper :is(
        .goog-toolbar-button, .goog-toolbar-menu-button, .goog-toolbar-combo-button))`;
    const label = `:is(.goog-menuitem-content, .goog-menuitem-label, .goog-menuitem-accel,
        .goog-toolbar-button-caption, .goog-toolbar-menu-button-caption, .goog-control-content,
        .modal-dialog-title-text, .docs-material-dialog-title-text)`;
    const disabled = ':is(:disabled, [aria-disabled="true"], .goog-menuitem-disabled, .goog-toolbar-button-disabled, .goog-toolbar-menu-button-disabled)';
    const icon = ':is(.docs-icon, .goog-menuitem-icon, .goog-toolbar-button-icon, .material-icons, .google-symbols)';
    const neutral = (attr) => `:is(${['black', '#000', '#000000', '#202124', '#444746', '#5f6368']
        .map(c => `[${attr}="${c}" i]`).join(',')})`;
    const neutralFill = neutral('fill'), neutralStroke = neutral('stroke');
    return `@media screen {
        /* A dialog role can belong to a transparent, viewport-sized iframe
           host. The shared palette themes the site's painted surfaces; never
           give layout wrappers or their header/footer an opaque backing. */
        ${panel}, ${item}, .goog-menuitem-content,
        :is(dialog, [role="dialog"], [role="alertdialog"]) > :is(header, footer, form) {
            color: #edf1f7 !important;
        }
        ${label}, ${icon}, ${toolbar} [role="button"], ${panel} :is(label, legend, h1, h2, h3), .goog-menuheader {
            color: #edf1f7 !important;
        }
        ${item}:is(:hover, :focus-visible, [aria-selected="true"], .goog-menuitem-highlight),
        ${item}:is(:hover, :focus-visible, [aria-selected="true"], .goog-menuitem-highlight) .goog-menuitem-content {
            background-color: #3b475a !important;
        }
        ${panel} :is(input:not([type]), input:is([type=text], [type=search], [type=number]), textarea, select),
        ${panel} :is(button, [role="button"]), ${toolbar} select, select option, select optgroup {
            color-scheme: dark !important;
            color: #edf1f7 !important;
            background-color: #1c212a !important;
            border-color: #647085 !important;
        }
        :is(.goog-tooltip, .docs-tooltip, .jfk-tooltip, [role="tooltip"]), .docs-tooltip-content, .jfk-tooltip-content {
            color: #f5f7fa !important;
            background-color: #303948 !important;
        }
        ${disabled}, ${disabled} :is(${label}, ${icon}), ${panel} ${disabled}, ${toolbar} ${disabled} {
            color: #a6afbf !important;
        }
        :is(${toolbar}, ${panel}) ${disabled} { opacity: 1 !important; }
        /* Only UI glyphs: preserve explicit accent fills, fill="none", and
           artwork in a menu or dialog. */
        ${icon} svg:not([fill]), ${icon} ${neutralFill}, svg${icon}:not([fill]), svg${icon}${neutralFill} {
            fill: currentColor !important;
        }
        ${icon} ${neutralStroke}, svg${icon}${neutralStroke} {
            stroke: currentColor !important;
        }
        /* Let resting controls share the bar. Paint interaction states on the
           button, not its glyph or label. Keep pop-out menus on their own plane. */
        #docs-menubar { background-color: transparent !important; }
        #docs-toolbar-wrapper, #docs-toolbar {
            background-color: #1b222c !important;
            border-color: transparent !important;
        }
        ${chromeButton} {
            color: #e4ebf3 !important;
            background-color: transparent !important;
            border-color: transparent !important;
        }
        ${chromeButton}:not(${disabled}):is(:hover, .goog-control-hover, .goog-toolbar-button-hover,
            .goog-toolbar-menu-button-hover, .goog-toolbar-combo-button-hover) {
            background-color: #303c4c !important;
        }
        ${chromeButton}:not(${disabled}):is([aria-pressed="true"], [aria-expanded="true"],
            .goog-control-open, .goog-toolbar-button-checked, .goog-toolbar-button-selected,
            .goog-toolbar-menu-button-open, .goog-toolbar-combo-button-open) {
            background-color: #293f58 !important;
            color: #c5e2ff !important;
        }
        ${chromeButton}:focus-visible {
            outline: 2px solid #9bc7ff !important;
            outline-offset: -2px;
        }
        .navigation-widget .navigation-item,
        .navigation-widget .navigation-item-content-container,
        .navigation-widget .navigation-item-content {
            background-color: transparent !important;
        }
        .navigation-widget .navigation-item:is(:hover, :focus-visible, .goog-button-hover) {
            background-color: #232e3b !important;
        }
        .navigation-widget .location-indicator-highlight .navigation-item-content {
            color: #9bc7ff !important;
        }

        /* Both the lock and shared-person badge use the alpha of Google's
           sprite as a mask; its background is glyph ink, not a surface. */
        #docs-titlebar-share-client-button .scb-icon.apps-share-sprite,
        #docs-chrome .docs-icon-masked-image, .navigation-widget .docs-icon-masked-image {
            background-color: currentColor !important;
        }
        /* Older icons are offset bitmaps, not SVGs or masks. Only tone the
           command glyph, never its button, the Docs logo or the account photo. */
        #docs-toolbar-wrapper :is(.docs-icon, .docs-gm-arrow) .docs-icon-img:not(.docs-icon-masked-image),
        #docs-titlebar :is(.docs-icon-star-border-20, .docs-icon-folder-move-20, .docs-icon-cloud-check-20),
        #docs-chrome .docs-titlebar-buttons .docs-icon-img:not(.docs-icon-masked-image),
        .navigation-widget .docs-icon-overflow-three-dots {
            filter: invert(.92) hue-rotate(180deg) !important;
        }
        ${chromeButton}${disabled} { color: #9daab8 !important; }
        ${chromeButton}${disabled} .docs-icon { opacity: .55 !important; }

        /* Filtering the bitmap AND a dark CSS backing makes ink disappear.
           Keep glyph tiles transparent so marks on lower tiles remain visible.
           Only the bottom page rectangle is paper, not the selection SVG. */
        #docs-editor .kix-page-paginated > .kix-canvas-tile-content:first-child > svg > rect:only-child {
            fill: #0d0d0d !important;
        }
        #docs-editor canvas.kix-canvas-tile-content,
        #docs-editor .kix-canvas-tile-content canvas {
            background-color: transparent !important;
            filter: invert(1) hue-rotate(180deg) contrast(.9) !important;
        }
        #docs-editor .kix-cursor-caret { border-color: #edf1f7 !important; }
        #docs-editor .docs-text-ui-cursor-blink { fill: #edf1f7 !important; }
        #docs-editor .kix-selection-overlay { background-color: rgba(83, 151, 246, .55) !important; }
    }`;
}
