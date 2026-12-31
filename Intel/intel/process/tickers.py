from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain, combinations
from typing import Literal

import ahocorasick
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.contracts import Item, Listing, MentionSource, RoundResult, TickerMention, utcnow
from intel.process import ticker_data
from intel.process.ticker_data import DESCRIPTORS, LEGAL_SUFFIXES
from intel.store import add_to_set, find, set_fields

log = logging.getLogger(__name__)

UNIVERSE_COLLECTION = 'ticker'
MIN_UNIVERSE = 500
MAX_PER_ROUND = 10_000
MAX_TEXT_CHARS = 200_000
MIN_ALIAS_LEN = 3
BARE_SYMBOL_MIN_LEN = 3
SHOUT_UPPER_RATIO = 0.6
SHOUT_MIN_WORDS = 4
ACRONYM_MAX_LEN = 4
ZH_CUE_WINDOW = 6
TRUNCATED_NAME_LEN = 31

_CONNECTORS = frozenset({'and', 'of', '&', 'the', 'for', 'de'})


def _token_key(token: str) -> str:
    return token.lower().rstrip('.,')


def _strip_forms(tokens: list[str], strippable: frozenset[str]) -> list[str]:
    forms = []
    while tokens:
        if _token_key(tokens[-1]) not in _CONNECTORS:
            forms.append(' '.join(tokens))
        if _token_key(tokens[-1]) not in strippable:
            break
        tokens = tokens[:-1]
    return forms


def _name_tokens(raw: str) -> list[str]:
    name, cut = raw, False
    for sep in (r'\s+-(\s|$)', r','):
        parts = re.split(sep, name, maxsplit=1)
        if len(parts) > 1:
            name, cut = parts[0], True
    tokens = name.split()
    truncated = len(raw) >= TRUNCATED_NAME_LEN and not raw[-1].isspace() and not cut
    if truncated and len(tokens) > 1:
        tokens = tokens[:-1]
    tokens = re.sub(r'\([^)]*\)?', ' ', ' '.join(tokens)).split()
    return tokens[1:] if tokens and tokens[0].lower() == 'the' else tokens


def _is_named(name: str) -> bool:
    return any(c.isalpha() for c in name) and name.strip().upper() != 'N/A'


