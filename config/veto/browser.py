"""Veto browser modes, diagnostics and profile-local rule management."""
from contextvars import ContextVar
from pathlib import Path

from qutebrowser.api import cmdutils, config as qconfig
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QUrl
from qutebrowser.utils import message, objreg, standarddir, usertypes

from veto import grants
from veto.engine import RuleSet
from veto.navigation import install as install_navigation
from veto.observations import Observations
from veto.options import NAVIGATION_TYPES, normalize_type
from veto.pages import prepare as prepare_page, refresh as refresh_pages
from veto.repository import RuleRepository
from veto.rollout import ENABLED, Selection, compatibility
from veto.sites import observe_regular, observed_request, paused_sites, set_paused
from veto.updater import Update


_RULES = Path(standarddir.config()) / 'veto.txt'
_REPO = RuleRepository(_RULES, Path(standarddir.data()))
_SCHEMES = frozenset(('http', 'https', 'ws', 'wss'))
_ENCODED = QUrl.ComponentFormattingOption.FullyEncoded
_URL_FLAGS = QUrl.UrlFormattingOption.RemoveUserInfo | QUrl.UrlFormattingOption.RemoveFragment | _ENCODED
_ACTION_RESULTS = {
    'on': 'Veto enabled.', 'off': 'Veto turned off.',
    'adopt': 'Veto selected as the default blocker.', 'stock': 'Stock blocker selected.',
    'observe': 'Veto set to observe only.', 'reload': 'Veto rules reloaded.',
    'pause': 'Veto paused for this site.', 'resume': 'Site resumed in Veto.',
}
_KINDS = {
    'main_frame': 'document', 'preload_main_frame': 'document',
    'sub_frame': 'subdocument', 'preload_sub_frame': 'subdocument',
    'stylesheet': 'stylesheet', 'script': 'script', 'image': 'image', 'favicon': 'image',
    'font_resource': 'font', 'object': 'object', 'plugin_resource': 'object',
    'media': 'media', 'worker': 'script', 'shared_worker': 'script', 'service_worker': 'script',
    'json': 'script', 'xhr': 'xmlhttprequest', 'ping': 'ping', 'websocket': 'websocket',
    'sub_resource': 'other', 'prefetch': 'other', 'csp_report': 'csp_report',
}


class _Slot:
    """qutebrowser registers callbacks but has no unregister API. Keep one callable."""
    registered = False
    handler = None
    page_bundle = None
    installation = None

    def __init__(self):
        self.rules = RuleSet.parse(())

    def __call__(self, request):
        handler = self.handler
        if handler is not None:
            handler(request)


if not hasattr(objects, '_veto_slot'):
    objects._veto_slot = _Slot()
_slot = objects._veto_slot
if not hasattr(_slot, 'sites_context'):
    _slot.sites_context = ContextVar('veto_paused_sites', default=())
if not hasattr(_slot, 'selection'):
    _slot.selection = Selection(_RULES.with_name('veto-stock'))
    _slot.observer = None


def _site(url):
    if url is None or url.scheme() not in _SCHEMES:
        return ''
    return url.host(_ENCODED).removesuffix('.')


def _override(source, host, paused):
    if _slot.handler is None:
        return 'Veto is off'
    if _slot.observer is not None:
        return 'observe only; Veto does not enforce'
    if qconfig.get('content.blocking.enabled') or (
            host and qconfig.get('content.blocking.enabled', url=source)):
        return 'stock blocking is enabled'
    if host in paused:
        return 'site paused'
    return None


def _match(url, source_host, kind):
    return _slot.rules.match(url.toString(_URL_FLAGS), _site(url), source_host, kind)


def _intercept(request):
    url = request.request_url
    observer = _slot.observer
    if (url.scheme() not in _SCHEMES or (observer is None and request.is_blocked)
            or (observer is not None and observed_request.get() is not request._webengine_info)):
        return
    source = request.first_party_url
    source_host = _site(source)
    kind = _KINDS.get(getattr(request.resource_type, 'name', ''), '')
    rule = _match(url, source_host, kind)
    if observer is not None:
        if source_host not in _slot.sites_context.get():
            observer.record(rule, 'request')
        return
    if rule is None or not rule.block or _override(source, source_host, _slot.sites_context.get()):
        return
    request.block()


