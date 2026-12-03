# Qutebrowser Config

A Zen-inspired qutebrowser setup: a pinned shelf and vertical tab rail, a centered command deck, searchable open and recently closed tabs, a Find in Page lens, and a download dock. Restored tabs load when selected; background tabs unload after 30 minutes.

![Qutebrowser showing the pinned shelf, vertical tab rail, and Tab Switchboard](assets/preview.png)

## Install on Linux

Install **qutebrowser 3.7.0 with Qt 6.8+ / QtWebEngine and Python 3.11+**. Use your distribution’s package if it meets those versions, or follow the [upstream install guide](https://github.com/qutebrowser/qutebrowser/blob/main/doc/install.asciidoc). No Omarchy, GNOME, or Hyprland required. Tested with qutebrowser 3.7.0 and QtWebEngine 6.11.2; upgrades can change the internal APIs this config uses.

Quit qutebrowser first. These commands back up your existing config before copying the files:

```sh
git clone https://github.com/naolselemon/qutebrowser-config.git
cd qutebrowser-config

qute="${XDG_CONFIG_HOME:-$HOME/.config}/qutebrowser"
{ [ ! -d "$qute" ] || cp -a -- "$qute" "$qute.backup-$(date +%Y%m%d-%H%M%S)"; } &&
  mkdir -p -- "$qute" && cp -- config/* "$qute/"
```

Launch `qutebrowser`. To update, run `git pull` in the clone, copy the files again, then restart qutebrowser. Your bookmarks, history, cookies, and sessions aren’t part of this repository.

## Keys

| Key | Action |
| --- | --- |
| `o` / `O` | Open a URL or search in this tab / a new tab. Use `:@google words` for Google. |
| `gt` | Search open tabs by title or address. |
| `,u` / `u` | Search recently closed tabs in this window / undo the last close immediately. |
| `/` / `?` | Find in the current page forward / backward; `n` and `N` repeat. |
| `Ctrl+P` | Pin or unpin the selected tab in normal mode. Drag tabs to reorder within either section. |
| `Alt+1` … `Alt+0` | Jump to pinned tabs 1–10. |
| `,d` / `,z` / `,s` | Toggle the download dock / tab rail and status bar / website styling. |

Use `Tab` and `Shift+Tab` to select command deck results, `Enter` to accept, and `Esc` to dismiss.

Edit `palette.toml` in the installed config directory to customize colors. Omarchy’s active palette takes precedence when present. For live theme changes on Omarchy’s default qutebrowser profile, optionally run `omarchy hook install theme-set hooks/50-qutebrowser` from the clone.

[GPL-3.0-or-later](LICENSE)
