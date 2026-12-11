"""Scope Veto pauses and opt-in observation to the owning WebEngine profile."""
from contextvars import ContextVar
from qutebrowser.qt.webenginecore import QWebEngineUrlRequestInterceptor

# A callback without a positively identified regular profile is never observed.
observed_request = ContextVar('veto_observed_request', default=None)


class _ScopedRequests(QWebEngineUrlRequestInterceptor):
    """Associate Qt's profile-less request callback with its pause set for this call only."""

    def __init__(self, profile, native, context):
        super().__init__(profile)
        self.native = native
        self.context = context
        self.paused = set()
        self.observing = False

    def interceptRequest(self, info):
        token = self.context.set(self.paused)
        observation = observed_request.set(info) if self.observing else None
        try:
            # Still run qutebrowser's own interceptor, including header policy,
            # internal URL protections and every registered extension callback.
            self.native.interceptRequest(info)
        finally:
            if observation is not None:
                observed_request.reset(observation)
            self.context.reset(token)


def paused_sites(profile):
    scoped = getattr(profile, '_veto_scoped_requests', None)
    return scoped.paused if scoped is not None else ()


def _scope(profile, context):
    scoped = getattr(profile, '_veto_scoped_requests', None)
    if scoped is None:
        from qutebrowser.browser.webengine import webenginesettings
        scoped = _ScopedRequests(profile, webenginesettings._req_interceptor, context)
        profile._veto_scoped_requests = scoped
        profile.setUrlRequestInterceptor(scoped)
    return scoped


def _release(profile, scoped):
    if not scoped.paused and not scoped.observing:
        scoped.native.install(profile)
        del profile._veto_scoped_requests
        scoped.deleteLater()


def observe_regular(enabled, context):
    from qutebrowser.browser.webengine import webenginesettings
    profile = webenginesettings.default_profile
    if profile is None or profile.isOffTheRecord():
        return
    if enabled:
        _scope(profile, context).observing = True
    elif (scoped := getattr(profile, '_veto_scoped_requests', None)) is not None:
        scoped.observing = False
        _release(profile, scoped)


def set_paused(profile, host, paused, context):
    if paused:
        _scope(profile, context).paused.add(host)
    elif (scoped := getattr(profile, '_veto_scoped_requests', None)) is not None:
        scoped.paused.discard(host)
        _release(profile, scoped)