def name_forms(raw: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    base = _strip_forms(_name_tokens(raw), frozenset(LEGAL_SUFFIXES)) if _is_named(raw) else []
    if not base:
        return (), ()
    short = _strip_forms(base[-1].split(), frozenset(DESCRIPTORS) | _CONNECTORS)[1:]
    keep = [f for f in base + short if len(f) >= MIN_ALIAS_LEN]
    return tuple(f for f in keep if f in base), tuple(f for f in keep if f not in base)


_CONTRACT_SYMBOL = re.compile(r'[A-Z][A-Z0-9.\-]{0,6}')
_CASHTAG = re.compile(r'(?<![A-Za-z0-9_$])\$([A-Za-z][A-Za-z0-9]{0,5}(?:[.\-][A-Za-z]{1,2})?)'
                      r'(?![A-Za-z0-9_])')
_ASCII_TOKEN = re.compile(r'[A-Za-z0-9_]+')
_LETTERS_ONLY_WORD = re.compile(r'(?<![A-Za-z0-9])[A-Za-z]{2,}(?![A-Za-z0-9])')
_LETTERS = re.compile(r'[^\W\d_]+')
_CRYPTO = re.compile(
    r'(?<![A-Za-z0-9])\$(?:' + '|'.join(sorted(ticker_data.CRYPTO_TAGS)) + r')(?![A-Za-z0-9])'
    r'|(?i:(?<![A-Za-z0-9])(?:' + '|'.join(re.escape(w) for w in sorted(ticker_data.CRYPTO_WORDS))
    + r')(?![A-Za-z0-9]))')
_CODE = re.compile(r'\$\{|\$\((?![\d.])|\becho \$|\bexport \w+=|\bconst \w+ ?=')
_OTHER_EXCHANGE = re.compile(
    r'(?:[.:](?:' + '|'.join(sorted(ticker_data.OTHER_EXCHANGES)) + r')'
    r'|:(?:' + '|'.join(sorted(ticker_data.OTHER_COUNTRIES)) + r'))(?![A-Za-z0-9_])')
_FOLD = {'\u2019': "'", '\u2018': "'", '\u02bc': "'"}


def _fold(text: str) -> str:
    out = []
    for c in text:
        low = c.lower()
        out.append(low if len(low) == 1 else c)
    return ''.join(out)


def _normalize(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    pos: list[int] = []
    for i, c in enumerate(text):
        if c.isspace():
            if chars and chars[-1] == ' ':
                continue
            parts = ' '
        else:
            parts = _FOLD.get(c) or unicodedata.normalize('NFKC', c)
        for p in parts:
            chars.append(p)
            pos.append(i)
    pos.append(len(text))
    return ''.join(chars), pos


def _normalized(text: str) -> str:
    return _normalize(text)[0]


def _alias_key(form: str) -> str:
    return _fold(_normalized(form))


def _is_word_char(c: str) -> bool:
    return c == '_' or (c.isalnum() and ord(c) < 0x2E80)


def _is_acronym(form: str) -> bool:
    letters = [c for c in form if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters) and len(letters) <= ACRONYM_MAX_LEN


def _case_ok(span: str, form: str) -> bool:
    if span == form:
        return True
    if _is_acronym(form):
        return False
    for m in _LETTERS.finditer(form):
        word, seen = m.group(), span[m.start():m.end()]
        caseless_script = word[0].lower() == word[0].upper()
        if word.lower() in _CONNECTORS or caseless_script:
            continue
        if not seen[0].isupper() and not (word[0].islower() and seen == word):
            return False
    return True


_SHARE_CLASSES = frozenset({'A', 'B', 'C'})
_US_LISTINGS = frozenset({'US', 'N', 'O', 'OQ'})
_WARRANTS = frozenset({'WS'})
_PREFERRED_SERIES = re.compile(r'-P[A-Z]', re.IGNORECASE)


def _us_root(token: str) -> str | None:
    root, qualifier = re.split(r'[.\-]', token, maxsplit=1)
    next_sentence = qualifier == 'I' or (len(qualifier) == 2 and qualifier.istitle())
    of_the_company = qualifier.upper() in _SHARE_CLASSES | _US_LISTINGS | _WARRANTS
    return root if next_sentence or of_the_company or _PREFERRED_SERIES.search(token) else None


def _is_nasdaq_warrant_right_or_unit(symbol: str) -> bool:
    return len(symbol) == 5 and symbol[-1] in 'WRU'


def _one_company(symbols: Iterable[str]) -> bool:
    return len({re.split(r'[.\-]', s)[0] for s in symbols}) == 1


@dataclass(frozen=True)
class Match:
    symbol: str | None
    kind: Literal['cashtag', 'symbol', 'name', 'block', 'weak']
    start: int
    end: int


_CLASS_LETTERS = 'ABCKL'
_KIND_RANK = {'block': -1, 'cashtag': 0, 'symbol': 1, 'name': 2, 'weak': 2}
_SOURCE = {'cashtag': MentionSource.CASHTAG, 'symbol': MentionSource.SYMBOL,
           'name': MentionSource.NAME}


def _undotted(symbol: str) -> str:
    return symbol.replace('.', '').replace('-', '')


def _class_variants(a: str, b: str) -> bool:
    a, b = _undotted(a), _undotted(b)
    short, long_ = sorted((a, b), key=len)
    if len(long_) == len(short) + 1 and long_.startswith(short):
        return long_[-1] in _CLASS_LETTERS
    return (len(a) == len(b) and a[:-1] == b[:-1]
            and a[-1] in _CLASS_LETTERS and b[-1] in _CLASS_LETTERS)


def _rows(source: Database | Iterable[Mapping]) -> list[tuple[str, str]]:
    if isinstance(source, Database):
        source = source[UNIVERSE_COLLECTION].find({}, {'_id': 0, 'ticker': 1, 'name': 1})
    rows = set()
    for row in source:
        symbol = str(row.get('ticker') or '').strip().upper()
        if _CONTRACT_SYMBOL.fullmatch(symbol):
            rows.add((symbol, str(row.get('name') or '').strip()))
    return sorted(rows)


def _symbols_of_one_company(rows: list[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    listed = {symbol for symbol, _ in rows}
    bare = {_undotted(s): s for s in sorted(listed) if re.search(r'[.\-]', s)}
    by_company: dict[str, list[str]] = defaultdict(list)
    for symbol, name in rows:
        if '-' in symbol and symbol.replace('-', '.') in listed:
            yield symbol, symbol.replace('-', '.')
        if symbol in bare and (not name or name.upper() == 'N/A'):
            yield symbol, bare[symbol]
        forms = () if _is_nasdaq_warrant_right_or_unit(symbol) else name_forms(name)[0]
        if forms:
            by_company[_alias_key(forms[-1])].append(symbol)
    for symbols in by_company.values():
        yield from (pair for pair in combinations(symbols, 2) if _class_variants(*pair))


def _primary(symbols: set[str]) -> str:
    return min(symbols & ticker_data.PREFERRED or symbols, key=lambda s: (len(s), s))


def _canonical_symbols(rows: list[tuple[str, str]]) -> dict[str, str]:
    group_of = {symbol: {symbol} for symbol, _ in rows}
    for a, b in _symbols_of_one_company(rows):
        merged = group_of[a] | group_of[b]
        group_of.update(dict.fromkeys(merged, merged))
    return {symbol: _primary({m for m in group if '-' not in m or m.replace('-', '.') not in group} or group)
            for symbol, group in group_of.items()}


def _forms_by_key(rows: list[tuple[str, str]], canon: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """For every folded spelling of a company name the symbols it can mean, each with the spelling as written."""
    companies: dict[str, set[str]] = defaultdict(set)
    for symbol, name in rows:
        if name and not _is_nasdaq_warrant_right_or_unit(symbol):
            companies[name].add(canon[symbol])
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for name, symbols in companies.items():
        for form in chain(*name_forms(name)):
            for variant in map(_normalized, (form, form.replace("'", ''))):
                out[_fold(variant)].setdefault(_primary(symbols), variant)
    return out


def _at_word_borders(text: str, start: int, end: int) -> bool:
    return not (start > 0 and _is_word_char(text[start]) and _is_word_char(text[start - 1])
                or end < len(text) and _is_word_char(text[end - 1]) and _is_word_char(text[end]))


class Linker:
    def __init__(self, rows: list[tuple[str, str]], listings: Iterable[Listing] = ()):
        self._canon = _canonical_symbols(rows)
        self.symbols = frozenset(self._canon.values())
        self.company_of = {symbol: name for symbol, name in rows if symbol in self.symbols and _is_named(name)}
        self._add_listings([listing for listing in listings if listing.symbol not in self._canon
                            and listing.symbol not in ticker_data.CODES_MOSTLY_NOT_THE_LISTING])
        self._aliases = self._build_aliases(rows)
        entries: dict[str, tuple[str, str | None]] = dict(self._aliases)
        for phrase in ticker_data.BLOCK_PHRASES:
            entries[_alias_key(phrase)] = (_normalized(phrase), None)
        self._automaton = ahocorasick.Automaton()
        for key, value in entries.items():
            self._automaton.add_word(key, value)
        if entries:
            self._automaton.make_automaton()

    def _add_listings(self, listings: list[Listing]) -> None:
        with_a_written_name = {*ticker_data.ALIASES.values(), *ticker_data.ZH_NAMES.values()}
        self._bare = self._canon.keys() | {listing.symbol for listing in listings} & with_a_written_name
        self.funds = frozenset(listing.symbol for listing in listings if listing.etf)
        self.company_of |= {listing.symbol: listing.name for listing in listings}
        self._canon |= {listing.symbol: listing.symbol for listing in listings}

    def _build_aliases(self, rows: list[tuple[str, str]]) -> dict[str, tuple[str, str]]:
        aliases = {}
        for key, by_symbol in _forms_by_key(rows, self._canon).items():
            if key in ticker_data.NAME_STOPLIST or not _one_company(by_symbol):
                continue
            symbol, some_form = _primary(set(by_symbol)), next(iter(by_symbol.values()))
            if not (_is_acronym(some_form) and some_form.upper() in ticker_data.SYMBOL_STOPLIST):
                aliases[key] = (by_symbol[symbol], symbol)
        for form, symbol in chain(ticker_data.ALIASES.items(), ticker_data.ZH_NAMES.items()):
            canonical = self.canonical(symbol)
            if canonical:
                aliases[_alias_key(form)] = (_normalized(form), canonical)
        return aliases

    def canonical(self, symbol: str) -> str | None:
        sym = symbol.strip().lstrip('$').upper()
        for candidate in (sym, sym.replace('-', '.'), sym.replace('.', '-')):
            if candidate in self._canon:
                return self._canon[candidate]
        return None

    def lookup_name(self, name: str) -> str | None:
        name = name.strip()
        base, short = name_forms(name)
        for candidate in (name, *base, *short):
            hit = self._aliases.get(_alias_key(candidate))
            if hit:
                return hit[1]
        return None

    def find(self, text: str) -> list[Match]:
        norm, pos = _normalize(text[:MAX_TEXT_CHARS])
        shouting = self._shouting(norm)
        candidates = (self._cashtags(norm) + self._bare_symbols(norm, shouting)
                      + self._names(norm, shouting))
        crypto_text = _CRYPTO.search(norm)
        if crypto_text:
            candidates = [m for m in candidates if m.kind not in ('cashtag', 'symbol')
                          or m.symbol not in ticker_data.CRYPTO_COLLISIONS]
        candidates.sort(key=lambda m: (m.start, m.start - m.end, _KIND_RANK[m.kind]))
        out, end = [], 0
        for m in candidates:
            if m.start >= end:
                if m.kind != 'block':
                    out.append(Match(m.symbol, m.kind, pos[m.start], pos[m.end]))
                end = m.end
        another_company_mentioned = any(m.kind != 'weak' for m in out)
        return [Match(m.symbol, 'name', m.start, m.end) if m.kind == 'weak' else m
                for m in out if another_company_mentioned or m.kind != 'weak']

    def link(self, text: str) -> list[TickerMention]:
        strongest_kind_by_symbol: dict[str, str] = {}
        for m in self.find(text):
            current = strongest_kind_by_symbol.get(m.symbol, 'name')
            if _KIND_RANK[m.kind] < _KIND_RANK[current] or m.symbol not in strongest_kind_by_symbol:
                strongest_kind_by_symbol[m.symbol] = m.kind
        return [TickerMention(symbol=s, source=_SOURCE[kind]) for s, kind in strongest_kind_by_symbol.items()]

    def guessed(self, text: str) -> set[str]:
        """The symbols known only from a bare word or the code of a future, which can mean something else."""
        kinds: dict[str, set[str]] = defaultdict(set)
        for m in self.find(text):
            kinds[m.symbol].add(m.kind)
        return {symbol for symbol, known_from in kinds.items()
                if known_from == {'symbol'} or symbol in ticker_data.FUTURES and 'name' not in known_from}

    def _cashtags(self, text: str) -> list[Match]:
        if _CODE.search(text):
            return []
        out = []
        for m in _CASHTAG.finditer(text):
            token = m.group(1)
            looks_like_a_variable = len(token) <= 2 and not token.isupper()
            if looks_like_a_variable:
                continue
            before = text[m.start() - 1] if m.start() else ''
            after = text[m.end()] if m.end() < len(text) else ''
            in_shell_or_code = before == '=' or after in ('/', '=', '(', '{', '[')
            if in_shell_or_code:
                continue
            other_exchange = _OTHER_EXCHANGE.match(text, m.end())
            if other_exchange:
                out.append(Match(None, 'block', m.start(), other_exchange.end()))
                continue
            symbol = self.canonical(token)
            if symbol is None and re.search(r'[.\-]', token):
                root = _us_root(token)
                if root is None:
                    out.append(Match(None, 'block', m.start(), m.end(1)))
                    continue
                token, symbol = root, self.canonical(root)
            if symbol:
                out.append(Match(symbol, 'cashtag', m.start(), m.start(1) + len(token)))
        return out

    def _bare_ok(self, token: str) -> bool:
        return (len(token) >= BARE_SYMBOL_MIN_LEN and token.isupper() and token in self._bare
                and token not in ticker_data.SYMBOL_STOPLIST)

    def _shouting(self, text: str) -> bool:
        words = _LETTERS_ONLY_WORD.findall(text)
        if len(words) < SHOUT_MIN_WORDS:
            return False
        caps = sum(1 for w in words if w.isupper() and not self._bare_ok(w))
        return caps / len(words) > SHOUT_UPPER_RATIO

    def _bare_symbols(self, text: str, shouting: bool) -> list[Match]:
        if shouting:
            return []
        out = []
        for m in _ASCII_TOKEN.finditer(text):
            token = m.group()
            if self._bare_ok(token) and (m.start() == 0 or text[m.start() - 1] not in '$@'):
                out.append(Match(self._canon[token], 'symbol', m.start(), m.end()))
        return out

    def _stock_context(self, text: str, start: int, end: int, symbol: str) -> bool:
        w = ZH_CUE_WINDOW
        near = text[max(0, start - w):start] + ' ' + text[end:end + w]
        if any(cue in near for cue in ticker_data.ZH_STOCK_CUES):
            return True
        return re.search(rf'(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])', text) is not None

    def _names(self, text: str, shouting: bool) -> list[Match]:
        if not len(self._automaton):
            return []
        out = []
        for last, (form, symbol) in self._automaton.iter(_fold(text)):
            start, end = last + 1 - len(form), last + 1
            if not _at_word_borders(text, start, end):
                continue
            span = text[start:end]
            if symbol is None:
                out.append(Match(None, 'block', start, end))
                continue
            if shouting and (span != form or _is_acronym(form)):
                continue
            if form in ticker_data.ZH_GUARDED and not self._stock_context(text, start, end, symbol):
                out.append(Match(symbol, 'weak', start, end))
            elif _case_ok(span, form):
                out.append(Match(symbol, 'name', start, end))
        return out


def company_names(db: Database, symbols: Sequence[str]) -> dict[str, str]:
    listed = {listing.symbol: listing.name for listing in find(db, Listing, {'symbol': {'$in': [*symbols]}})}
    known = _rows(db[UNIVERSE_COLLECTION].find({'ticker': {'$in': [*symbols]}}))
    return listed | {symbol: name for symbol, name in known if _is_named(name)}


def build_dictionary(source: Database | Iterable[Mapping], listings: Iterable[Listing] = ()) -> Linker:
    return Linker(_rows(source), find(source, Listing, {}) if isinstance(source, Database) else listings)


def words_of(item: Item) -> str:
    return f'{item.title}\n{item.text}'


def link_items(db: Database, linker: Linker) -> RoundResult:
    """An item whose text breaks the linker is stamped anyway: it would break it in every round."""
    result = RoundResult()
    if len(linker.symbols) < MIN_UNIVERSE:
        result.fail(f'ticker universe has {len(linker.symbols)} symbols (< {MIN_UNIVERSE}); nothing linked')
        return result
    for item in find(db, Item, {'linked_at': None}, limit=MAX_PER_ROUND):
        key, mentions = {'item_id': item.item_id}, []
        try:
            mentions = linker.link(words_of(item))
            result.saved += 1
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('linking %s failed', item.item_id)
            result.fail(f'{item.item_id}: link: {type(exc).__name__}; stamped unlinked')
        if mentions:
            add_to_set(db, Item, key, tickers=[m.symbol for m in mentions])
        set_fields(db, Item, key, linked_at=utcnow())
    return result
