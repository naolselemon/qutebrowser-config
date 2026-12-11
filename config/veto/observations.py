"""Session-only aggregate rule hits. Never accept a URL, tab, timestamp or rule body."""


class Observations:
    LIMIT = 32

    def __init__(self):
        self.hits = {}
        self.overflow = 0

    def record(self, rule, channel):
        if rule is None:
            return
        key = rule.source, rule.line, rule.block, channel
        if key in self.hits or len(self.hits) < self.LIMIT:
            self.hits[key] = self.hits.get(key, 0) + 1
        else:
            self.overflow += 1

    def describe(self):
        rows = [f'{label}:{line} would {"block" if block else "allow"} {channel} ×{n}'
                for (label, line, block, channel), n in self.hits.items()]
        if self.overflow:
            rows.append(f'{self.overflow} additional matches outside the display limit')
        return 'Veto observations: ' + ('; '.join(rows) if rows else 'no matching events.')