def _navigation(page, source, url, kind):
    """Return True only for a denied navigation, not for ordinary document loads."""
    host = _site(url)
    if url.scheme() not in ('http', 'https') or not host:
        return False
    source_host = _site(source)
    rule = _match(url, source_host, kind)
    if _slot.observer is not None:
        if not page.profile().isOffTheRecord() and source_host not in paused_sites(page.profile()):
            _slot.observer.record(rule, kind)
        return False
    if not rule or not rule.block or _override(source, source_host, paused_sites(page.profile())):
        return False
    retry = source.scheme() in ('http', 'https') and source_host and not url.userInfo()
    if retry:
        if grants.permits(page, source, url, kind, _slot.generation, consume=True):
            return False
        grants.remember(page, source, url, kind, _slot.generation)
    window = objreg.window_registry.get(page.parent()._win_id)
    if window is not None:
        summary = f'Veto blocked a {kind}.'
        detail = f'Veto blocked {kind} to {host} ({rule.source}:{rule.line} {rule.text}).'
        if retry:
            summary += ' Retry: :veto-allow-once'
            detail += ' Run :veto-allow-once in the originating tab, then repeat the action.'
        window._messageview.show_message(message.MessageInfo(
            usertypes.MessageLevel.info, f'{summary}\n{detail}', replace='veto-navigation'))
    return True


def _publish(installation):
    # No event-loop yield between these assignments. Disk-changing operations
    # reach here only after both compilation and the SQLite commit succeeded.
    _slot.rules = installation.rules
    _slot.page_bundle = installation.page_bundle
    _slot.generation = object()
    _slot.installation = installation
    if _slot.observer is not None:
        _slot.observer = Observations()  # Source:line evidence belongs to one generation.


class _DiagnosticError(cmdutils.CommandError):
    """A command failure whose full reason belongs in details, not a native error toast."""


def _restore(*, missing_ok=False, required=False):
    try:
        installed = _REPO.restore(missing_ok=missing_ok, required=required)
    except (OSError, ValueError) as exc:
        raise _DiagnosticError(str(exc)) from exc
    _publish(installed)


def _idle():
    if getattr(_slot, 'operation', None) is not None:
        raise cmdutils.CommandError('A Veto operation is already in progress.')


def _finished(action, installed, error):
    _slot.operation = None
    if error is not None:
        summary = f'Veto {action} failed. Rules unchanged.'
        detail = f'Veto {action} failed: {error}. Previous rules remain in use.'
    else:
        _publish(installed)
        refresh_pages(_slot)
        summary = f'Veto {action} complete.'
        detail = (f'Veto {action} complete: snapshot {installed.version}, {len(installed.rules)} rules. '
                  'Reload open pages for page filters.')
    _slot.last_result = detail
    (message.error if error is not None else message.info)(
        f'{summary}\n{detail}', replace='veto-operation')


def _change_subscriptions(action, profile):
    if profile.isOffTheRecord():
        raise cmdutils.CommandError(f'Veto {action} is unavailable in private windows.')
    _idle()
    op = Update(action, _REPO, _finished)
    _slot.operation = op
    try:
        op.start()
    except (OSError, ValueError) as exc:
        _slot.operation = None
        raise _DiagnosticError(str(exc)) from exc


def _subscriptions(window):
    installed = getattr(_slot, 'installation', None)
    try:
        sources = _REPO.configured(optional=True)
        names = ', '.join(name for name, _ in sources) or 'none'
    except (OSError, ValueError) as exc:
        names = f'invalid manifest: {exc}'
        sources = None
    active = ', '.join(installed.labels) if installed and installed.labels else 'none'
    version = f' (snapshot {installed.version})' if installed and installed.version is not None else ''
    job = getattr(_slot, 'operation', None)
    outcome = f'{job.action} in progress' if job else getattr(_slot, 'last_result', '')
    if job:
        summary = f'Veto {job.action} in progress.'
    elif sources is None:
        summary = 'Veto subscription settings are invalid.'
    elif installed and installed.labels:
        n = len(installed.labels)
        summary = f'Veto: {n} subscription{"s" if n != 1 else ""} installed.'
    elif sources:
        summary = 'Veto subscriptions configured but not installed.'
    else:
        summary = 'No Veto subscriptions installed.'
    detail = f'Veto subscriptions: installed: {active}{version}; configured in {_REPO.manifest}: {names}. {outcome}'.rstrip()
    if window.is_private and (failure := getattr(window, '_veto_last_failure', None)):
        detail += f'\nLast failure in this window: {failure}'
    return f'{summary}\n{detail}'


