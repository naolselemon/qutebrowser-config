"""Composition root. Source files explicitly: no directory scan or lazy imports on input/paint."""

# Keep order explicit: chrome depends on the viewport; Glance needs its panel
# and page before the command; split panes and sound share Space membership.
for feature in (
    # Native window lifecycle and shared desktop preferences.
    'core/lifecycle.py', 'theme/omarchy_theme.py', 'core/ui_motion.py',
    # Select stock or a validated Veto snapshot before the first window loads a URL.
    'veto/browser.py',
    # Browser surfaces and document presentation.
    'sidebar/rail_viewport.py', 'sidebar/space_icons.py', 'sidebar/space_cards.py',
    'sidebar/rail_sections.py', 'sidebar/rail_transitions.py', 'sidebar/ui_chrome.py',
    'sidebar/hover_sidebar.py', 'ui/ui_status.py',
    'ui/reload_ring.py', 'theme/web_theme.py',
    # Navigation and workspace controllers.
    'workspace/pinned_tabs.py', 'research/research_trails.py', 'research/glance_panel.py',
    'research/glance_page.py', 'research/link_glance.py', 'workspace/tab_spaces.py',
    'workspace/split_tabs.py', 'workspace/folder_audio.py',
    # Command and feedback surfaces; batch filing uses Spaces and toasts.
    'ui/ui_toasts.py', 'workspace/batch_filing.py',
    'ui/aurora_catalog.py', 'ui/aurora_suggestions.py', 'ui/aurora_view.py', 'ui/aurora.py',
    'ui/aurora_commands.py', 'ui/aurora_save.py', 'ui/ui_downloads.py',
):
    config.source(feature)
