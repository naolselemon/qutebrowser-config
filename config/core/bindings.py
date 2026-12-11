"""Portable keyboard bindings. Loaded after the features register their commands."""
config.bind(',d', 'zen-toggle-downloads')
config.bind(',z', 'zen-toggle-ui')
config.bind(',u', 'cmd-set-text -s :recently-closed')
config.bind(',t', 'cmd-set-text -s :trail')
config.bind(',g', 'glance')
config.bind(',a', 'sounding-tabs')
config.bind(',v', 'tab-split')
config.bind(',V', 'cmd-set-text -s :tab-split')
config.bind(',w', 'split-focus')
config.bind(',s', 'site-theme dark')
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
