# TXL: lossless compression for structured text and PNG

TXL is an experimental, single-file archiver for text and PNG images. It adds
reversible prediction to standard codecs. On the full LogHub Apache log,
the new typed mode produced **77,431 bytes**, **25.2% smaller** than prior TXL and
**50.8% smaller** than the best stock codec tested. It restored the original
5,135,876 bytes exactly. Across 12 logs, TXL's archives were **4.3% smaller**
than prior TXL and **39.5% smaller** than the best stock codec per file. The
new models did not improve the three prose and reference-text controls.

TXL is not a ZIP-compatible format. Use a `.txl` extension and keep the decoder.

## Install and use

TXL requires Python 3.10+. Install the [v0.2.0 GitHub release](https://github.com/HemantKumarMS/txl-text/releases/tag/v0.2.0)
with PNG support:

```powershell
python -m pip install "txl-text[png] @ https://github.com/HemantKumarMS/txl-text/releases/download/v0.2.0/txl_text-0.2.0-py3-none-any.whl"
txl pack example.log example.txl --best
txl unpack example.txl restored.log
txl pack picture.png picture.txl
txl unpack picture.txl restored.png
```

For a source checkout, use `python -m pip install ".[png]"` instead.
Omit `[png]` for dependency-free text and generic compression.

To try it without installing, run `python .\txl.py` instead of `txl` from the
checkout. If the installed command isn't on `PATH`, use `python -m txl_text`.
The original `compression_lab.py` still works from the checkout.

`pack` detects PNG from its signature and recognizes likely UTF-8 text;
otherwise it uses generic compression. Override detection with `--format
text`, `--format png`, or `--format raw`. `--best` tries more candidates
and can take longer. `unpack` detects the archive format from its header.
Neither command overwrites existing outputs, and existing `.txl` archives
still work.

The PNG backend competes against generic compression and verifies the entire
original PNG, including metadata. It falls back to generic compression if
it cannot replay the PNG or the specialized archive is not smaller. Other
image formats currently use generic compression. PNG replay may require
matching encoder and decoder builds on another machine; the archive records
the codec versions and checks SHA-256 before writing output. Use `--format
raw` when you need an archive independent of the optional image libraries.

## Reproduce the research

[Research paper](docs/PAPER.md) · [Benchmark summary](research/benchmarks/benchmark-summary.json) ·
[Reproduction guide](docs/REPRODUCING.md)

**Research follow-up:** [Source grouping and extended clock prediction](docs/REPRODUCING.md#conversation-experiment)
made the four development archives **3.1% smaller** than prior TXL. The two
held-out excerpts saved only four bytes total. These are experimental
results, not new modes in the released CLI.

## Repository layout

| Folder | Contents |
|---|---|
| [`src/`](src/) | Archive format, codecs, and `txl` CLI |
| [`tests/`](tests/) | Round-trip and regression tests |
| [`docs/`](docs/) | Research paper and reproduction instructions |
| [`research/`](research/) | Benchmark reports, analysis tools, and LogShrink adapter files |

To run the tests from a checkout:

```powershell
python -m pip install -e ".[png]"
python -m unittest -v
```

## License

TXL is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES)
for the LogShrink patch. Benchmark inputs are fetched from their original
sources and are not redistributed here.
