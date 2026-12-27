"""Ticker linker (WP2.2): find the US tickers an item mentions and record them on the item.

Mentions come from cashtags (``$TSLA``), bare upper-case symbols when unambiguous (``NVDA``), and
company names: English names from the ``ticker`` collection (legal suffixes stripped), curated aliases
and a seeded Chinese table. Every symbol is validated against the universe. Decisions and their reasons
are in ``docs/superpowers/plans/2026-12-13-intel-wp2.2.md``; curated lists in ``ticker_data``.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

import ahocorasick
from celery.exceptions import SoftTimeLimitExceeded
from pymongo.collection import Collection
from pymongo.database import Database

from intel.config import load_settings
from intel.config.defaults import DEFAULTS, IntelSettings, TickerCfg
from intel.contracts import Item, MentionSource, RoundResult, TickerMention, utcnow
from intel.store import add_to_set, find, set_fields
from intel.process import ticker_data

_CONNECTORS = frozenset({'and', 'of', '&', 'the', 'for', 'de'})


def _token_key(token: str) -> str:
    return token.lower().rstrip('.,')


def _strip_forms(tokens: list[str], strippable: frozenset[str]) -> list[str]:
    """Every stage of dropping trailing ``strippable`` tokens, longest first; no stage ends in a
    connector word."""
    forms = []
    while tokens:
        if _token_key(tokens[-1]) not in _CONNECTORS:
            forms.append(' '.join(tokens))
        if _token_key(tokens[-1]) not in strippable:
            break
        tokens = tokens[:-1]
    return forms


def name_forms(raw: str | None, cfg: TickerCfg) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Aliases of one company name: (forms with legal suffixes stripped stage by stage, shorter
    forms with trailing descriptors such as ``Technologies`` also stripped). Longest first."""
    if not raw or not any(c.isalpha() for c in raw) or raw.strip().upper() == 'N/A':
        return (), ()
    name = raw
    cut = False
    for sep in (r'\s+-(\s|$)', r','):
        parts = re.split(sep, name, maxsplit=1)
        if len(parts) > 1:
            name, cut = parts[0], True
    tokens = name.split()
    truncated = len(raw) >= cfg.truncated_name_len and not raw[-1].isspace() and not cut
    if truncated and len(tokens) > 1:
        tokens = tokens[:-1]
    tokens = re.sub(r'\([^)]*\)?', ' ', ' '.join(tokens)).split()
    if tokens and tokens[0].lower() == 'the':
        tokens = tokens[1:]
    base = _strip_forms(tokens, frozenset(cfg.legal_suffixes))
    if not base:
        return (), ()
    stripped = frozenset(cfg.descriptors) | _CONNECTORS
    short = _strip_forms(base[-1].split(), stripped)[1:]
    keep = [f for f in base + short if len(f) >= cfg.min_alias_len]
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
    """Lower-case without changing the length (positions stay valid). Applied to normalised text."""
    out = []
    for c in text:
        low = c.lower()
        out.append(low if len(low) == 1 else c)
    return ''.join(out)


def _normalize(text: str) -> tuple[str, list[int]]:
    """NFKC (full-width letters, ligatures), curly apostrophes to ``'``, every run of whitespace to one
    space. Returns the text and, for each of its characters plus the end, the original position."""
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


def _alias_key(form: str) -> str:
    return _fold(_normalize(form)[0])


def _is_word_char(c: str) -> bool:
    """Latin letters, digits and ``_``. CJK characters are not: no spaces separate them from names."""
    return c == '_' or (c.isalnum() and ord(c) < 0x2E80)


def _is_acronym(form: str, acronym_max_len: int) -> bool:
    letters = [c for c in form if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters) and len(letters) <= acronym_max_len


def _case_ok(span: str, form: str, acronym_max_len: int) -> bool:
    """A name match must look like a name: each word capitalised where the alias word is. A short
    acronym matches only in its exact spelling."""
    if span == form:
        return True
    if _is_acronym(form, acronym_max_len):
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
    """The symbol before the qualifier of a cashtag that is not listed as written, when it still means the US
    company: a share class (``GEF.A``), warrants (``GME.WS``) or a preferred series (``BAC-PL``), a US listing
    (``AAPL.US``, ``AAPL.O``), or the next sentence run on (``AAPL.It``, ``AMD.I think``). None for another
    exchange's listing (``SHOP.TO``, ``SAP.DE``)."""
    root, qualifier = re.split(r'[.\-]', token, maxsplit=1)
    next_sentence = qualifier == 'I' or (len(qualifier) == 2 and qualifier.istitle())
    of_the_company = qualifier.upper() in _SHARE_CLASSES | _US_LISTINGS | _WARRANTS
    return root if next_sentence or of_the_company or _PREFERRED_SERIES.search(token) else None


