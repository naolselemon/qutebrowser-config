"""Incremental word postings for Aurora. No browser objects or disk access."""
from bisect import bisect_left, insort
from collections import defaultdict
from concurrent.futures import CancelledError
from itertools import chain, islice
import re
from urllib.parse import unquote


_WORD = re.compile(r'\w+')


def _fuzzy(word):
    if not 4 <= len(word) <= 24 or not word.isalpha():
        return None
    # Match a whole vocabulary token, not an entire title or URL. Stop each
    # abbreviation gap at the next requested letter, without crossing '_'.
    short = word[0] + ''.join(fr'[^\W_{c}]{{0,3}}{c}' for c in word[1:])
    edits = []
    for i, char in enumerate(word):
        left, right = word[:i], word[i + 1:]
        edits.append(left + r'[^\W_]?' + right)
        if right:
            edits.append(left + right[0] + char + right[1:])
    return re.compile(short + '|(?:' + '|'.join(edits) + r')\Z').match


class Query:
    def __init__(self, text, cancel=None, previous=None):
        self.previous = previous
        self.refinement = None
        self.cancel = cancel
        self.check()
        self.text = text.strip().casefold()
        words = self.text.split()
        self.words = [(w, _fuzzy(w) if len(words) <= 6 else None) for w in words]

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise CancelledError

    def checked(self, values):
        if self.cancel is None:
            return values
        return self._chunks(values)

    def _chunks(self, values):
        for i, value in enumerate(values):
            if i % 128 == 0:
                self.check()
            yield value


class Document:
    __slots__ = ('key', 'title', 'url', 'name', 'address', 'decoded', 'bare')

    def __init__(self, key, title, url):
        self.key, self.title, self.url = key, title, url
        self.name = title.casefold()
        self.address = url.casefold()
        self.decoded = unquote(self.address).casefold() if '%' in url else ''
        self.bare = self.address.removeprefix('https://').removeprefix('http://').removeprefix('www.')

    def words(self):
        return set(chain(_WORD.findall(self.name), _WORD.findall(self.address), _WORD.findall(self.decoded)))

    def contains(self, term):
        return term in self.name or term in self.address or term in self.decoded

    def exact(self, term):
        return self.name == term or self.address == term or self.bare.removesuffix('/') == term

    def starts(self, term):
        return self.name.startswith(term) or self.bare.startswith(term) or self.address.startswith(term)


def _anchors(word):
    # Substrings need one character or an adjacent pair. Fuzzy matches start
    # with the first letter, unless the edit touches it: then the second
    # letter survives at position 0 (deletion/swap) or 1 (substitution).
    for char in set(word):
        yield char
    for i in range(len(word) - 1):
        yield word[i:i + 2]
    if len(word) >= 3:
        yield '^' + word[0]
        yield '?' + word[1]


class Index:
    def __init__(self):
        self.background = False
        self.docs = {}
        self._postings = {}
        self._tokens = defaultdict(set)
        self._starts = defaultdict(set)

    def put(self, key, title, url):
        old = self.docs.get(key)
        if old is not None:
            if old.title == title and old.url == url:
                return
            self.remove(key)
        self._add(Document(key, title, url))

    def apply(self, changes):
        for key, doc in changes.items():
            if key in self.docs:
                self.remove(key)
            if doc is not None:
                self._add(doc)

    def _add(self, doc):
        self.docs[doc.key] = doc
        for initial in {doc.name[:1], doc.address[:1], doc.bare[:1]}:
            self._starts[initial].add(doc)
        for word in doc.words():
            pages = self._postings.get(word)
            if pages is None:
                pages = self._postings[word] = set()
                for anchor in _anchors(word):
                    self._tokens[anchor].add(word)
            pages.add(doc)

    def remove(self, key):
        doc = self.docs.pop(key)
        for initial in {doc.name[:1], doc.address[:1], doc.bare[:1]}:
            self._starts[initial].remove(doc)
            if not self._starts[initial]:
                del self._starts[initial]
        for word in doc.words():
            pages = self._postings[word]
            pages.remove(doc)
            if not pages:
                del self._postings[word]
                for anchor in set(_anchors(word)):
                    tokens = self._tokens[anchor]
                    tokens.remove(word)
                    if not tokens:
                        del self._tokens[anchor]

    def _bucket(self, fragment):
        if len(fragment) <= 2:
            return self._tokens.get(fragment, ())
        return min((self._tokens.get(fragment[i:i + 2], ())
                    for i in range(len(fragment) - 1)), key=len)

    def _matching(self, fragment, query):
        return (token for token in query.checked(self._bucket(fragment)) if fragment in token)

    def _literal(self, term, query):
        fragment = max(_WORD.findall(term), key=len, default='')
        if not fragment:
            return {doc for doc in query.checked(self.docs.values()) if doc.contains(term)}
        # A single vocabulary hit can borrow the posting directly. Never
        # mutate a posting: several terms and searches can share it.
        hits = None
        owned = False
        for token in self._matching(fragment, query):
            pages = self._postings[token]
            if hits is None:
                hits = pages
            elif owned:
                hits.update(pages)
            else:
                hits = hits | pages
                owned = True
            if len(hits) == len(self.docs):
                break
        if not hits:
            return set()
        if fragment != term:  # Verify punctuation, URL syntax and escapes literally.
            hits = {doc for doc in query.checked(hits) if doc.contains(term)}
        return hits

    def bands(self, query):
        """Separate exact, prefix, literal and fuzzy matches before phrase ranking."""
        if not query.text:
            yield 0, self.docs.values()
            return
        possible = None
        weak = set()
        for term, fuzzy in query.words:
            query.check()
            hits = self._literal(term, query)
            if fuzzy and len(hits) < len(self.docs):
                candidates = set(self._tokens.get('^' + term[0], ()))
                candidates.update(self._tokens.get('^' + term[1], ()))
                candidates.update(self._tokens.get('?' + term[1], ()))
                similar = set()
                for token in query.checked(candidates):
                    if term not in token and fuzzy(token):
                        similar.update(self._postings[token])
                if similar:
                    similar.difference_update(hits)
                    weak.update(similar)
                    hits = hits | similar
            if possible is None:
                possible = hits
            elif len(hits) < len(self.docs):
                possible = possible.intersection(hits)
            if not possible:
                return
        if weak:
            weak.intersection_update(possible)
            possible = possible.difference(weak)
        exact, prefix = set(), set()
        for doc in query.checked(possible.intersection(self._starts.get(query.text[0], ()))):
            if doc.exact(query.text):
                exact.add(doc)
            elif doc.starts(query.text):
                prefix.add(doc)
        yield 0, exact
        yield 1, prefix
        if exact or prefix:
            possible = possible.difference(exact, prefix)
        yield 2, possible
        yield 4, weak

    def matches(self, query):
        for rank, group in self.bands(query):
            phrase = rank == 2 and len(query.words) > 1
            for doc in query.checked(group):
                yield (3 if phrase and not doc.contains(query.text) else rank), doc


