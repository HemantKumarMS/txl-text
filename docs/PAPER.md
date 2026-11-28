# TXL: Combining typed field predictors for byte-exact log compression

**Research preprint draft, November 2026**

## Abstract

Compression of structured text can improve when an encoder separates fields
that behave differently before applying a general-purpose codec. TXL is a
single-file, lossless compressor that combines a reversible IPv4 dictionary,
decimal prediction in the resulting text, and a separate predictor for clock
fields. On the full LogHub Apache log, the new implementation reduces the
complete archive from 103,506 to **77,431 bytes**: **25.2% smaller** than the
prior TXL and **50.8% smaller** than the best stock codec we tested. The
selected archives are **4.3% smaller** than prior TXL across 12 logs. The
newly held-out Mac log improves by **2.2%**, whereas all three ordinary-text
controls favor untransformed data. All 387 measured TXL archives in the
current experiments restore the original bytes. We provide the trial data,
hashes, ablations, and calculation code without treating published competitor
ratios as direct measurements.

## 1. Method

**Partitioning.** The encoder splits at LF bytes and preserves each remaining
byte, including carriage returns. It tries separating the first 2, 4, 6, or 9
whitespace-delimited fields into individual streams, leaving a message stream
after the last field. It keeps separators, empty fields, and row order. Identical
streams can reference an earlier stream in the same archive.

**Joint IPv4 and decimal prediction.** On streams without a literal NUL byte,
canonical dotted-decimal IPv4 strings can be replaced by NUL markers. The
encoder stores packed addresses and a varint ID for each marker and models the
remaining decimals in the skeleton. Each distinct arrangement of literal bytes
forms a template; successive numeric values in corresponding fields are
differenced and stored with their original widths. Leaving noncanonical IP
strings and arbitrary literal bytes untouched keeps the transform reversible.

Three dictionary representations compete: encounter order with fixed-width
addresses, numeric order with unsigned address gaps, and a greedy order based
on observed successor counts with signed gaps. Each produces a different ID
stream. The encoder chooses the shortest compressed lane, including the
dictionary, references, and transformed skeleton. The order used is encoded
in the lane; the decoder does no search.

**Clock prediction.** A separate candidate recognizes a complete `HH:MM:SS `
field with canonical hours, minutes, seconds, and a single delimiter space.
It converts times to seconds since midnight and stores signed deltas modulo
86,400, so a one-second step across midnight stays small. Row flags, deltas,
and exceptions are compressed independently. An exception consumes no clock
delta and is copied verbatim.

**Candidate selection.** Lanes can use raw bytes or template deltas instead.
Each inner stream uses raw LZMA2, and the shortest header partition is chosen
before the outer codec is applied. The study also tests raw and earlier TXL
variants and chooses the smallest complete archive for each input. A lane
that wins locally is not guaranteed to minimize final outer size; retaining
earlier complete archives protects against that effect.

## 2. Evaluation protocol

We used five LogHub excerpts, seven full logs or complete members of public
LogHub archives, and three ordinary-text controls: *Pride and Prejudice*,
RFC 1951, and RFC 9110. The excerpts and most full logs informed development;
the complete 16,879,552-byte Mac log was fetched as a new holdout. OpenStack
and Hadoop had already been used for the earlier standalone IPv4 experiment
and are not new holdouts for this paper. Apache's full file and excerpt are
not independent.

Stock baselines were a one-member ZIP (DEFLATE level 9), bzip2 level 9, and XZ
with LZMA2 preset 9/extreme. Each file was scored against the smallest
applicable baseline. TXL sizes include its header, dictionaries, predictors,
and all payloads, but not the decoder executable; the stock baselines likewise
exclude the decoding program. Every measured TXL archive was unpacked and
compared to the original bytes. Input identities are SHA-256 hashes, not
filenames alone.

Percentage reduction is `100 * (1 - TXL bytes / baseline bytes)`. For a group,
we sum archive sizes before computing that ratio. We keep directly measured
competitor results separate from estimates based on a paper.

## 3. Results and ablations

| Apache full-file variant | Complete archive | Smaller than prior TXL |
|---|---:|---:|
| Best stock baseline (XZ) | 157,260 B | n/a |
| Prior TXL | 103,506 B | n/a |
| Joint IPv4 and decimal prediction | 82,261 B | 20.5% |
| Joint model plus clock prediction | **77,431 B** | **25.2%** |

Clock prediction removed a further 4,830 bytes (5.9%) from joint-only TXL
on full Apache. It also helped Linux and the Apache and OpenSSH excerpts.
For OpenSSH, the earlier standalone IPv4 experiment produced 5,662 bytes
with LZMA2; the final typed mode produced 5,275 bytes using outer DEFLATE.

