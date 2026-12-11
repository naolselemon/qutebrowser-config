# Veto

> A click is a choice, not a blank check.

[Command reference](../README.md#veto-commands)

## Set up a rule list

**New profiles use stock blocking.** A profile with a validated installed Veto
snapshot uses Veto instead at the next launch, before the first page loads.
No list is fetched at startup. Run `:veto-stock` to stay on stock across restarts.
To try it without changing everyday browsing, open a disposable profile:

```sh
qutebrowser --temp-basedir --config-py "$PWD/config/config.py"
```

**Subscriptions are opt-in.** Create `veto-sources.txt` beside `veto.txt`.
Give each list a short, unique name and an HTTPS URL. For example:

```text
hagezi-light https://raw.githubusercontent.com/hagezi/dns-blocklists/main/adblock/light.txt
```

Run `:veto-update` in a **regular** window, then `:veto-subscriptions` for the
result. Downloading lists does **not** switch blockers mid-session. Updates fetch the configured
lists as one batch, combine them with the optional local `veto.txt`, and check
the whole policy before installing anything. `:veto-why` identifies the
winning source by its name and original line number. Remove a source by editing
the manifest and updating again; an empty manifest removes all subscriptions
only if the local file still provides rules.

Use UTF-8 filter lists beginning with an Adblock header such as `[Adblock Plus]`,
not a hosts file or HTML download page. Rules must fit Veto’s supported subset;
an unsupported modifier, preprocessor directive or scriptlet rejects the update
instead of silently changing its meaning. Use `#` or `!` for whole-line manifest
comments. Limits: eight lists, 8 MiB per response, 24 MiB and 30 seconds per
download batch. Qt Network uses the application proxy policy; no browser cookies.
Redirects must stay on the same origin. Plain HTTP is allowed only for literal
loopback IPs (local mirrors).

Once the update succeeds, use `:veto-adopt` to switch now. `:veto-stock` switches back without deleting the rules. For a session-only test, turn stock off with `:set --temp content.blocking.enabled false`, then run `:veto-on`.

## Local rules

Run `:veto-status` to find the profile’s `veto.txt`. Put one filter per
line; empty lines and `!` comments are ignored. For example:

```text
||ads.example.org^
@@||images.ads.example.org^
/metrics/collect^$xhr,third-party,domain=news.example|~account.news.example
||offers.example^$popup,domain=news.example
||bounce.example^$redirect,third-party
```

The first two rules block a host and its subdomains except the image host. The
third blocks cross-site fetch/XHR requests containing `/metrics/collect` followed
by a separator or the end of the URL, from `news.example` pages but not its
`account` subdomain. These are examples, not a bundled blocklist.

- **URL patterns:** case-insensitive ASCII substrings; `*` matches any text,
  `^` a separator or end, and `|` anchors the start or end. `||` anchors a DNS
  name on a label boundary. Use punycode for international hosts. Paths match
  the encoded URL, including non-default ports and query strings but not
  credentials or fragments. `||host:8080/path` targets an explicit port.
- **Modifiers** after `$` are comma-separated. Resource types include `script`,
  `image`, `stylesheet`, `font`, `xmlhttprequest` (`xhr`), `document`, `subdocument`,
  `object`, `media`, `ping`, `websocket`, `csp_report`, and `other`. Prefix a type
  with `~` to exclude it. `domain=` restricts the **first-party page**, not the
  destination; separate domains with `|` and prefix exclusions with `~`.
- **Party:** `first-party` / `third-party` compare registrable domains (including
  private suffixes) using the system `libpsl.so.5`. Only lists with party rules
  need that library. IPs and single-label hosts use exact identity. Unknown
  context never satisfies a restriction that depends on it.
- **Decisions:** matching `@@` exceptions beat blocks. Veto supports a subset
  of network and page filters, not arbitrary ABP lists: unsupported syntax
  (including raw regex or unknown modifiers) rejects the whole candidate rather
  than silently broadening a rule.
- **Popups and redirects:** the last two examples stop a new window to
  `offers.example` opened from `news.example`, and a cross-site top-level redirect
  to `bounce.example`. An initially blank popup is checked at its first HTTP(S)
  destination. Ordinary links, login windows and payment hops are not blocked
  just because they change sites. Use `@@` with the same event type for a narrow
  exception. Event rules are separate from network filters: they do not apply to
  subresources, cannot be negated or mixed with resource types, and do not
  rewrite URLs. Qt's own popup settings and normal network rules still apply.

### Page filters and scriptlets

**Page filters** use the document’s own hostname, including inside HTTP(S)
iframes. For example:

```text
news.example##.sponsored
help.news.example#@#.sponsored
news.example##+js(remove-class, ad-layout, #article)
news.example##+js(set-attr, #article, data-compact, true)
help.news.example#@#+js(set-attr, #article, data-compact, true)
```

The stylesheet hides `.sponsored` even when the site inserts it later. The
first exception leaves it visible on `help.news.example`. A bare `##` selector
is global; scope it with comma-separated domains and `~` exclusions. Supported
CSS: tags, classes, IDs, ordinary attribute presence/equality, descendant and
child combinators. No procedural selectors or arbitrary styles. A network `@@`
exception does not disable page filters.

Scriptlets require an explicit positive hostname. Rules supply arguments, not
code: `remove-class` accepts one class token, an optional `.class`/`#id` selector
and optional `stay`/`complete`; `set-attr` accepts a `.class`/`#id`, a lowercase
`data-*` attribute and an empty, boolean or integer value from 0 through 32767.
Exact `#@#+js(...)` exceptions win. Both run once per matching HTML document
in an isolated JavaScript world; subsequent DOM observations are the scriptlet’s
own behavior. No trusted-only functions, main-world scripts or downloaded code.
[Source pin, modifications and license](../config/veto/vendor/SOURCES.txt).

## Snapshots and recovery

Veto keeps the current and previous validated source sets in the profile’s
data directory (`veto/subscriptions.sqlite3`). A failed or interrupted update
leaves both intact. An unchanged update does not use up the rollback slot.
On restart Veto verifies the installed sources and loads their versioned compiled
matcher cache. If the cache is missing, damaged or out of date, it rebuilds it
from those sources offline. Unpublished local edits never enter through the cache.
If the active policy cannot be read or compiled but the previous one is valid,
`:veto-status` reports that fallback. Without a usable snapshot Veto leaves stock
alone. Automatic cutover also leaves stock alone when blocking is explicitly
disabled, stock has a URL whitelist or site-specific blocking settings, or the
profile opted out with `:veto-stock`.

Use a regular window to change the saved blocker, install or roll back a
snapshot, reload an installed snapshot, or start observation. If Veto is
unavailable, create an empty `veto-stock` beside `veto.txt` and restart to use stock.

## Inspect a decision or retry a navigation

Use `:veto-why https://cdn.example/metrics/collect xhr` to inspect a request without sending it. For a frame’s page filters, use `cosmetic` or `scriptlet` instead of `xhr`. With `:veto-allow-once URL [popup|redirect]`, only the exact path and query match; fragments are ignored. The default type for an explicit URL is `popup`.

Veto command notifications show a short result. Use **Details** on a status or
diagnostic toast to see the matching rule, list, or snapshot without filling
the screen. A reload or update replaces its progress toast with the outcome.

The rules and on/off mode are shared in-process. Site pauses stay in memory on
their owning WebEngine profile: private and regular windows do not share them.
Veto keeps no request history; private diagnostics appear only in the invoking window.
Observe counts only rule hits delivered to the regular profile, excluding paused
sites. There are no counts for private requests or missed upstream events, and
there is no per-request timing in the live blocker. A mode or ruleset change
discards the tally. Use `:veto-why URL cosmetic` or `scriptlet` to inspect page rules.
Navigation denials show a notice only in the originating window. A retry is
bound to the originating tab, site, event type and destination. It expires after
one use, after 30 seconds, on a successful new page load, or when the rules are
reloaded. Allowing one hop does not grant the rest of a redirect chain or bypass
a separate network block.

After changing enforcement or observe mode, pausing/resuming, or reloading rules, **reload the
page** to apply the new policy to the existing document and its frames. Veto
does not try to reverse JavaScript that has already run. Pausing the top-level
site suppresses page filters in its child frames as well, for that profile only.

## Benchmarks and pilots

Run the following commands from the repository root.

Measure matcher startup with `python tests/veto_startup.py`. To compare with your
own installed rules, pass `--snapshot ~/.local/share/qutebrowser/veto/subscriptions.sqlite3`.
The benchmark uses a temporary copy, alternates text compilation and cache loads
in fresh processes, and reports median time and RAM. It does not time browser launch.

**Reproduce the cutover check** with `python tests/veto_comparison.py`,
`python tests/veto_latency.py`, `python tests/veto_observe.py` and
`python tests/veto_recovery.py`. The first two require qutebrowser’s native
`adblock` Python binding. The comparison uses three disposable profiles and
loopback request counts. Veto must prevent more labeled unwanted loads than
both stock backends without breaking the direct link, login popup, payment
redirect or account request. The benchmark measures warmed matcher calls, not
page-load time. Neither check measures public-web coverage.

**Run the field pilot without switching your profile.** `python tests/veto_pilot.py`
runs sanitized loopback replays. Add `--live` for three reviewed, public flows:
RamoFlix → Movies, The Verge → Tech, and FirebaseUI’s **Sign In with Popup** →
the rendered provider picker. It stops there: no credentials, form submissions,
ad destinations, movie playback, or clicking through consent or challenges.
Use `--site news`, `--site catalog` or `--site signin` to select a subset;
`--rounds 1` is a smoke test, not repeatability evidence.

Every visit starts in a fresh disposable profile. The pilot fetches StevenBlack
and HaGeZi Light once per live run. It compares stock hosts, stock with Veto
observing, Veto enforcing, and stock using the **same HaGeZi domains** as Veto.
If any subscription rule cannot be represented by a hosts entry, the matched
comparison is unavailable rather than silently dropping rules.

`--report field-report.json` writes a **new** JSON file with list hashes, paired
trials, rule locations, and separate outcomes for the labeled nuisance and the
intended flow. An absent request, a consent screen, or the harness stopping a
popup does not count as a blocker success. The sign-in case is a breakage
control, not an ad-blocking score. Any proposed rule for a measured list gap is
tested on a separate seed and never added to your configuration. A live run
returns status 2 for incomplete comparisons and still writes the report.

**Should I add a rule to `veto.txt`?** Run `python tests/veto_promotion.py` for
an offline rehearsal. `python tests/veto_promotion.py --live --report verge.json`
compares HaGeZi Light alone with the same snapshot plus one Verge-only script rule.
It tests Home → Tech → the **same readable article**, twice per policy, in opposite
orders. It will not recommend installation for a missing request, an existing
block/exception, a different article, a consent screen, or a broken link.

By default both sides start with no consent choice. To make your own choice once
in a temporary window, add `--manual-consent`, interact with the website, then
select **Use this choice**. Only recognized first-party consent records are
reused; closing the window cancels. Both sides start from copies of the same
seed. Neither mode reads or changes your regular browser profile.

A live **INSTALL** result prints the exact line to add manually and how to undo
it. **DON’T INSTALL** (exit 2) explains which evidence was missing; leave your
rules alone. Reports include the reviewed script, list hash, decisions and flow
checks, not cookies, consent values, article URLs or history. `--report` never
overwrites an existing file.