class RankedIndex(Index):
    """Pure history postings. No SQL connection, QUrl or widget crosses threads."""

    def __init__(self):
        super().__init__()
        self.priority = {}
        self.by_score = []
        self._generation = object()

    def inexpensive(self, text, limit):
        """Bound vocabulary, prefix and phrase work before running on Qt."""
        if len(text) > 24:
            return False
        phrase = text.casefold()
        words = phrase.split()
        if len(words) > 2 or len(self._starts.get(phrase[0], ())) > 1536:
            return False
        cost = 0
        literal = True
        for word in words:
            if not word.isalnum():
                return False  # Punctuation may require checking every document.
            bucket = self._bucket(word)
            cost += len(bucket)
            if len(word) >= 4 and word.isalpha():
                for anchor in ('^' + word[0], '^' + word[1], '?' + word[1]):
                    cost += len(self._tokens.get(anchor, ()))
            if cost > 96:
                return False
            if len(phrase) == 1:
                return sum(len(self._postings[t]) for t in bucket) < limit
            if not bucket:
                literal = False
        if len(words) == 1 or not literal or len(self.by_score) <= 2 * limit:
            return True
        # A dense phrase fills the list before ranked() needs a long scan.
        # This probe chooses a thread only; it never supplies or drops hits.
        top = islice(self.by_score, 2 * limit)
        return sum(row[3].contains(phrase) for row in top) >= limit

    def _matching(self, fragment, query):
        # Only literal *tokens* narrow monotonically. A typo or abbreviation
        # can start matching at any edit, even after a completely empty set.
        bucket = self._bucket(fragment)
        if query.previous is not None and query.previous[0] is self._generation:
            for prefix, tokens in query.previous[1].items():
                if len(tokens) < len(bucket) and fragment.startswith(prefix):
                    bucket = tokens
        matches = (token for token in query.checked(bucket) if fragment in token)
        if query.refinement is None:
            query.refinement = self._generation, {}
        cache = query.refinement[1]
        if len(bucket) <= 128 and len(fragment) <= 64 and len(cache) < 6:
            # Materialize before the consumer can stop at a full posting.
            cache[fragment] = tuple(matches)
            return cache[fragment]
        return matches

    def apply(self, changes):
        self._generation = object()
        for key, entry in changes.items():
            old = self.docs.get(key)
            if old is not None:
                self.by_score.pop(bisect_left(self.by_score, self.priority.pop(old)))
                if entry is None or entry[3] is not old:
                    self.remove(key)
            if entry is not None:
                doc = entry[3]
                if old is not doc:
                    self._add(doc)
                self.priority[doc] = entry
                insort(self.by_score, entry)

    def ranked(self, query, remaining):
        for rank, group in self.bands(query):
            query.check()
            if not group:
                continue
            phrase = rank == 2 and len(query.words) > 1
            if len(group) > remaining and len(group) * 8 >= len(self.by_score):
                # For broad queries, stop as soon as the strongest rows fill
                # the display. Don't verify a phrase against thousands more.
                rows = (row for row in query.checked(self.by_score) if row[3] in group)
            else:
                rows = sorted(map(self.priority.__getitem__, query.checked(group)))
            loose = []
            for row in rows:
                if phrase and not row[3].contains(query.text):
                    if len(loose) < remaining:
                        loose.append(row)
                    continue
                yield rank, row
                remaining -= 1
                if not remaining:
                    return
            for row in loose:
                yield 3, row
                remaining -= 1
                if not remaining:
                    return
