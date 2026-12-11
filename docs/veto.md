# Veto

Veto is an optional ad blocker for qutebrowser. It blocks requests, popups, and redirects that match your rules. Page filters can also hide ads without blocking a request.

> A click is a choice, not a blank check.

[Setup](#set-up-a-rule-list) · [Everyday use](#everyday-use) · [Local rules](#local-rules) · [Recovery](#snapshots-and-recovery) · [All commands](../README.md#veto-commands)

## Set up a rule list

New profiles use qutebrowser’s stock blocker. To try Veto without changing your everyday profile, start with the [temporary-profile walkthrough](../README.md#2-preview-in-a-temporary-profile).

1. **Choose a list.** In a regular window, run `:veto-status` and open **Details** to find the path to `veto.txt`. In the same directory, create `veto-sources.txt`. Each line is a name and a URL. For HaGeZi Light, paste this line:

   ```text
   hagezi-light https://raw.githubusercontent.com/hagezi/dns-blocklists/main/adblock/light.txt
   ```

2. **Install it.** Run `:veto-update`. When it finishes, `:veto-subscriptions` shows which lists were installed or why an update failed. Downloading a list doesn’t switch the active blocker in the current session.
3. **Switch to Veto.** Run `:veto-adopt`, then `:veto-status`. Look for **Veto on · stock off**. To switch back now and on future launches, run `:veto-stock`. Your rules stay installed.

<details>
<summary>Which list formats work?</summary>

Use a UTF-8 Adblock list that starts with a header such as `[Adblock Plus]`, not a hosts file. Veto validates all lists together with your optional `veto.txt`. Unsupported rules reject the whole update; the working snapshot stays in place.

- Give each source a unique name. `#` and `!` start whole-line comments in `veto-sources.txt`.
- Use HTTPS. Redirects must stay on the same origin. Plain HTTP works only for literal loopback IPs. Downloads follow the application proxy policy and send no browser cookies.
- Limits: eight lists, 8 MiB each, 24 MiB total, 30 seconds per batch.
- To unsubscribe, remove the line and run `:veto-update`. To remove every subscription, keep at least one valid local rule.

</details>

<a name="inspect-a-decision-or-retry-a-navigation"></a>

## Everyday use

**Why would this be blocked?** From the page you’re investigating, run `:veto-why ads.example.org script`. This checks the rules without sending a request. Open **Details** to see the source file, line number, and matching filter. Here’s what that looks like with one local rule:

<img src="../assets/veto-why.png" width="348" alt="Veto would block this script. Details show the matching rule: veto.txt:1 ||ads.example.org^.">

| When you want to… | What to do |
| :--- | :--- |
| Let a login popup through | Run `:veto-allow-once`, then repeat the click within 30 seconds. Only that destination in this tab gets a retry. |
| Check whether Veto broke a page | Run `:veto-pause` and reload. Run `:veto-resume` and reload to turn filtering back on for that hostname. |
| Find out why something is hidden | Run `:veto-why URL cosmetic` for CSS or `:veto-why URL scriptlet` for a scriptlet. Use the affected frame’s URL. |
| Watch matches without blocking | In a regular window, run `:veto-observe`, browse, then read `:veto-observations`. Stock can still block. |

<details>
<summary>Retry limits and private windows</summary>

A retry is specific to a tab, site, destination, and event type. With an explicit URL, `:veto-allow-once URL redirect` permits one redirect; omitting the type means `popup`. Path and query must match; fragments are ignored. The grant expires after one use, 30 seconds, a successful new page load, or a rules reload. It doesn’t allow the next redirect or override a separate network block.

Regular and private windows share the rules and blocker mode, **not** site pauses. Veto keeps no request history. Observation counts regular-profile matches only and resets when the mode or rules change. Private diagnostics stay in the invoking window.

</details>

## Local rules

Put one filter per line in `veto.txt`. Run `:veto-reload` to apply edits without downloading lists, then reload the page. A bad edit leaves the working rules in place. These examples use reserved domains, not a bundled blocklist.

```text
||ads.example.org^
@@||images.ads.example.org^
```

The first line blocks `ads.example.org` and its subdomains. The second lets `images.ads.example.org` through: a matching `@@` exception wins over a block.

**No subscription?** You can test a nonempty `veto.txt` on its own. Run `:set --temp content.blocking.enabled false`, then `:veto-on`. When you’re done, run `:veto-off` and `:set --temp content.blocking.enabled true` to restore stock for the session.

<details>
<summary>Request patterns, popups, and redirects</summary>

```text
/metrics/collect^$xhr,third-party,domain=news.example|~account.news.example
||offers.example^$popup,domain=news.example
||bounce.example^$redirect,third-party
```

The first rule blocks cross-site fetch/XHR requests to a matching path from `news.example`, except its `account` subdomain. The others block an `offers.example` popup opened from `news.example` and a cross-site top-level redirect to `bounce.example`.

- **Patterns:** `*` matches any text, `^` a separator or the end, `|` the start or end, and `||` a hostname boundary. Matching uses case-insensitive ASCII and encoded URLs, including ports and queries but not credentials or fragments. Use punycode for international hosts.
- **Modifiers:** After `$`, separate types and conditions with commas. Types include `script`, `image`, `stylesheet`, `font`, `xhr` (`xmlhttprequest`), `document`, `subdocument`, `object`, `media`, `ping`, `websocket`, `csp_report`, and `other`. Prefix a type with `~` to exclude it. `domain=` names the originating page, not the destination.
- **Party:** `first-party` and `third-party` compare registrable domains, including private suffixes, using `libpsl.so.5`. IPs and single-label hosts use exact identity. Unknown context doesn’t satisfy a party restriction.
- **Navigation:** Popup and redirect filters are separate from request types; don’t mix or negate them. A blank popup is checked at its first HTTP(S) destination. Crossing sites alone doesn’t trigger a block. Use `@@` with the same event type for an exception. Qt popup settings and network filters still apply.

</details>

### Page filters and scriptlets

```text
news.example##.sponsored
help.news.example#@#.sponsored
```

Hide `.sponsored` on the news site, even when it appears after load, but keep it visible on the help site. Each HTTP(S) frame uses its own hostname. A network `@@` exception doesn’t turn off page filters.

<details>
<summary>Supported selectors and scriptlets</summary>

Use tags, classes, IDs, attribute presence or equality, and descendant or child combinators. A bare `##` selector is global. To narrow it, list domains separated by commas and use `~` for exclusions. Procedural selectors and arbitrary styles aren’t supported.

```text
news.example##+js(remove-class, ad-layout, #article)
news.example##+js(set-attr, #article, data-compact, true)
help.news.example#@#+js(set-attr, #article, data-compact, true)
```

Scriptlets are bundled functions, not downloaded JavaScript. They require an explicit positive hostname and run in an isolated world. `remove-class` takes a class token, an optional `.class` or `#id` selector, and optional `stay` or `complete` behavior. `set-attr` accepts a `.class` or `#id`, a lowercase `data-*` attribute, and an empty value, a boolean, or an integer from 0 to 32767. An exact `#@#+js(...)` exception wins. [Scriptlet sources and license](../config/veto/vendor/SOURCES.txt).

</details>

## Snapshots and recovery

| What happened? | What to do |
| :--- | :--- |
| An update was rejected | Open `:veto-subscriptions` and read **Details**. Correct the source and retry. The old rules are still active. |
| A valid update broke a site | Run `:veto-rollback` in a regular window. It restores the previous installed rules offline without overwriting `veto.txt`. |
| Veto reports **previous snapshot** at startup | The current snapshot was unreadable. Veto is using the previous one; `:veto-rollback` makes that choice permanent. |
| You want stock but Veto’s commands are unavailable | Create an empty `veto-stock` beside `veto.txt` and restart qutebrowser. |

Veto keeps two snapshots in the profile’s data directory at `veto/subscriptions.sqlite3`. On launch it verifies the saved sources and loads the compiled matcher. A missing or stale cache is rebuilt offline. Unchanged updates don’t consume the rollback slot.

Automatic startup leaves stock settings alone if there’s no usable snapshot, you’ve opted out, blocking is explicitly disabled, or stock has a URL whitelist or site-specific settings.

## Benchmarks and pilots

These are optional developer checks, not setup steps. Run them from the repository root.

<details>
<summary>Measure startup or compare blocking</summary>

```sh
python tests/veto_startup.py
python tests/veto_startup.py --snapshot ~/.local/share/qutebrowser/veto/subscriptions.sqlite3
```

The first uses a fixture; the second uses a temporary copy of your installed rules. Both compare median time and memory for text compilation versus cached restore in fresh processes, **not** whole-browser startup.

`tests/veto_comparison.py` compares Veto with both stock backends in disposable profiles. It counts unwanted loads and checks that a direct link, login popup, payment redirect, and account request still work. `tests/veto_latency.py` measures warmed matcher calls. Both need qutebrowser’s `adblock` Python binding. Run `python tests/veto_observe.py` or `python tests/veto_recovery.py` to exercise observation or offline recovery.

</details>

<details>
<summary>Replay a browsing flow or evaluate a candidate rule</summary>

```sh
python tests/veto_pilot.py
python tests/veto_promotion.py
```

Both default to offline replays in disposable profiles. The pilot’s `--live` mode checks three specific flows: RamoFlix → Movies, The Verge → Tech, and FirebaseUI sign-in → provider picker. It never enters credentials, submits a form, or follows an ad. Filter with `--site catalog`, `news`, or `signin`; `--rounds 1` is a smoke test. Stock and Veto are compared with matched domains where possible. A missing request is not proof of successful blocking.

`python tests/veto_promotion.py --live --report verge.json` compares HaGeZi Light with and without one candidate rule. Both policies must reach the same readable article. With `--manual-consent`, choose once in a temporary window; the regular profile is untouched. An **INSTALL** result gives a rule and undo instructions; nothing is installed for you. Exit status 2 means the evidence is insufficient. Both tools write `--report` only to a new file.

</details>