| Corpus | Selected TXL | Prior TXL | Best stock | Smaller than prior TXL |
|---|---:|---:|---:|---:|
| All 12 logs | 981,901 B | 1,025,832 B | 1,621,869 B | 4.3% |
| Seven full logs | 908,701 B | 948,782 B | 1,514,865 B | 4.2% |
| Mac full-log holdout | 295,406 B | 302,078 B | 565,512 B | 2.2% |
| Three ordinary-text controls | 295,290 B | 295,290 B | 295,236 B | 0.0% |

TXL improved on its prior result for nine logs and tied on three. The new
Mac holdout compressed to 300,346 bytes before clock prediction and to 295,406
bytes with it. On the ordinary-text controls, TXL selected untransformed
bzip2 and lost to stock bzip2 by the 18-byte TXL header per file.

**Dictionary ordering.** This ablation disables the clock model and selects
the best outer codec for each order. Each fixed policy can still choose the
older lane representation where that is smaller. On full Apache, encounter
order took 86,538 bytes, numeric gaps 82,261 bytes, and transition gaps 88,517
bytes. Adaptive selection tied numeric order there. Across six tested inputs,
adaptation beat always using numeric order by just two bytes (411,539 vs.
411,541 bytes), entirely from the Spark excerpt. The data support composing
the transforms and using numeric gaps on some workloads; they do not
establish transition ordering as a strong improvement.

## 4. Related work and limits

[LogShrink](https://arxiv.org/abs/2309.09479) already uses templating and
column-oriented prediction. [LogFold](https://arxiv.org/abs/2603.20618)
models structured tokens, and [LogPrism](https://arxiv.org/abs/2601.17482)
uses patterns shared across fields. [Corra](https://arxiv.org/abs/2403.17229)
also explores exploiting correlations in columnar data. These are precedents,
not evidence of an algorithmic first. This study's contribution is a specific
byte-exact composition, reproducible measurements, and ablations showing when
that composition helps and when a more involved search does not.

We measured LogShrink at a pinned revision using a Windows adapter.
The adapter output alone did not reproduce the original bytes on these
inputs. We report both the bare archive and a separate, verified package
including required templates and exact-restoration repairs. The repairs
reflect this execution path, not a claim that every LogShrink build requires
them. Across the nine paired inputs, TXL took 377,775 bytes, 17.0% below
LogShrink's bare total and 43.3% below its exact-restoration package.

Runnable LogFold and LogPrism releases were not available during the
comparison. Sizes inferred from published ratios can differ because input
bytes, settings, or restoration requirements may differ. Across the matched
names, TXL is 2.7% below the LogFold aggregate estimate (three inputs, with
Apache excluded due to a size mismatch) and 1.9% above the LogPrism aggregate
estimate (four inputs).
For example, the LogPrism ratio implies 79,836 bytes on our Apache input.
TXL is about 3.0% below that estimate; this is **not** a head-to-head win.

TXL is size-first, not a speed or memory claim. It materializes all rows
and tries several partitions and codecs. Timings are retained in the raw
reports, but are not controlled throughput comparisons. The corpus is small,
was partly used for development, and lacks broad tests on multilingual prose,
JSON Lines, and very large logs. The stock baselines exclude newer options
such as Zstandard, Brotli, and context mixers. No world-record or broad
superiority claim follows from these experiments.

## 5. Reproduction

See the [reproduction guide](REPRODUCING.md) for public
dataset retrieval, hash verification, and exact commands. The
[generated summary](../research/benchmarks/benchmark-summary.json) records per-file and aggregate
calculations, and the [raw evidence index](REPRODUCING.md#benchmark-evidence)
links every saved benchmark stage. The input corpus is based on
[LogHub](https://github.com/logpai/loghub) and its
[frozen Zenodo record](https://zenodo.org/records/8196385).

## 6. Follow-up: grouping by source and extending clock prediction

The [follow-up experiments](REPRODUCING.md#conversation-experiment) tested
whether messages compress better when grouped by a recurring header field,
and whether integer wavelets help clock streams. Grouping improved Proxifier.
Ordinary time differences beat wavelets on every clock lane tested, but
recognizing bracket-ended and millisecond clock fields improved the full
Proxifier and ZooKeeper archives.

Keeping the best result per file reduced the four development archives
from 304,575 to 295,179 bytes (3.1%). That is about 1.2% below the byte
total implied by LogPrism's published ratios, not a head-to-head result.
The best prototype saved just four bytes in total on the two frozen
holdouts. The workflow verified byte-exact recovery across 96 complete
archives, including controls. This is a separate prototype, not a change to
the released `txl` CLI. See the [complete follow-up
results](../research/benchmarks/extended-clock-summary.json).
