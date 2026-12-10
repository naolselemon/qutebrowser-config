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
c.tabs.new_position.unrelated = 'first'
c.tabs.new_position.related = 'first'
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

# Keep profile-specific settings above the shared features and shortcut map.
config.source('core/bootstrap.py')
config.source('core/bindings.py')