def _explain(page, source, target, resource):
    page_kind = resource.lower() in ('cosmetic', 'scriptlet')
    kind = resource.lower() if page_kind else normalize_type(resource or 'document')
    if kind is None:
        raise cmdutils.CommandError('Unknown Veto resource or page-filter type.')
    if not target:
        url = source
    elif '://' in target:
        url = QUrl(target, QUrl.ParsingMode.StrictMode)
    else:
        url = QUrl()
        url.setScheme('https')
        url.setPath('/')
        url.setHost(target, QUrl.ParsingMode.StrictMode)
    host = _site(url)
    if not url.isValid() or not host:
        raise cmdutils.CommandError('Expected an HTTP(S)/WS(S) URL or hostname.')
    if page_kind:
        if url.scheme() not in ('http', 'https'):
            raise cmdutils.CommandError('Page filtering applies only to HTTP(S) documents.')
        decisions = []
        applies = False
        for excepted, label, line, text in _slot.rules.pages.reasons(host, kind):
            applies = applies or not excepted
            decisions.append(f'{"except" if excepted else "apply"} {label}:{line} {text}')
        source_host = _site(source)
        override = _override(source, source_host, paused_sites(page.profile()))
        if not source_host or source.scheme() not in ('http', 'https'):
            override = override or 'non-web top-level page'
        state = f' (inactive: {override})' if override else ''
        if override:
            condition = override.partition(';')[0]
            summary = f'Veto {kind} filters inactive: {condition}.'
        elif applies:
            summary = f'Veto would apply {kind} filters.'
        elif decisions:
            summary = f'Veto: all matching {kind} filters are excepted.'
        else:
            summary = f'No matching Veto {kind} rules.'
        detail = f'Veto {kind} rules for {host}{state}: ' + ('; '.join(decisions) or 'no matching rule')
        return f'{summary}\n{detail}'
    source_host = _site(source)
    rule = _match(url, source_host, kind)
    action = 'block' if rule and rule.block else 'allow'
    reason = f'{rule.source}:{rule.line} {rule.text}' if rule else 'no matching rule'
    override = _override(source, source_host, paused_sites(page.profile()))
    if (not override and kind in NAVIGATION_TYPES and rule and rule.block
            and grants.permits(page, source, url, kind, _slot.generation, consume=False)):
        override = 'allow once is armed'
    # Don't echo credentials, paths, or query parameters into the browser log.
    subject = f'{host} ({kind}, from {source_host or "unknown"})'
    if override:
        condition = override.partition(';')[0].capitalize()
        summary = f'{condition}; Veto rules would {action} this {kind}.'
        detail = f'Veto takes no action on {subject}: {override}. Rules alone would {action}: {reason}'
    else:
        summary = f'Veto would {action} this {kind}.'
        detail = f'Veto would {action} {subject}: {reason}'
    return f'{summary}\n{detail}'


def _reply(tab, text, *, replace='veto-command'):
    window = objreg.window_registry[tab.win_id]
    if window.is_private:
        # message.info logs text and broadcasts it to *all* windows.
        window._messageview.show_message(message.MessageInfo(usertypes.MessageLevel.info, text, replace=replace))
    else:
        message.info(text, replace=replace)


def _allow_once(page, source, target, resource):
    site = _site(source)
    if source.scheme() not in ('http', 'https') or not site:
        raise cmdutils.CommandError('Allow once needs an HTTP(S) originating page.')
    override = _override(source, site, paused_sites(page.profile()))
    if override:
        raise cmdutils.CommandError(f'Cannot arm a Veto retry: {override}.')
    if not target:
        kind = grants.arm_last(page, source, _slot.generation)
        if kind is None:
            raise cmdutils.CommandError('No recent Veto navigation denial on this page.')
        return kind
    kind = normalize_type(resource or 'popup')
    if kind not in NAVIGATION_TYPES:
        raise cmdutils.CommandError('Allow once takes popup or redirect, not a network resource type.')
    url = QUrl(target, QUrl.ParsingMode.StrictMode)
    if not url.isValid() or url.scheme() not in ('http', 'https') or not _site(url) or url.userInfo():
        raise cmdutils.CommandError('Allow once needs an absolute HTTP(S) URL without credentials.')
    rule = _match(url, site, kind)
    if not rule or not rule.block:
        raise cmdutils.CommandError('No matching navigation block to allow once.')
    grants.arm(page, source, url, kind, _slot.generation)
    return kind


def _page_enabled(page, url):
    return not _override(url, _site(url), paused_sites(page.profile()))


def _hooks():
    _slot.navigation = _navigation
    install_navigation(_slot)
    if not _slot.registered:
        from qutebrowser.api import interceptor
        interceptor.register(_slot)
        _slot.registered = True