def _is_nasdaq_warrant_right_or_unit(symbol: str) -> bool:
    """Nasdaq's fifth letter W/R/U marks warrants, rights and units: they carry the company's name
    but are not a share class."""
    return len(symbol) == 5 and symbol[-1] in 'WRU'


def _one_company(symbols: Iterable[str]) -> bool:
    """Symbols that share their root before ``.``/``-`` (GEF and GEF.B) are one company."""
    return len({re.split(r'[.\-]', s)[0] for s in symbols}) == 1


@dataclass(frozen=True)
class Match:
    """A hit in normalised text, ``end`` exclusive. Kinds ``block`` and ``weak`` are internal only;
    ``symbol`` is None only for block hits."""
    symbol: str | None
    kind: Literal['cashtag', 'symbol', 'name', 'block', 'weak']
    start: int
    end: int


_CLASS_LETTERS = 'ABCKL'
_KIND_RANK = {'block': -1, 'cashtag': 0, 'symbol': 1, 'name': 2, 'weak': 2}
_SOURCE = {'cashtag': MentionSource.CASHTAG, 'symbol': MentionSource.SYMBOL,
           'name': MentionSource.NAME}


def _class_variants(a: str, b: str) -> bool:
    """GOOG/GOOGL, FOX/FOXA, LEN/LEN.B (one adds a class letter) or FWONA/FWONK (class letters
    differ); not MPT/MPW or CCC/CCCS."""
    a, b = (x.replace('.', '').replace('-', '') for x in (a, b))
    short, long_ = sorted((a, b), key=len)
    if len(long_) == len(short) + 1 and long_.startswith(short):
        return long_[-1] in _CLASS_LETTERS
    return (len(a) == len(b) and a[:-1] == b[:-1]
            and a[-1] in _CLASS_LETTERS and b[-1] in _CLASS_LETTERS)


def _rows(source: Database | Collection | Iterable[Mapping], cfg: TickerCfg) -> list[tuple[str, str]]:
    if isinstance(source, Database):
        source = source[cfg.universe_collection]
    if isinstance(source, Collection):
        source = source.find({}, {'_id': 0, 'ticker': 1, 'name': 1})
    rows = set()
    for row in source:
        symbol = str(row.get('ticker') or '').strip().upper()
        if _CONTRACT_SYMBOL.fullmatch(symbol):
            rows.add((symbol, str(row.get('name') or '').strip()))
    return sorted(rows)


def _data_digest() -> str:
    data = [sorted(ticker_data.NAME_STOPLIST), sorted(ticker_data.SYMBOL_STOPLIST),
            sorted(ticker_data.ALIASES.items()), sorted(ticker_data.PREFERRED),
            sorted(ticker_data.ZH_NAMES.items()), sorted(ticker_data.BLOCK_PHRASES),
            sorted(ticker_data.ZH_GUARDED), ticker_data.ZH_STOCK_CUES,
            sorted(ticker_data.CRYPTO_COLLISIONS), sorted(ticker_data.CRYPTO_TAGS),
            sorted(ticker_data.CRYPTO_WORDS)]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


