"""Keywords of a candidate theme: class-based TF-IDF over zh/en tokens (spec §9.2, §9.7; plan WP4.2
Decision 9).

Tokens, without a segmenter dependency: URLs and @mentions are removed; Latin words become lower-case
terms, except cashtags (``$oklo`` -> ``OKLO``) and ALL-CAPS acronyms of 2-6 letters (``PPA``,
``HALEU``), which keep their upper-case form; English stopwords and pure numbers are dropped. Chinese
text becomes the character bigrams of each run of CJK ideographs (``核电站`` -> ``核电``, ``电站``),
minus a short list of function-word bigrams.

c-TF-IDF (BERTopic's formula, ``ClassTfidfTransformer`` without BM25): per class (a cluster, or the
noise stories as one more class) term counts are *story presence* counts — a story votes once per term,
so one long transcript or a copy-pasted spam burst cannot dominate — then
``tf = count / class total`` and ``idf = log(1 + mean class total / term total over all classes)``.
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
'''.split())

# Chinese bigrams made of function words / filler that carry no topic.
ZH_STOP_BIGRAMS = frozenset('''
我们 你们 他们 今天 明天 昨天 现在 这个 那个 一个 没有 什么 因为 所以 但是 如果 已经 可以 还是 就是 不是
自己 这些 那些 时候 大家 觉得 认为 表示 这样 那样 非常 真的 一下 一些 目前 其中 以及 进行
'''.split())


def _latin_term(word: str) -> str | None:
    if word.startswith('$'):
        return word[1:].upper() if len(word) > 1 else None
    if _ACRONYM.fullmatch(word):
        return word
    term = word.lower()
    return term if len(term) > 1 else None


def tokens(text: str, extra_stop: Iterable[str] = ()) -> set[str]:
    """Distinct terms of ``text`` (see module doc). ``extra_stop`` is matched case-insensitively."""
    extra = {w.lower() for w in extra_stop}
    text = _MENTION.sub(' ', _URL.sub(' ', text))
    out: set[str] = set()
    for word in _LATIN.findall(text):
        term = _latin_term(word)
        if term and term.lower() not in EN_STOPWORDS and term.lower() not in extra:
            out.add(term)
    for run in _CJK_RUN.findall(text):
        for i in range(len(run) - 1):
            pair = run[i:i + 2]
            if pair not in ZH_STOP_BIGRAMS and pair not in extra:
                out.add(pair)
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
    for c, total in zip(counts, totals):
        scored = [(-(n / total) * math.log(1.0 + mean_total / term_total[t]), t)
                  for t, n in c.items() if n >= min_docs]
        out.append([t for _, t in sorted(scored)[:top]])
    return out
