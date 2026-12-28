# Intel embedding model spike (WP2.1), 2026-12-13

**Decision:** `sentence-transformers/paraphrase-multilingual-mpnet-base-v2` (Apache-2.0, 768-d, fastembed ONNX,
no prefix), input capped at **128 tokens** on the tokenizer (`EmbedCfg.max_tokens`; `max_chars` 1,000 is only a
coarse pre-cut), batch 32, same-story threshold placeholder **0.62**. It had the best separation of the models
tested, was the fastest by about 4x, and uses the least memory.

> **Corrected after review (same day).** The first version capped input at 500 characters and assumed that was
> about 128 tokens. That was wrong on two counts: fastembed re-enables truncation at the model's
> `model_max_length` (512 tokens) when it loads, and Chinese runs at about 0.6–0.8 tokens per character with this
> tokenizer, so a 500-character Chinese text is about 300–400 tokens. The first-round numbers below were all taken
> with fastembed's 512-token cap. See "Token cap: 128 vs 512" for the re-run that set the cap at 128.

Spec §4.2 asked for a model chosen by measurement: 50 zh/en paraphrase pairs and 50 non-pairs, separation,
ms/item (< 50 ms) and memory (container limit 2.5 GB). Pick rule: best quality among models that meet the
latency and memory limits.

## Candidates

| Spec candidate | fastembed 0.9.1 | Used |
|---|---|---|
| `BAAI/bge-m3` (MIT) | **Not supported** as a dense text model. Only the BGE-M3-based rerankers ship in `fastembed/rerank`. | Replaced by `paraphrase-multilingual-mpnet-base-v2` (Apache-2.0), the best supported multilingual model with an MIT or Apache license. `jina-embeddings-v3` was left out (CC BY-NC), and so was `embeddinggemma-300m` (Gemma terms). |
| `intfloat/multilingual-e5-large` (MIT) | supported (2.24 GB fp32) | tested with `query: ` on both sides (the e5 recipe for symmetric tasks) and with `passage: ` |
| `Qwen3-Embedding-0.6B` quantized (Apache-2.0) | supported as `Qwen/Qwen3-Embedding-0.6B-Q` (int8, 1.12 GB, needs onnxruntime ≥ 1.23; 1.32 is installed) | tested without a prefix (document mode) and with an instruction prefix |

## Corpus

The script and the files named below were removed on 2026-12-28; git has them at `f2176a00f6`.

`Intel/test/fixtures/wp2.1/pairs.jsonl` contains 100 synthetic financial-news pairs:

