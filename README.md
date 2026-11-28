# TXL: lossless compression for structured text

TXL is an experimental, single-file archive format for text logs. It adds
reversible field prediction to standard codecs. On the full LogHub Apache log,
the new typed mode produced **77,431 bytes**, **25.2% smaller** than prior TXL and
**50.8% smaller** than the best stock codec tested. It restored the original
5,135,876 bytes exactly. Across 12 logs, TXL's archives were **4.3% smaller**
than prior TXL and **39.5% smaller** than the best stock codec per file. The
new models did not improve the three prose and reference-text controls.

TXL is not a ZIP-compatible format. Use a `.txl` extension and keep the decoder.

## Install and use

TXL requires Python 3.10+ and has no runtime dependencies. The package is
named `txl-text` and installs the `txl` command. Download the wheel from
[GitHub Releases](https://github.com/HemantKumarMS/txl-text/releases), then run
`python -m pip install .\txl_text-0.1.0-py3-none-any.whl`. Alternatively,
install from source:

```powershell
git clone https://github.com/HemantKumarMS/txl-text.git
cd txl-text
python -m pip install .
txl pack example.log example.txl --best
txl unpack example.txl restored.log
```

To try it without installing, run `python .\txl.py` instead of `txl` from the
checkout. If the installed command isn't on `PATH`, use `python -m txl_text`.
The original `compression_lab.py` still works from the checkout.

`--best` tries the benchmarked size-first settings and keeps the smallest
verified archive. It can take minutes on large logs. For files such as PDFs,
use `--transform raw` to skip the text predictors. Neither command overwrites
existing outputs, and existing `.txl` archives still work.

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
python -m pip install -e .
python -m unittest -v
```

## License

TXL is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES)
for the LogShrink patch. Benchmark inputs are fetched from their original
sources and are not redistributed here.
