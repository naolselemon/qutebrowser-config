# qutebrowser settings: qute://help/configuring.html
config.load_autoconfig(False)

c.auto_save.interval = 15000
c.auto_save.session = True
c.colors.webpage.preferred_color_scheme = 'auto'

# Google works in :@google words and :open @google words.
# DuckDuckGo stays the default; normal-mode @ still replays macros.
c.url.searchengines['@google'] = 'https://www.google.com/search?q={}'
c.url.searchengines.pop('@go', None)
c.aliases['@google'] = 'open @google'
c.aliases.pop('@go', None)
# The exact @google token becomes a spaced Google pill without a close button.
# Backspace removes an empty pill. Long input retains native editing/scrolling.

# Zen-inspired layout: 186px sidebar, compact mode by default.
# Only browser chrome is translucent; pages and the centered command stay opaque.
# Press comma, then z for 180ms fades; :config-source reloads these settings.
# Website overlays are scoped; sessions and permissions remain unchanged.
# Native UI font; website reading typography is scoped separately in website.css.
c.fonts.default_family = ['Adwaita Sans', 'sans-serif']
c.fonts.default_size = '11pt'
c.fonts.prompts = 'default_size default_family'

# Native alpha surfaces require a newly opened window (or :restart).
c.window.transparent = True

# Compact rail: reveal at the window edge or briefly while switching tabs.
c.tabs.position = 'left'
c.tabs.width = 186
c.tabs.favicons.scale = 0.95
c.tabs.show = 'switching'
c.tabs.show_switching_delay = 1200
c.tabs.padding = {'top': 8, 'bottom': 8, 'left': 10, 'right': 10}
c.tabs.title.format = '{audio}{current_title}'
c.tabs.title.format_pinned = '{audio}{current_title}'
c.tabs.indicator.width = 2
c.tabs.indicator.padding = {'top': 8, 'bottom': 8, 'left': 0, 'right': 6}
c.tabs.pinned.shrink = False

# Keep commands, prompts and mode indicators accessible when chrome is hidden.
c.statusbar.position = 'top'
c.statusbar.show = 'in-mode'
c.statusbar.padding = {'top': 6, 'bottom': 6, 'left': 10, 'right': 10}
# Keep the URL/hover tooltip and charging capsule; omit bracketed counters.
c.statusbar.widgets = ['keypress', 'search_match', 'url', 'progress']
c.completion.height = '35%'
c.completion.shrink = True

# The portable palette can be overridden by the active Omarchy theme.
config.source('omarchy_theme.py')
# Source just this file to change colors without resetting the layout.
# Website colors stay native when their light/dark mode conflicts with the theme.

# The centered command deck keeps the native input and unfolds completions below it.
# Commands: :reload; DuckDuckGo: :open words; Google: :@google words.
# o/O open this same bar for the current/new tab; Esc closes it.
# ,s switches themed website styling/original appearance in every tab, without reload.
# The switch lasts for this session and survives :config-source.
# Website targets: GitHub, Google, DuckDuckGo, YouTube, qutebrowser docs, and articles.
# Charging progress follows real page loads and the desktop animation preference.
config.source('ui_motion.py')
config.source('rail_viewport.py')
config.source('ui_chrome.py')
config.source('hover_sidebar.py')
config.source('ui_status.py')
config.source('reload_ring.py')
config.source('web_theme.py')
config.source('pinned_tabs.py')
config.source('research_trails.py')
config.source('glance_panel.py')
config.source('glance_page.py')
config.source('link_glance.py')
config.source('tab_spaces.py')
config.source('split_tabs.py')
config.source('folder_audio.py')
config.source('centered_command.py')
config.source('ui_toasts.py')
config.source('ui_downloads.py')
config.source('batch_filing.py')
config.bind(',d', 'zen-toggle-downloads')
config.bind(',z', 'zen-toggle-ui')
config.bind(',u', 'cmd-set-text -s :recently-closed')
config.bind(',t', 'cmd-set-text -s :trail')
config.bind(',g', 'glance')
config.bind(',a', 'sounding-tabs')
config.bind(',v', 'tab-split')
config.bind(',V', 'cmd-set-text -s :tab-split')
config.bind(',w', 'split-focus')
config.bind(',s', 'zen-toggle-web')
config.bind(',fr', 'cmd-set-text -s :space-rename')
config.bind(',fm', 'cmd-set-text -s :space-move')
config.bind(',ff', 'cmd-set-text -s :space-focus')
config.bind(',ft', 'space-mark')
config.bind(',fb', 'space-file-picker')
config.bind(',fl', 'space-unfile')
config.bind(',fu', 'space-unpin')
config.bind('o', 'cmd-set-text -s :open')
config.bind('O', 'cmd-set-text -s :open -t')
config.bind('<Ctrl-l>', 'cmd-set-text :open {url:pretty}')
config.bind('<Ctrl-t>', 'cmd-set-text -s :open -t')
config.bind('<Ctrl-l>', 'cmd-set-text :open {url:pretty}', mode='insert')
config.bind('<Ctrl-t>', 'cmd-set-text -s :open -t', mode='insert')

# Count only pinned tabs, in tab-bar order; Alt+0 selects the tenth.
for _number, _digit in enumerate('1234567890', 1):
    _key = f'<Alt-{_digit}>'
    _command = f'pinned-tab-focus {_number}'
    config.bind(_key, _command)
    config.bind(_key, _command, mode='insert')