class Linker:
    """An immutable snapshot of the ticker dictionary. Build with ``build_dictionary``."""

    def __init__(self, rows: list[tuple[str, str]], cfg: TickerCfg, universe_hash: str):
        self.cfg = cfg
        self.universe_hash = universe_hash
        self._canon = self._share_classes(rows)
        self.symbols = frozenset(self._canon.values())
        self._aliases = self._build_aliases(rows)
        entries: dict[str, tuple[str, str | None]] = dict(self._aliases)
        for phrase in ticker_data.BLOCK_PHRASES:
            entries[_alias_key(phrase)] = (_normalize(phrase)[0], None)
        self._automaton = ahocorasick.Automaton()
        for key, value in entries.items():
            self._automaton.add_word(key, value)
        if entries:
            self._automaton.make_automaton()

    def _share_classes(self, rows: list[tuple[str, str]]) -> dict[str, str]:
        """Every listed symbol -> the symbol reported for its company. One listing written two ways
        (BRK-B, BRK.B, name-less BRKB) and share classes of one company (GOOG/GOOGL, FOX/FOXA,
        LEN/LEN.B, FWONA/FWONK) fold to one primary. Renamed tickers do not fold."""
        listed = {symbol for symbol, _ in rows}
        parent = {s: s for s in listed}

        def root(s: str) -> str:
            while parent[s] != s:
                s = parent[s]
            return s

        def union(a: str, b: str) -> None:
            parent[root(a)] = root(b)

        bare = {s.replace('.', '').replace('-', ''): s for s in sorted(listed) if re.search(r'[.\-]', s)}
        by_company: dict[str, list[str]] = {}
        for symbol, name in rows:
            if '-' in symbol and symbol.replace('-', '.') in listed:
                union(symbol, symbol.replace('-', '.'))
            if (not name or name.upper() == 'N/A') and symbol in bare:
                union(symbol, bare[symbol])
            if _is_nasdaq_warrant_right_or_unit(symbol):
                continue
            forms = name_forms(name, self.cfg)[0]
            if forms:
                by_company.setdefault(_alias_key(forms[-1]), []).append(symbol)
        for symbols in by_company.values():
            for a in symbols:
                for b in symbols:
                    if a < b and _class_variants(a, b):
                        union(a, b)
        groups: dict[str, set[str]] = {}
        for s in listed:
            groups.setdefault(root(s), set()).add(s)
        canon = {}
        for members in groups.values():
            dotted = {m for m in members if not ('-' in m and m.replace('-', '.') in listed)}
            primary = self._primary(dotted or members)
            canon.update(dict.fromkeys(members, primary))
        return canon

    def _primary(self, symbols: set[str]) -> str:
        preferred = symbols & ticker_data.PREFERRED
        return min(preferred or symbols, key=lambda s: (len(s), s))

    def _build_aliases(self, rows: list[tuple[str, str]]) -> dict[str, tuple[str, str]]:
        """Alias key -> (form, symbol). A derived alias two companies share is ambiguous and
        dropped; curated aliases override derived ones and are never stoplisted."""
        companies: dict[str, set[str]] = {}
        for symbol, name in rows:
            if name and not _is_nasdaq_warrant_right_or_unit(symbol):
                companies.setdefault(name, set()).add(self._canon[symbol])
        form_by_symbol_by_folded_alias: dict[str, dict[str, str]] = {}
        for name, symbols in companies.items():
            primary = self._primary(symbols)
            for form in (f for forms in name_forms(name, self.cfg) for f in forms):
                for variant in (form, form.replace("'", '')):
                    variant = _normalize(variant)[0]
                    form_by_symbol_by_folded_alias.setdefault(_fold(variant), {}).setdefault(primary, variant)
        aliases = {}
        self._stoplisted_unambiguous: dict[str, tuple[str, str]] = {}
        for key, by_symbol in form_by_symbol_by_folded_alias.items():
            if key in ticker_data.NAME_STOPLIST:
                if _one_company(by_symbol):
                    symbol = self._primary(set(by_symbol))
                    self._stoplisted_unambiguous[key] = (by_symbol[symbol], symbol)
                continue
            some_form = next(iter(by_symbol.values()))
            stoplisted_acronym = (_is_acronym(some_form, self.cfg.acronym_max_len)
                                  and some_form.upper() in ticker_data.SYMBOL_STOPLIST)
            if stoplisted_acronym:
                continue
            if _one_company(by_symbol):
                symbol = self._primary(set(by_symbol))
                aliases[key] = (by_symbol[symbol], symbol)
        self._curated = set()
        self._curated_not_in_universe: list[tuple[str, str]] = []
        for table in (ticker_data.ALIASES, ticker_data.ZH_NAMES):
            for form, symbol in table.items():
                canonical = self.canonical(symbol)
                if canonical:
                    aliases[_alias_key(form)] = (_normalize(form)[0], canonical)
                    self._curated.add(_alias_key(form))
                else:
                    self._curated_not_in_universe.append((form, symbol))
        return aliases

    def canonical(self, symbol: str) -> str | None:
        """The listed form of ``symbol`` (``$brk-b`` -> ``BRK.B``), or None if not listed."""
        sym = symbol.strip().lstrip('$').upper()
        for candidate in (sym, sym.replace('-', '.'), sym.replace('.', '-')):
            if candidate in self._canon:
                return self._canon[candidate]
        return None

    def lookup_name(self, name: str, ignore_stoplist: bool = False) -> str | None:
        """The symbol of a company name or alias (any case, Chinese included), or None. Tries the
        name as given and every form ``name_forms`` derives from it (``Tesla, Inc.`` -> ``Tesla``).
        ``ignore_stoplist``: also accept stoplisted names (``Target``) — for names an LLM has
        already judged to be the company (WP2.3)."""
        name = name.strip()
        base, short = name_forms(name, self.cfg)
        for candidate in (name, *base, *short):
            key = _alias_key(candidate)
            hit = self._aliases.get(key) or (
                self._stoplisted_unambiguous.get(key) if ignore_stoplist else None)
            if hit:
                return hit[1]
        return None

    def find(self, text: str) -> list[Match]:
        """Every non-overlapping mention in ``text``, in order of position. A guarded Chinese name
        without a stock cue (a ``weak`` hit) counts only beside another company mention."""
        norm, pos = _normalize(text[:self.cfg.max_text_chars])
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
        """One mention per symbol, in order of first appearance; the strongest source wins
        (cashtag, then bare symbol, then name)."""
        strongest_kind_by_symbol: dict[str, str] = {}
        for m in self.find(text):
            current = strongest_kind_by_symbol.get(m.symbol, 'name')
            if _KIND_RANK[m.kind] < _KIND_RANK[current] or m.symbol not in strongest_kind_by_symbol:
                strongest_kind_by_symbol[m.symbol] = m.kind
        return [TickerMention(symbol=s, source=_SOURCE[kind]) for s, kind in strongest_kind_by_symbol.items()]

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
        """An upper-case token that may stand for its listed symbol without a ``$``."""
        return (len(token) >= self.cfg.bare_symbol_min_len and token[0].isalpha()
                and token.isupper() and token in self._canon
                and token not in ticker_data.SYMBOL_STOPLIST)

    def _shouting(self, text: str) -> bool:
        words = _LETTERS_ONLY_WORD.findall(text)
        if len(words) < self.cfg.shout_min_words:
            return False
        caps = sum(1 for w in words if w.isupper() and not self._bare_ok(w))
        return caps / len(words) > self.cfg.shout_upper_ratio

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
        """A stock cue near ``text[start:end]``, or ``symbol`` written anywhere in the text."""
        w = self.cfg.zh_cue_window
        near = text[max(0, start - w):start] + ' ' + text[end:end + w]
        if any(cue in near for cue in ticker_data.ZH_STOCK_CUES):
            return True
        return re.search(rf'(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])', text) is not None

    def _names(self, text: str, shouting: bool) -> list[Match]:
        """Alias hits. In shouting text case says nothing: only exact, non-acronym spellings
        (Chinese names, NVIDIA) count; acronyms are treated like bare symbols."""
        if not len(self._automaton):
            return []
        out = []
        for last, (form, symbol) in self._automaton.iter(_fold(text)):
            start, end = last + 1 - len(form), last + 1
            if _is_word_char(form[0]) and start > 0 and _is_word_char(text[start - 1]):
                continue
            if _is_word_char(form[-1]) and end < len(text) and _is_word_char(text[end]):
                continue
            span = text[start:end]
            if symbol is None:
                out.append(Match(None, 'block', start, end))
                continue
            if shouting and (span != form or _is_acronym(form, self.cfg.acronym_max_len)):
                continue
            if form in ticker_data.ZH_GUARDED and not self._stock_context(text, start, end, symbol):
                out.append(Match(symbol, 'weak', start, end))
            elif _case_ok(span, form, self.cfg.acronym_max_len):
                out.append(Match(symbol, 'name', start, end))
        return out


