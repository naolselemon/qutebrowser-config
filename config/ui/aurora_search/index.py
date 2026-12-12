"""Incremental word postings for Aurora. No browser objects or disk access."""
from collections import defaultdict
from itertools import chain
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
    def __init__(self, text):
        self.text = text.strip().casefold()
        words = self.text.split()
        self.words = [(w, _fuzzy(w) if len(words) <= 6 else None) for w in words]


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

    def rank(self, term):
        if self.name == term or self.address == term or self.bare.removesuffix('/') == term:
            return 0
        if self.name.startswith(term) or self.bare.startswith(term) or self.address.startswith(term):
            return 1
        return 2 if self.contains(term) else 3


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
        doc = self.docs[key] = Document(key, title, url)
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

    def _literal(self, term):
        fragment = max(_WORD.findall(term), key=len, default='')
        if not fragment:
            return {doc for doc in self.docs.values() if doc.contains(term)}
        if len(fragment) == 1:
            tokens = self._tokens.get(fragment, ())
        else:
            tokens = min((self._tokens.get(fragment[i:i + 2], ())
                          for i in range(len(fragment) - 1)), key=len)
        hits = set()
        for token in tokens:
            if fragment in token:
                hits.update(self._postings[token])
        if fragment != term:  # Verify punctuation, URL syntax and escapes literally.
            hits = {doc for doc in hits if doc.contains(term)}
        return hits

    def bands(self, query):
        """Yield complete match tiers in order; consumers may stop at their cap."""
        if not query.text:
            yield 0, self.docs.values()
            return
        possible = None
        weak = set()
        for term, fuzzy in query.words:
            hits = self._literal(term)
            if fuzzy:
                candidates = set(self._tokens.get('^' + term[0], ()))
                candidates.update(self._tokens.get('^' + term[1], ()))
                candidates.update(self._tokens.get('?' + term[1], ()))
                similar = set()
                for token in candidates:
                    if term not in token and fuzzy(token):
                        similar.update(self._postings[token])
                similar.difference_update(hits)
                weak.update(similar)
                hits.update(similar)
            if possible is None:
                possible = hits
            else:
                possible.intersection_update(hits)
            if not possible:
                return
        weak.intersection_update(possible)
        possible.difference_update(weak)
        exact, prefix = set(), set()
        for doc in possible.intersection(self._starts.get(query.text[0], ())):
            rank = doc.rank(query.text)
            if rank == 0:
                exact.add(doc)
            elif rank == 1:
                prefix.add(doc)
        yield 0, exact
        yield 1, prefix
        possible.difference_update(exact, prefix)
        if len(query.words) > 1:
            phrase = {doc for doc in possible if doc.contains(query.text)}
            yield 2, phrase
            possible.difference_update(phrase)
            yield 3, possible
        else:
            yield 2, possible
        yield 4, weak

    def matches(self, query):
        for rank, group in self.bands(query):
            for doc in group:
                yield rank, doc
