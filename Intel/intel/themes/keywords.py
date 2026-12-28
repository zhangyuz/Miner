from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence

_URL = re.compile(r'https?://\S+|www\.\S+', re.IGNORECASE)
_MENTION = re.compile(r'@\w+')
_LATIN = re.compile(r"\$?[A-Za-z][A-Za-z0-9]*(?:[-'][A-Za-z0-9]+)*")
_CJK_RUN = re.compile(r'[㐀-䶿一-鿿]{2,}')
_ACRONYM = re.compile(r'[A-Z][A-Z0-9]{1,5}')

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
ACRONYMS_KEPT_THOUGH_A_STOPWORD_IN_LOWER_CASE = frozenset({'US'})

ZH_STOP_BIGRAMS = frozenset('''
我们 你们 他们 今天 明天 昨天 现在 这个 那个 一个 没有 什么 因为 所以 但是 如果 已经 可以 还是 就是 不是
自己 这些 那些 时候 大家 觉得 认为 表示 这样 那样 非常 真的 一下 一些 目前 其中 以及 进行
'''.split())


def _latin_term(word: str, symbols: frozenset[str]) -> str | None:
    if word.startswith('$'):
        return word[1:].upper() if len(word) > 1 else None
    low = word.lower()
    if _ACRONYM.fullmatch(word) and word in ACRONYMS_KEPT_THOUGH_A_STOPWORD_IN_LOWER_CASE:
        return word
    if low in EN_STOPWORDS or len(low) < 2:
        return None
    if word.upper() in symbols:
        return word.upper()
    return word if _ACRONYM.fullmatch(word) else low


def tokens(text: str, tickers: Iterable[str] = ()) -> set[str]:
    text = _MENTION.sub(' ', _URL.sub(' ', text))
    words = _LATIN.findall(text)
    symbols = frozenset(t.upper() for t in tickers) | {w[1:].upper() for w in words
                                                        if w.startswith('$') and len(w) > 1}
    out: set[str] = set()
    for word in words:
        term = _latin_term(word, symbols)
        if term:
            out.add(term)
    for run in _CJK_RUN.findall(text):
        for i in range(len(run) - 1):
            pair = run[i:i + 2]
            if pair not in ZH_STOP_BIGRAMS:
                out.add(pair)
    return out


def _is_zh_bigram(term: str) -> bool:
    return len(term) == 2 and _CJK_RUN.fullmatch(term) is not None


def _zh_phrases(bigrams: list[str], docs: Sequence[set[str]]) -> Iterator[list[str]]:
    """Chains of overlapping bigrams that always occur together and can be continued in only one way."""
    where = {t: frozenset(i for i, d in enumerate(docs) if t in d) for t in bigrams}
    after = {a: [b for b in bigrams if b != a and b[0] == a[1] and where[b] == where[a]] for a in bigrams}
    before = {b: [a for a in bigrams if b in after[a]] for b in bigrams}
    follower = {a: bs[0] for a, bs in after.items() if len(bs) == 1 and len(before[bs[0]]) == 1}
    inner, seen = set(follower.values()), set()
    for start in bigrams:
        if start in seen or start in inner:
            continue
        phrase = [start]
        while phrase[-1] in follower and follower[phrase[-1]] not in phrase:
            phrase.append(follower[phrase[-1]])
        seen.update(phrase)
        yield phrase


def _merge_zh(ranked: list[str], docs: Sequence[set[str]]) -> list[str]:
    phrase_of = {part: phrase[0] + ''.join(t[1] for t in phrase[1:])
                 for phrase in _zh_phrases([t for t in ranked if _is_zh_bigram(t)], docs) for part in phrase}
    return list(dict.fromkeys(phrase_of.get(term, term) for term in ranked))


def ctfidf(class_docs: Sequence[Sequence[set[str]]], top: int, min_docs: int) -> list[list[str]]:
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
        head_with_room_for_merges = sorted(scored)[:3 * top]
        ranked = [t for _, t in head_with_room_for_merges]
        out.append(_merge_zh(ranked, docs)[:top])
    return out