def _mode(mode):
    if mode != 'off':
        _hooks()
    if mode == 'observe' or _slot.observer is not None:
        observe_regular(mode == 'observe', _slot.sites_context)
    _slot.observer = Observations() if mode == 'observe' else None
    _slot.generation = object()
    _slot.handler = None if mode == 'off' else _intercept
    if mode != 'on':
        _slot.selection.release()
    refresh_pages(_slot)


def _startup(window):
    selection = _slot.selection
    if selection.started:
        return
    selection.started = True
    installed = getattr(_slot, 'installation', None)
    if not installed or installed.version is None or not qconfig.get(ENABLED):
        return
    try:
        if selection.preferred_stock():
            return
    except OSError as exc:
        message.error(f'Veto could not read the blocker preference; retaining stock: {exc}')
        return
    reason = compatibility()
    if reason:
        message.info(f'Veto kept stock blocking: {reason}.')
        return
    # Called after the native extension registry and config are initialized,
    # before the first URL (including a restored session) is handed to Qt.
    _mode('on')
    selection.take_over()


# Validate before replacing a live command/handler pair: a bad config-source
# must leave its last compatible parser, decision API and snapshot together.
try:
    _idle()
    _restore(missing_ok=_slot.handler is None, required=_slot.handler is not None)
except cmdutils.CommandError as exc:
    if 'veto-status' in objects.commands or 'veto' in objects.commands:
        raise
    message.error(str(exc))  # Fresh profile: keep :veto-reload available to recover.
else:
    _slot.navigation = _navigation
    if _slot.handler is not None:
        _slot.handler = _intercept
        _hooks()

_slot.page_enabled = _page_enabled
_slot.prepare_page = prepare_page
_slot.refresh_pages = refresh_pages
MainWindow._zen_veto_install = _startup
refresh_pages(_slot)


def _dispatch(tab, action, target='', resource=''):
    try:
        _command(tab, action, target, resource)
    except _DiagnosticError as exc:
        # The command runner broadcasts CommandError text. Keep the actual
        # file/parse diagnostic retrievable without broadcasting private data.
        window = objreg.window_registry[tab.win_id]
        detail = f'Veto {action} failed: {exc}'
        if window.is_private:
            window._veto_last_failure = detail
        else:
            _slot.last_result = detail
        raise cmdutils.CommandError(f'Veto {action} failed. See :veto-subscriptions.') from None


def _command(tab, action, target, resource):
    source = tab.url()
    page = tab._widget.page()
    profile = page.profile()
    if action == 'why':
        _reply(tab, _explain(page, source, target, resource))
        return
    if action == 'allow-once':
        kind = _allow_once(page, source, target, resource)
        _reply(tab, f'Veto: retry one {kind} within 30 seconds.')
        return
    installed = getattr(_slot, 'installation', None)
    if action == 'observations':
        if profile.isOffTheRecord():
            text = 'Veto does not record observations from private windows.'
        elif _slot.observer is None:
            text = 'Veto observations are off; no retained events.'
        elif _slot.observer.hits:
            text = f'Veto recorded rule matches.\n{_slot.observer.describe()}'
        else:
            text = 'Veto observations: no matching events.'
        _reply(tab, text)
        return
    if action == 'subscriptions':
        _reply(tab, _subscriptions(objreg.window_registry[tab.win_id]))
        return
    if action in ('update', 'rollback') or (action == 'reload' and installed and installed.version is not None):
        _change_subscriptions(action, profile)
        _reply(tab, f'Veto {action} started.', replace='veto-operation')
        return
    had_pages = getattr(_slot, 'page_bundle', None) is not None
    if action in ('on', 'observe', 'adopt', 'stock'):
        if action in ('observe', 'stock', 'adopt') and profile.isOffTheRecord():
            raise cmdutils.CommandError(f':veto-{action} requires a non-private window.')
        if action == 'on' and qconfig.get(ENABLED):
            raise cmdutils.CommandError('Stock blocking is on. Turn it off before :veto-on.')
        if action in ('adopt', 'stock'):
            _idle()
            if action == 'adopt':
                if not installed or installed.version is None:
                    raise cmdutils.CommandError('Install a validated snapshot with :veto-update first.')
                if reason := compatibility():
                    raise cmdutils.CommandError(f'{reason.capitalize()}.')
                _hooks()  # Verify hooks before releasing the opt-out or muting stock.
            try:
                _slot.selection.prefer(stock=action == 'stock')
            except OSError as exc:
                raise _DiagnosticError(f'Cannot save blocker preference: {exc}') from exc
        if action == 'stock':
            _mode('off')
            if not qconfig.get(ENABLED):
                runtime_config.instance.set_obj(ENABLED, True)
        else:
            if not installed or installed.version is None:
                _restore(required=True)
            _mode('observe' if action == 'observe' else 'on')
            if action == 'adopt':
                _slot.selection.take_over()
    elif action == 'off':
        _mode('off')
    elif action == 'reload':
        _idle()
        _restore(required=_slot.handler is not None)
    elif action in ('pause', 'resume'):
        site = _site(source)
        if not site or source.scheme() not in ('http', 'https'):
            raise cmdutils.CommandError('Site pauses apply only to HTTP(S) pages.')
        set_paused(profile, site, action == 'pause', _slot.sites_context)
    if action in ('reload', 'pause', 'resume'):
        refresh_pages(_slot)
    if action != 'status':
        text = _ACTION_RESULTS[action]
        if had_pages or _slot.page_bundle is not None:
            text += '\nReload the page to apply page-filter changes.'
        _reply(tab, text)
        return

    mode = 'on' if _slot.handler is not None else 'off'
    if _slot.observer is not None:
        mode = 'observe only'
    site = _site(source)
    stock = ('on' if qconfig.get('content.blocking.enabled') else
             'on for this site' if site and qconfig.get('content.blocking.enabled', url=source) else 'off')
    if mode == 'on' and stock != 'off':
        mode = 'on standby'
    site_mode = 'paused' if site in paused_sites(profile) else 'not paused'
    summary = f'Veto {mode} · stock {stock}'
    if site_mode == 'paused':
        summary += ' · site paused'
    suffix = f'; {site}: {site_mode}' if site else ''
    if installed and installed.version is not None:
        suffix += f'; snapshot {installed.version}, {len(installed.labels)} subscription(s)'
        if installed.recovered:
            summary += ' · previous snapshot'
            suffix += '; active snapshot unreadable; using previous snapshot (use :veto-rollback)'
    detail = f'Veto {mode}; stock blocking {stock}; {len(_slot.rules)} rules (local: {_RULES}){suffix}.'
    _reply(tab, f'{summary}.\n{detail}')


