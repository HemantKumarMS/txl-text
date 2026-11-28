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

[Research paper](PAPER.md) | [Calculated comparisons](benchmark-summary.json)

Use the frozen public inputs, without normalizing newlines or changing encodings.
`benchmark_inputs.py` checks the input size and SHA-256 from the saved report
and fetches missing files only when requested. It prints verified paths.

```powershell
$files = @(python .\benchmark_inputs.py --fetch)
if ($LASTEXITCODE -ne 0) { throw 'Corpus verification failed' }
$mac = $files | Where-Object { (Split-Path $_ -Leaf) -eq 'Mac.log' }
$retained = $files | Where-Object { $_ -ne $mac }
$ablation = $files | Where-Object {
    (Split-Path $_ -Leaf) -in 'Apache_2k.log','HDFS_2k.log','OpenSSH_2k.log','Spark_2k.log','Apache.log','OpenStack.log'
}

New-Item -ItemType Directory .\rerun
python .\txl.py bench $retained --transform template-delta --transform header-columns-joint --json .\rerun\joint-benchmark-results.json
python .\txl.py bench $mac --transform template-delta --transform header-columns-joint --json .\rerun\joint-mac-holdout-results.json
python .\txl.py bench $files --transform header-columns-typed --no-transform-fallbacks --json .\rerun\typed-benchmark-results.json
python .\compare_joint_orders.py $ablation --json .\rerun\joint-order-results.json
python .\summarize_benchmarks.py --runs .\rerun
```

Without `--runs`, the summary command uses the checked-in trial reports.
Input ordering does not affect per-file archives. Timing varies by machine
and load. All current trial reports contain input hashes and complete sizes.

| Study stage | Evidence |
|---|---|
| Initial case masks, bit/octal/hex planes, line predictors, and decimal templates | [Raw trials](benchmark-results.json) |
| LogShrink reproduction at a pinned revision, with restoration overhead shown separately | [Raw comparison](logshrink-comparison-results.json), [Windows adapter](compare_logshrink.py), [build patch](logshrink-environment.patch), [compatibility header](logshrink-windows.hpp) |
| Standalone IPv4 model and earlier holdouts | [Raw trials](ipv4-benchmark-results.json), [holdout provenance](compression-lab-inputs/ipv4-holdout/manifest.json) |
| Prior TXL vs. LogFold and LogPrism ratios | [Raw TXL trials](txl-full-loghub-results.json), [paper-derived estimates](logfold-logprism-comparison.json) |
| Apache-specific prototypes before integration | [Historical clock, recency, and dictionary ablations](apache-exploratory-results.json) |
| Joint IPv4 and decimal model | [Raw trials](joint-benchmark-results.json), [Mac holdout](joint-mac-holdout-results.json), [dictionary-order ablation](joint-order-results.json) |
| Joint model plus clock prediction | [Raw trials](typed-benchmark-results.json), [calculation code](summarize_benchmarks.py) |

### Historical LogShrink comparison

The [historical report](logshrink-comparison-results.json) used Windows, Python
3.12.10, [w64devkit 2.11.0](https://github.com/skeeto/w64devkit/releases/tag/v2.11.0),
and [7-Zip's `7zr.exe`](https://www.7-zip.org/download.html). Its Python
dependencies were NumPy 1.26.4, pandas 2.2.3, SciPy 1.12.0, scikit-learn 1.4.2,
python-Levenshtein 0.25.1, textdistance 4.2.1, and tqdm 4.64.0.
With that environment active and `g++` and `7zr.exe` available, the equivalent
build and invocation are:

```powershell
git clone https://github.com/IntelligentDDS/LogShrink.git .\LogShrink
git -C .\LogShrink checkout --detach 59ce49434eec06c709c7e16027a46214a6c37961
$patch = (Resolve-Path .\logshrink-environment.patch).Path
$shim = (Resolve-Path .\logshrink-windows.hpp).Path
git -C .\LogShrink apply $patch
Push-Location .\LogShrink\python_compression\parser
g++ -g -std=c++11 -include $shim .\main.cpp .\template.cpp .\LengthSearch.cpp '-Wl,--stack,67108864' -o .\THULR.exe
Pop-Location
$logs = $retained | Where-Object { $_ -like '*.log' -and $_ -notmatch 'ipv4-holdout' }
python .\compare_logshrink.py --checkout .\LogShrink --seven-zip (Get-Command 7zr.exe).Source --diagnostics .\rerun\logshrink --report .\rerun\logshrink-comparison-results.json $logs
```

Different 7-Zip versions can change archive bytes. The study distinguishes
the bare archive from the package verified to recover the exact input.

## License

TXL is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY_NOTICES)
for the LogShrink patch. Benchmark inputs are fetched from their original
sources and are not redistributed here.
