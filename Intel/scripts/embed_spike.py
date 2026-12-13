"""WP2.1 embedding spike: separation, latency and memory of candidate fastembed models.

Not part of the package or the test suite. Downloads models (once) into the cache dir.

    python Intel/scripts/embed_spike.py --model intfloat/multilingual-e5-large --prefix 'query: '
    python Intel/scripts/embed_spike.py --all          # every candidate, one subprocess each

Each run prints one JSON line: per corpus (short pairs, long article-vs-tweet pairs, all) the AUC (all
pairs and the cross-lingual subset), the Youden threshold and the cosine distribution per label; ms/item
for short (corpus, batch 32), medium (500 mixed chars), zh500 (500 Chinese chars) and long (1,500 chars,
batch 8 and 32) texts; and peak RSS after each step. ``--max-tokens`` sets the tokenizer cap after load
(fastembed loads 512). Texts are pre-cut at 1,000 chars like production.
Corpus (synthetic): Intel/test/fixtures/wp2.1/pairs.jsonl and pairs_long.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / 'test' / 'fixtures' / 'wp2.1'
PAIRS = FIXTURES / 'pairs.jsonl'              # short paraphrases / hard non-pairs
PAIRS_LONG = FIXTURES / 'pairs_long.jsonl'    # article vs tweet, same and cross language
MAX_CHARS = 1000                              # production pre-cut (EmbedCfg.max_chars)
CACHE = os.path.expanduser('~/.cache/miner-intel-models')
QWEN_INSTRUCT = ('Instruct: Given a financial news post, retrieve posts that report the same event\n'
                 'Query:')

CANDIDATES = [
    ('intfloat/multilingual-e5-large', 'query: '),
    ('intfloat/multilingual-e5-large', 'passage: '),
    ('Qwen/Qwen3-Embedding-0.6B-Q', ''),
    ('Qwen/Qwen3-Embedding-0.6B-Q', QWEN_INSTRUCT),
    ('sentence-transformers/paraphrase-multilingual-mpnet-base-v2', ''),
]


def rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 1e6 if sys.platform == 'darwin' else peak / 1e3   # bytes on macOS, KiB on Linux


def auc(pos: list[float], neg: list[float]) -> float:
    """Probability that a random positive scores above a random negative (ties count half)."""
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def youden(pos: list[float], neg: list[float]) -> tuple[float, float, float, float]:
    """Threshold t (predict same-story when cos >= t) maximising TPR - FPR; also TPR, FPR."""
    best = (-1.0, 0.0, 0.0, 0.0)
    for t in sorted(set(pos + neg)):
        tpr = sum(p >= t for p in pos) / len(pos)
        fpr = sum(n >= t for n in neg) / len(neg)
        if tpr - fpr > best[0]:
            best = (tpr - fpr, t, tpr, fpr)
    j, t, tpr, fpr = best
    # place the threshold midway between t and the next lower score so it is not on a sample
    lower = [s for s in pos + neg if s < t]
    mid = (t + max(lower)) / 2 if lower else t
    return round(mid, 4), round(j, 3), round(tpr, 3), round(fpr, 3)


def long_texts(rows: list[dict], n: int = 64, chars: int = 1500) -> list[str]:
    sents = [r[s] for r in rows for s in ('a', 'b')]
    out = []
    for i in range(n):
        buf, k = '', i
        while len(buf) < chars:
            buf += sents[k % len(sents)] + ' '
            k += 7
        out.append(buf[:chars])
    return out


def timed(model, texts: list[str], batch: int, runs: int = 3) -> float:
    """Median ms/item of embedding ``texts`` with the given batch size."""
    per = []
    for _ in range(runs):
        t0 = time.perf_counter()
        list(model.embed(texts, batch_size=batch))
        per.append((time.perf_counter() - t0) * 1000 / len(texts))
    return round(statistics.median(per), 1)


def quality(rows: list[dict], cos: list[float]) -> dict:
    pos = [c for c, r in zip(cos, rows) if r['label'] == 1]
    neg = [c for c, r in zip(cos, rows) if r['label'] == 0]
    x_pos = [c for c, r in zip(cos, rows) if r['label'] == 1 and r['langs'] == 'zh-en']
    x_neg = [c for c, r in zip(cos, rows) if r['label'] == 0 and r['langs'] == 'zh-en']
    thr, j, tpr, fpr = youden(pos, neg)
    worst = sorted(zip(cos, rows), key=lambda cr: cr[0] if cr[1]['label'] else -cr[0])
    return {
        'n': len(rows), 'auc': round(auc(pos, neg), 4),
        'auc_zh_en': round(auc(x_pos, x_neg), 4) if x_pos and x_neg else None,
        'threshold': thr, 'youden_j': j, 'tpr': tpr, 'fpr': fpr,
        'pos_min': round(min(pos), 3), 'pos_median': round(statistics.median(pos), 3),
        'neg_median': round(statistics.median(neg), 3), 'neg_max': round(max(neg), 3),
        'hardest_pos': [r['id'] for c, r in worst if r['label'] == 1][:3],
        'hardest_neg': [r['id'] for c, r in worst if r['label'] == 0][:3],
    }


def run_one(name: str, prefix: str, threads: int | None, buckets: set[str],
            max_tokens: int | None = None, dump: str | None = None) -> dict:
    import numpy as np
    from fastembed import TextEmbedding

    sets = {'short': [json.loads(x) for x in PAIRS.read_text(encoding='utf-8').splitlines()],
            'long': [json.loads(x) for x in PAIRS_LONG.read_text(encoding='utf-8').splitlines()]}
    t0 = time.perf_counter()
    model = TextEmbedding(name, cache_dir=CACHE, threads=threads)
    load_s = time.perf_counter() - t0
    rss_load = rss_mb()
    tokenizer = model.model.tokenizer
    if max_tokens:
        tokenizer.enable_truncation(max_length=max_tokens)
    cap = (tokenizer.truncation or {}).get('max_length')

    def emb(texts):
        return np.array(list(model.embed([prefix + t[:MAX_CHARS] for t in texts], batch_size=32)))

    out_q, all_rows, all_cos = {}, [], []
    for set_name, rows in sets.items():
        a, b = emb([r['a'] for r in rows]), emb([r['b'] for r in rows])
        cos = [float(c) for c in
               (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))]
        out_q[set_name] = quality(rows, cos)
        all_rows += rows
        all_cos += cos
    out_q['all'] = quality(all_rows, all_cos)
    if dump:
        Path(dump).write_text(json.dumps({r['id']: c for r, c in zip(all_rows, all_cos)}))

    rows = sets['short']
    short = [prefix + r[s] for r in rows for s in ('a', 'b')]
    short = (short * 2)[:256]
    medium = [prefix + t for t in long_texts(rows, n=128, chars=500)]
    zh_rows = [{'a': r['a'], 'b': r['b']} for r in rows if r['langs'] == 'zh-zh'] + \
        [{'a': r['b'], 'b': r['b']} for r in rows if r['langs'] == 'zh-en']
    zh500 = [prefix + t for t in long_texts(zh_rows, n=128, chars=500)]
    long = [prefix + t for t in long_texts(rows)]
    list(model.embed(short[:32], batch_size=32))   # warm-up
    # least to most memory-hungry; ru_maxrss is monotonic, so each reading is the peak so far
    speed = {}
    for label, texts, batch in (('short_b32', short, 32), ('medium_b32', medium, 32),
                                ('zh500_b32', zh500, 32), ('long_b8', long, 8),
                                ('long_b32', long, 32)):
        if label not in buckets:
            continue
        speed[label] = {'ms_item': timed(model, texts, batch), 'rss_mb': round(rss_mb())}
    return {
        'model': name, 'prefix': prefix.split('\n')[0][:24], 'threads': threads or 0,
        'max_tokens': cap, 'dim': model.embedding_size, 'quality': out_q, 'speed': speed,
        'loadavg_1m': round(os.getloadavg()[0], 1),
        'load_s': round(load_s, 1), 'rss_load_mb': round(rss_load), 'rss_peak_mb': round(rss_mb()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--model')
    ap.add_argument('--prefix', default='')
    ap.add_argument('--threads', type=int, default=0)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--buckets', default='short_b32,medium_b32,zh500_b32,long_b8,long_b32',
                    help='timing buckets to run (comma-separated; empty = quality only)')
    ap.add_argument('--max-tokens', type=int, default=0,
                    help='token cap set on the tokenizer after load (0 = fastembed default)')
    ap.add_argument('--dump', help='write per-pair cosines (JSON) to this path')
    args = ap.parse_args()
    if args.all:
        for name, prefix in CANDIDATES:
            for threads in (0, 2):
                subprocess.run([sys.executable, __file__, '--model', name, '--prefix', prefix,
                                '--threads', str(threads)], check=False)
        return 0
    print(json.dumps(run_one(args.model, args.prefix, args.threads or None,
                             set(filter(None, args.buckets.split(','))), args.max_tokens or None,
                             args.dump), ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