_cache: dict[str, Linker] = {}


def build_dictionary(source: Database | Collection | Iterable[Mapping],
                     cfg: TickerCfg | None = None) -> Linker:
    """The dictionary snapshot for a ticker universe (a database, its ticker collection, or rows with
    ``ticker`` and ``name``). Cached by a hash of the rows, the curated data and the config, so calling
    it every round rebuilds only when the universe changes."""
    cfg = cfg or DEFAULTS.tickers
    rows = _rows(source, cfg)
    digest = hashlib.sha256(json.dumps([rows, cfg.model_dump(mode='json'), _data_digest()],
                                       ensure_ascii=False).encode()).hexdigest()
    linker = _cache.get(digest)
    if linker is None:
        linker = Linker(rows, cfg, digest)
        _cache.clear()
        _cache[digest] = linker
    return linker


def audit(linker: Linker, words: set[str], acronyms: set[str] = frozenset()) -> dict[str, list]:
    """Candidates to review after the universe changes (``words``: lower-case dictionary words;
    ``acronyms``: upper-case acronyms common in market text):
    ``single_word_names`` derived one-word aliases that are dictionary words and not stoplisted;
    ``multi_word_names`` derived aliases made only of dictionary words (generic phrases);
    ``bare_symbols`` symbols that would match without ``$`` and are words or acronyms;
    ``curated_missing`` curated aliases dropped because their symbol is not in the universe."""
    return {
        'single_word_names': sorted(
            (form, symbol) for key, (form, symbol) in linker._aliases.items()
            if ' ' not in key and key in words and key not in linker._curated),
        'multi_word_names': sorted(
            (form, symbol) for key, (form, symbol) in linker._aliases.items()
            if ' ' in key and key not in linker._curated
            and all(w in words or w in _CONNECTORS for w in re.findall(r"[a-z][a-z']*", key))),
        'bare_symbols': sorted(s for s in linker._canon if linker._bare_ok(s)
                               and (s.lower() in words or s in acronyms)),
        'curated_missing': sorted(linker._curated_not_in_universe),
    }


