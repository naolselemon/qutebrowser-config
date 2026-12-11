"""Select exactly one default enforcer; never rewrite qutebrowser's saved settings."""
from qutebrowser.config import config
from qutebrowser.utils import usertypes


ENABLED = 'content.blocking.enabled'


def has_site_settings():
    values = next(v for v in config.instance if v.opt.name == ENABLED)
    return any(v.pattern is not None for v in values)


def compatibility():
    if config.instance.get('content.blocking.whitelist'):
        return 'stock has a URL whitelist; migrate it before adopting Veto'
    if has_site_settings():
        return 'stock has site-specific blocking settings; review them before adopting Veto'
    return None


class Selection:
    def __init__(self, opt_out):
        self.opt_out = opt_out
        self.previous = None  # UNSET or True only while we own a temporary override.
        self.started = False

    def preferred_stock(self):
        try:
            self.opt_out.lstat()
        except FileNotFoundError:
            return False
        return True

    def prefer(self, stock):
        if stock:
            self.opt_out.touch(mode=0o600, exist_ok=True)
        else:
            self.opt_out.unlink(missing_ok=True)

    def take_over(self):
        if config.instance.get(ENABLED):
            self.previous = config.instance.get_obj_for_pattern(ENABLED, pattern=None)
            config.instance.set_obj(ENABLED, False)

    def release(self):
        previous, self.previous = self.previous, None
        if previous is None or config.instance.get(ENABLED):
            return
        if previous is usertypes.UNSET:
            config.instance.unset(ENABLED)
        else:
            config.instance.set_obj(ENABLED, previous)