def _simple_command(action, description):
    def handler(tab):
        _dispatch(tab, action)
    handler.__doc__ = description
    return handler


def _why(tab, target: str = '', resource: str = ''):
    """Explain the Veto decision for a request, navigation or page filter.

    Args:
        target: Request URL or host (default: current page).
        resource: Resource type, popup, redirect, cosmetic or scriptlet (default: document).
    """
    _dispatch(tab, 'why', target, resource)


def _retry(tab, target: str = '', resource: str = ''):
    """Allow one navigation retry in this tab for 30 seconds.

    Args:
        target: Destination URL (default: last denied navigation).
        resource: Navigation type: popup or redirect.
    """
    _dispatch(tab, 'allow-once', target, resource)


def _register_commands():
    descriptions = {
        'status': 'Show Veto mode, stock blocking, local rules and site status.',
        'on': 'Enable Veto for this session when stock blocking is off.',
        'off': 'Disable Veto for this session.',
        'reload': 'Validate and reload local rules with the installed subscriptions.',
        'pause': 'Pause Veto for the current site in this profile.',
        'resume': 'Resume Veto for the current site in this profile.',
        'subscriptions': 'Show configured and installed subscriptions and the last operation.',
        'update': 'Fetch and validate the configured subscriptions in a regular window.',
        'rollback': 'Restore the previous subscription snapshot in a regular window.',
        'observe': 'Observe rule matches without enforcing Veto in a regular window.',
        'observations': 'Show counts for observed rules without listing visited URLs.',
        'adopt': 'Use the installed Veto snapshot as the default blocker.',
        'stock': 'Use stock blocking now and on future launches.',
    }
    handlers = {action: _simple_command(action, text) for action, text in descriptions.items()}
    handlers['why'] = _why
    handlers['allow-once'] = _retry
    replaced = {}
    registered = []
    try:
        for action, handler in handlers.items():
            name = 'veto-' + action
            if name in objects.commands:
                replaced[name] = objects.commands.pop(name)
            cmdutils.argument('tab', value=cmdutils.Value.cur_tab)(handler)
            cmdutils.register(name=name, no_cmd_split=True, no_replace_variables=True)(handler)
            registered.append(name)
    except Exception:
        for name in registered:
            del objects.commands[name]
        objects.commands.update(replaced)
        raise
    objects.commands.pop('veto', None)  # Remove the former dispatcher on a live upgrade.


_register_commands()
