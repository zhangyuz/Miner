"""Keywords of a candidate theme: class-based TF-IDF over zh/en tokens (spec §9.2, §9.7; plan WP4.2
Decision 9).

Tokens, without a segmenter dependency: URLs and @mentions are removed; Latin words become lower-case
terms, except cashtags (``$oklo`` -> ``OKLO``) and ALL-CAPS acronyms of 2-6 letters (``PPA``,
``HALEU``, ``US``), which keep their upper-case form; a bare word naming a ticker (one of the item's
tickers, or a cashtag in the same text) is that ticker, so ``$OKLO``, ``OKLO`` and ``Oklo`` count once.
English function words, newswire/social filler (``said``, ``firm``, ``plan``, ``signed``, ...) and pure
numbers are dropped (a cashtag is always kept). Chinese text becomes the character bigrams of each run of
CJK ideographs (``核电站`` -> ``核电``, ``电站``), minus a short list of function-word bigrams.

c-TF-IDF (BERTopic's formula, ``ClassTfidfTransformer`` without BM25): per class (a cluster, or the
noise stories as one more class) term counts are *story presence* counts — a story votes once per term,
so one long transcript or a copy-pasted spam burst cannot dominate — then
``tf = count / class total`` and ``idf = log(1 + mean class total / term total over all classes)``.
Chinese bigrams of a class that chain (``数据`` + ``据中`` + ``中心``) and occur in exactly the same
documents are merged into the longer phrase (``数据中心``), ranked where its best part ranked.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

_URL = re.compile(r'https?://\S+|www\.\S+', re.IGNORECASE)
_MENTION = re.compile(r'@\w+')
_LATIN = re.compile(r"\$?[A-Za-z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*")
_CJK_RUN = re.compile(r'[㐀-䶿一-鿿]{2,}')
_ACRONYM = re.compile(r'[A-Z][A-Z0-9]{1,5}')

# Common English function words and social-media filler (lower case).
EN_STOPWORDS = frozenset('''
a about above after again against all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have
having he her here hers him his how i if in into is it its itself just me more most my no nor not now
of off on once only or other our ours out over own same she should so some such than that the their
theirs them then there these they this those through to too under until up very was we were what when
where which while who whom why will with would you your yours rt amp via new says said say just like get
got one two us im dont thats its it's i'm don't can't won't via vs per
'''.split()) | frozenset('''
according ago ahead amid announce announced announces announcement another around back behind big biggest
billion breaking ceo co company companies corp could day days early even every expected first firm firms
following go going good great group high inc including key know last late later latest likely look looking
lot ltd made major make makes many may might million month months much need next part people percent plan
plans plc put read really report reported reporting reports saying see set sign signed signing signs since
still take talk talks think three time today told tomorrow top update updates want watch way week weeks
well year years yesterday yet
'''.split())
KEEP_ACRONYMS = frozenset({'US'})       # upper-case forms kept although their lower case is a stopword

# Chinese bigrams made of function words / filler that carry no topic.
ZH_STOP_BIGRAMS = frozenset('''
我们 你们 他们 今天 明天 昨天 现在 这个 那个 一个 没有 什么 因为 所以 但是 如果 已经 可以 还是 就是 不是
自己 这些 那些 时候 大家 觉得 认为 表示 这样 那样 非常 真的 一下 一些 目前 其中 以及 进行
'''.split())


def _latin_term(word: str, symbols: frozenset[str], drop: frozenset[str]) -> str | None:
    if word.startswith('$'):
        return word[1:].upper() if len(word) > 1 else None
    low = word.lower()
    if _ACRONYM.fullmatch(word) and word in KEEP_ACRONYMS:
        return word
    if low in EN_STOPWORDS or low in drop or len(low) < 2:
        return None
    if word.upper() in symbols:
        return word.upper()
    return word if _ACRONYM.fullmatch(word) else low


def tokens(text: str, extra_stop: Iterable[str] = (), tickers: Iterable[str] = ()) -> set[str]:
    """Distinct terms of ``text`` (see module doc). ``extra_stop`` is matched case-insensitively;
    ``tickers``: symbols the text is known to mention (the item's tickers)."""
    drop = frozenset(w.lower() for w in extra_stop)
    text = _MENTION.sub(' ', _URL.sub(' ', text))
    words = _LATIN.findall(text)
    symbols = frozenset(t.upper() for t in tickers) | {w[1:].upper() for w in words
                                                        if w.startswith('$') and len(w) > 1}
    out: set[str] = set()
    for word in words:
        term = _latin_term(word, symbols, drop)
        if term:
            out.add(term)
    for run in _CJK_RUN.findall(text):
        for i in range(len(run) - 1):
            pair = run[i:i + 2]
            if pair not in ZH_STOP_BIGRAMS and pair not in drop:
                out.add(pair)
    return out


def _is_zh_bigram(term: str) -> bool:
    return len(term) == 2 and _CJK_RUN.fullmatch(term) is not None


def _merge_zh(ranked: list[str], docs: Sequence[set[str]]) -> list[str]:
    """``ranked`` with chains of Chinese bigrams that share their documents merged into phrases."""
    zh = [t for t in ranked if _is_zh_bigram(t)]
    where = {t: frozenset(i for i, d in enumerate(docs) if t in d) for t in zh}
    nxt = {a: [b for b in zh if b != a and b[0] == a[1] and where[b] == where[a]] for a in zh}
    prv = {b: [a for a in zh if b in nxt[a]] for b in zh}
    phrase: dict[str, str] = {}                 # part -> the phrase it belongs to
    for start in zh:
        if start in phrase or (len(prv[start]) == 1 and len(nxt[prv[start][0]]) == 1):
            continue                             # inside a simple chain: reached from its start
        chain, cur = [start], start
        while len(nxt[cur]) == 1 and len(prv[nxt[cur][0]]) == 1 and nxt[cur][0] not in chain:
            cur = nxt[cur][0]
            chain.append(cur)
        if len(chain) > 1:
            text = chain[0] + ''.join(t[1] for t in chain[1:])
            phrase.update({t: text for t in chain})
    out: list[str] = []
    for term in ranked:
        term = phrase.get(term, term)
        if term not in out:
            out.append(term)
    return out


def ctfidf(class_docs: Sequence[Sequence[set[str]]], top: int, min_docs: int) -> list[list[str]]:
    """Top ``top`` terms per class, best first (ties by term), among terms present in at least
    ``min_docs`` of that class's documents. ``class_docs[c]`` = the term sets of class c's documents."""
    counts = [Counter(term for doc in docs for term in doc) for docs in class_docs]
    totals = [sum(c.values()) for c in counts]
    term_total: Counter[str] = Counter()
    for c in counts:
        term_total.update(c)
    mean_total = sum(totals) / len(totals) if totals else 0.0
    out = []
    for docs, c, total in zip(class_docs, counts, totals):
        scored = [(-(n / total) * math.log(1.0 + mean_total / term_total[t]), t)
                  for t, n in c.items() if n >= min_docs]
        ranked = [t for _, t in sorted(scored)[:3 * top]]       # merging only shortens the head
        out.append(_merge_zh(ranked, docs)[:top])
    return out