- **Same story (50):** 30 zh↔en, 10 en↔en and 10 zh↔zh paraphrases.
- **Different story (50):** 20 en-en, 15 zh-zh and 15 zh-en. Each pair shares a ticker or company and most of its
  wording, but describes a different event (for example "Apple falls 4% on DOJ suit" vs "Apple rises 4% on record
  iPhone sales", or "oil falls 4% as Mideast tension eases" vs "oil rises 4% as it escalates").

`Intel/test/fixtures/wp2.1/pairs_long.jsonl` (added after review) contains 112 mixed-length pairs built from 12
synthetic articles (6 en of 560–970 chars, 6 zh of 190–240 chars):

- **Article vs tweet (48):** each article against a same-event tweet in the other language and in its own language
  (positives), and against a same-company, different-event tweet in each language (negatives).
- **Article vs article (8):** 4 en articles against full zh translations (positives), and 4 en/zh article pairs about
  the same company or theme but a different event (negatives).
- **Padded (56):** the same 56 pairs with a generic market-wrap paragraph appended to every article (en about 560
  chars, zh about 250 chars), as wire stories carry. The event sits in the lead and the tail dilutes it. Padded zh
  articles are about 450 chars, roughly 300 tokens.

## Method

The script is `Intel/scripts/embed_spike.py`; each model runs in its own process. Measurements:

- **Cosine and AUC:** cosine for each pair, then ROC AUC computed by rank (Mann–Whitney), over all pairs and over
  the zh-en subset alone.
- **Threshold:** the Youden-J threshold (maximises TPR − FPR, placed midway between two adjacent scores).
- **Latency:** median of 3 runs at batch 32, after a warm-up. Three text sets: short (the corpus sentences, 20–120
  chars), medium (500 chars, mixed zh/en) and long (1,500 chars, which hits the model's token cap).
- **Peak RSS:** `ru_maxrss` after each step.

Hardware was this Mac: Apple M4 (4P+6E), arm64, CPU only, onnxruntime 1.32.

**Caveat on timings:** eight other lanes were running test suites on the same machine, and the 1-minute load average
was 35–180 during the runs. Absolute ms/item are therefore pessimistic. The comparison holds because the models ran
under similar load and the gaps are large. Quality numbers do not depend on load.

## Results

| Model (prefix) | AUC all | AUC zh-en | Youden thr. | TPR / FPR at thr. | pos min / median | neg median / max | ms/item short b32 | ms/item 500 ch b32 | ms/item 1,500 ch b8 / b32 | RSS after load | peak RSS |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **mpnet-base-v2 (none)** | **0.983** | 0.996 | **0.619** | 0.98 / 0.08 | 0.53 / 0.85 | 0.43 / 0.80 | **4.8** (5.9 at load 79) | **38** (45 at load 79) | 110 / 129 | 1.0–1.5 GB | 2.0 GB (only the long b32 step) |
| mpnet-base-v2, threads=2 | same | same | same | same | same | same | 8.6 | 69 | 197 / 249 | 1.3 GB | 1.75 GB |
| e5-large (`query: `) | 0.868 | 0.991 | 0.891 | 0.90 / 0.28 | 0.87 / 0.92 | 0.88 / 0.97 | 20 | 141 | 433 / 573 | 1.4 GB | 2.3 GB |
| e5-large (`passage: `) | 0.736 | 0.987 | 0.834 | 0.98 / 0.60 | 0.81 / 0.89 | 0.85 / 0.97 | 25 | 156 | 487 / 607 | 0.9 GB | 2.3 GB |
| Qwen3-0.6B-Q (none) | 0.961 | **1.000** | 0.714 | 0.98 / 0.10 | 0.65 / 0.81 | 0.59 / 0.89 | 40 (load 136) | 318 (load 136) | aborted (> 20 min) | 2.0 GB | 2.3 GB |
| Qwen3-0.6B-Q (instruction) | 0.977 | 0.998 | 0.717 | 0.96 / 0.08 | 0.60 / 0.83 | 0.52 / 0.86 | 84 (load 137) | — | — | 1.3 GB | — |

Raw JSON lines of every run (the last two are the cap-128/512 re-run): `Intel/test/fixtures/wp2.1/spike_results.jsonl`. To reproduce a row:
`python Intel/scripts/embed_spike.py --model <name> [--prefix ...] [--threads N] [--buckets ...]`.

### Reading

- **e5-large fails on hard same-language negatives.** It places almost everything between 0.85 and 0.97: different
  events about the same company still score 0.88 on median. Its cross-lingual AUC is fine (0.99), but zh-zh and
  en-en non-pairs overlap its paraphrases. It is also 4x slower than mpnet and over budget at 500 characters.
- **Qwen3-0.6B-Q is very good across languages** (zh-en AUC 1.0) and comes close overall when given an
  instruction (0.977). But it is a decoder: every item costs 8–15x more than mpnet, a 500-character item takes
  far more than 50 ms, and it has no 512-token cap (32k context), so long items get slower without limit. Its RSS
  after load (about 2 GB) leaves little of the 2.5 GB container. It is the fallback if mpnet's quality proves
  insufficient on real data and the container gets more CPU and memory.
- **mpnet** separates best overall, is the only model inside 50 ms/item at 500 characters, and is about 1 GB
  resident at batch 32 with 500-character inputs. Its weakness is long inputs: it was trained on 128-token
  sentences, and at fastembed's 512-token cap a 1,500-character text takes 110–130 ms per item. The fix is a
  token cap, not a character cap: see the next section.

### Token cap: 128 vs 512 (mpnet, re-run after review)

The tokenizer's truncation is set after load (`enable_truncation(max_length=...)`), and texts are pre-cut at 1,000
chars as in production. The model was loaded offline from the cache, and the 1-minute load average was 29–71.

| corpus | n | AUC cap 128 | AUC cap 512 | AUC zh-en 128 / 512 | Youden thr. 128 (TPR / FPR) |
|---|---|---|---|---|---|
| short pairs | 100 | 0.983 | 0.983 | 0.996 / 0.996 | 0.619 (0.98 / 0.08) |
| articles (unpadded) | 56 | 0.944 | 0.944 | 0.945 / 0.945 | 0.669 (0.82 / 0.00) |
| articles, padded | 56 | **0.945** | **0.810** | 0.945 / 0.797 | 0.661 (0.82 / 0.00) |
| all | 212 | **0.964** | 0.927 | 0.968 / 0.930 | **0.6225 (0.92 / 0.08)** |

Median positive cosine, padded articles, cap 128 vs 512:

| pair | cap 128 | cap 512 |
|---|---|---|
| zh article vs zh tweet | 0.76 | 0.53 |
| zh article vs en tweet | 0.60 | 0.43 |
| en article vs zh tweet | 0.83 | 0.71 |
| en article vs zh translation | 0.84 | 0.77 |

At 512 tokens the generic tail pulls same-event pairs apart. At 128 tokens they score like the unpadded articles.
The cap also roughly halves latency: 500 Chinese chars take 21–27 ms/item at 128 vs 46–59 ms/item at 512 (batch
32), and 500 mixed chars take 22–26 vs 34–47 ms/item. The unpadded articles score the same under both caps
because they are mostly under 210 tokens (zh articles 111–154 tokens).

**Threshold re-derived:** the Youden threshold over all 212 pairs at cap 128 is 0.6225, so the placeholder stays
**0.62** (TPR 0.92, FPR 0.09). TPR / FPR by pair type at cap 128:

| threshold | all | tweet–tweet | article–tweet | article–article |
|---|---|---|---|---|
| 0.55 | 0.93 / 0.24 | 0.98 / 0.18 | 0.88 / 0.29 | 1.00 / 0.25 |
| 0.60 | 0.92 / 0.14 | 0.98 / 0.10 | 0.83 / 0.17 | 1.00 / 0.25 |
| **0.62** | 0.92 / 0.09 | 0.98 / 0.08 | 0.83 / 0.08 | 1.00 / 0.25 |
| 0.65 | 0.87 / 0.06 | 0.92 / 0.08 | 0.79 / 0.00 | 1.00 / 0.25 |
| 0.70 | 0.76 / 0.02 | 0.86 / 0.04 | 0.62 / 0.00 | 1.00 / 0.00 |

Misses at 0.62 are mostly **zh article vs short en tweet**, 0.46–0.58 (Nvidia's market value, Alibaba cloud, the
PBOC RRR cut). The article–article false match is the Fed hold vs the BoJ hike (0.66): two central-bank rate
decisions with shared market-wrap vocabulary. Article–article has only 8 pairs, so its FPR of 0.25 is one pair.

### Threshold detail (mpnet)

TPR and FPR at a range of thresholds, by language subset:

| threshold | all TPR / FPR | zh-en | en-en | zh-zh |
|---|---|---|---|---|
| 0.55 | 0.98 / 0.18 | 0.97 / 0.07 | 1.00 / 0.25 | 1.00 / 0.20 |
| 0.60 | 0.98 / 0.10 | 0.97 / 0.00 | 1.00 / 0.10 | 1.00 / 0.20 |
| **0.62** | **0.98 / 0.08** | 0.97 / 0.00 | 1.00 / 0.10 | 1.00 / 0.13 |
| 0.65 | 0.92 / 0.08 | 0.93 / 0.00 | 0.80 / 0.10 | 1.00 / 0.13 |
| 0.70 | 0.86 / 0.04 | 0.87 / 0.00 | 0.70 / 0.05 | 1.00 / 0.07 |
| 0.75 | 0.82 / 0.02 | 0.80 / 0.00 | 0.70 / 0.00 | 1.00 / 0.07 |

Errors at 0.62:

- **Missed pair (1 of 50):** p01, a long English headline with numbers (Nvidia Q3) vs its Chinese translation; cosine
  0.53.
- **False matches (4 of 50), all same-language with the same subject:**
  - n35 (0.80): "US 25% tariff on Chinese EVs" vs "China 25% tariff on US soybeans".
  - n18 (0.73): "Netflix adds 19M subs" vs "Netflix raises prices".
  - n34 (0.66): "BoJ hikes, yen up" vs "MoF intervenes, yen surges".
  - n09 (0.65): "Boeing halts 737 MAX deliveries" vs "Boeing strike ends, 737 production resumes".

The threshold is a **placeholder**: the corpus is small and synthetic. Two consequences for WP3.1 (story
clustering):

1. Calibrate the threshold on real items (spec §9.3: manual spot checks in the first two weeks).
2. A raw cosine threshold cannot tell same-subject, different-event pairs apart. Combine it with the 48 h window
   and, for breaking alerts, the LLM confirmation step. A same-language threshold slightly higher than the
   cross-language one is worth testing: zh-en pairs had no false matches from 0.60 up.

## Operational notes

- **Disk:** the model is 1.1 GB of ONNX. The cache dir is `EmbedCfg.cache_dir` (default
  `~/.cache/miner-intel-models`). The container needs a persistent volume there, or must download the model at
  image build, so a restart does not fetch 1.1 GB again. The losing models' files were deleted after the spike.
- **Memory:** budget about 1.0–1.5 GB for the embedder in `miner-intel` (batch 32 at the 128-token cap). Raising
  the cap to 512 with batches of long text drives onnxruntime's arena to about 2 GB; keep `max_tokens` and
  `batch_size` as set.
- **Threads:** onnxruntime uses all visible cores by default. With 2 threads, latency is about 1.5x the default and
  still under 50 ms at 500 characters under load (measured at the 512 cap; the 128 cap is cheaper). `EmbedCfg.threads` can cap it if the container is CPU-limited.
- **Changing model or dimension:** the vector store refuses a collection whose size differs from the config. Run
  `python -m intel.store.rebuild_vectors --yes` after such a change.