@dataclass
class LinkResult(RoundResult):
    """A linking round; ``mentions`` maps each linked item to its mentions (cashtag or name)."""
    mentions: dict[str, list[TickerMention]] = field(default_factory=dict)


def link_items(db: Database, settings: IntelSettings | None = None,
               linker: Linker | None = None) -> LinkResult:
    """Link items whose ``linked_at`` is null: add found symbols to ``Item.tickers`` (existing ones
    kept) and stamp ``linked_at``. The universe is read from ``db`` unless ``linker`` is given.

    Linking is deterministic: a text that fails fails every round, so its item is stamped anyway and
    one poison item cannot fail every run (the error is in this round's result). A write failure is
    transient: ``linked_at`` stays null so the next run retries."""
    cfg = (settings or load_settings(db)).tickers
    result = LinkResult()
    linker = linker or build_dictionary(db, cfg)
    if len(linker.symbols) < cfg.min_universe:
        result.fail(f'ticker universe has {len(linker.symbols)} symbols (< {cfg.min_universe}); '
                    f'nothing linked')
        return result
    failed: list[str] = []
    for _ in range(cfg.max_batches):
        batch = find(db, Item, {'linked_at': None, 'item_id': {'$nin': failed}},
                     limit=cfg.batch_size)
        if not batch:
            break
        for it in batch:
            key = {'item_id': it.item_id}
            try:
                mentions = linker.link(f'{it.title}\n{it.text}' if it.title else it.text)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                failed.append(it.item_id)
                result.fail(f'{it.item_id}: link: {type(exc).__name__}: {exc}; stamped unlinked')
                try:
                    set_fields(db, Item, key, linked_at=utcnow())
                except Exception as exc2:  # pylint: disable=broad-exception-caught
                    result.fail(f'{it.item_id}: stamp: {type(exc2).__name__}: {exc2}')
                continue
            try:
                if mentions:
                    add_to_set(db, Item, key, tickers=[m.symbol for m in mentions])
                set_fields(db, Item, key, linked_at=utcnow())
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                failed.append(it.item_id)
                result.fail(f'{it.item_id}: write: {type(exc).__name__}: {exc}')
                continue
            result.mentions[it.item_id] = mentions
            result.saved += 1
    return result


def _main(argv: list[str] | None = None) -> None:
    """``python -m intel.process.tickers audit --mongo-uri URI --db NAME --words FILE
    [--acronyms FILE]``: print review candidates from a ticker universe (read-only)."""
    import argparse

    from pymongo import MongoClient

    parser = argparse.ArgumentParser(prog='python -m intel.process.tickers')
    parser.add_argument('command', choices=['audit'])
    parser.add_argument('--mongo-uri', required=True)
    parser.add_argument('--db', required=True)
    parser.add_argument('--words', required=True, help='word list, one per line (lower-case kept)')
    parser.add_argument('--acronyms', help='acronym list, one per line (upper-case kept)')
    args = parser.parse_args(argv)
    with open(args.words, encoding='utf-8') as fh:
        words = {w.strip() for w in fh if w.strip().islower()}
    acronyms = set()
    if args.acronyms:
        with open(args.acronyms, encoding='utf-8') as fh:
            acronyms = {w.strip() for w in fh if w.strip().isupper()}
    client = MongoClient(args.mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        linker = build_dictionary(client[args.db])
    finally:
        client.close()
    for section, entries in audit(linker, words, acronyms).items():
        print(f'## {section} ({len(entries)})')
        for entry in entries:
            print('\t'.join(entry) if isinstance(entry, tuple) else entry)


if __name__ == '__main__':
    _main()
