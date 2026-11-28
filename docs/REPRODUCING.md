# Reproduce the TXL experiments

Run these commands from the repository root with Python 3.10+ and PowerShell.
Install TXL first so the comparison tools can import it:

```powershell
python -m pip install -e .
```

Use the frozen public inputs without normalizing line endings or changing
encodings. The input tool checks size and SHA-256, fetches missing files only
when requested, and writes the verified paths to stdout. Downloaded inputs
stay in the ignored `compression-lab-inputs` folder.

```powershell
$files = @(python .\research\tools\benchmark_inputs.py --fetch)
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
python .\research\tools\compare_joint_orders.py $ablation --json .\rerun\joint-order-results.json
python .\research\tools\summarize_benchmarks.py --runs .\rerun
```

Without `--runs`, the summary command uses the checked-in trial reports.
Input ordering does not affect per-file archives. Timing varies by machine
and load. All current trial reports contain input hashes and complete sizes.

## Benchmark evidence

| Study stage | Evidence |
|---|---|
| Case masks, bit/octal/hex planes, line predictors, and decimal templates | [Raw trials](../research/benchmarks/benchmark-results.json) |
| LogShrink reproduction at a pinned revision, including restoration overhead | [Raw comparison](../research/benchmarks/logshrink-comparison-results.json), [Windows adapter](../research/tools/compare_logshrink.py), [build patch](../research/logshrink/logshrink-environment.patch), [compatibility header](../research/logshrink/logshrink-windows.hpp) |
| Standalone IPv4 model and earlier holdouts | [Raw trials](../research/benchmarks/ipv4-benchmark-results.json), [holdout provenance](../research/benchmarks/ipv4-holdout-manifest.json) |
| Prior TXL vs. LogFold and LogPrism ratios | [Raw TXL trials](../research/benchmarks/txl-full-loghub-results.json), [paper-derived estimates](../research/benchmarks/logfold-logprism-comparison.json) |
| Apache-specific prototypes before integration | [Historical clock, recency, and dictionary ablations](../research/benchmarks/apache-exploratory-results.json) |
| Joint IPv4 and decimal model | [Raw trials](../research/benchmarks/joint-benchmark-results.json), [Mac holdout](../research/benchmarks/joint-mac-holdout-results.json), [dictionary-order ablation](../research/benchmarks/joint-order-results.json) |
| Joint model plus clock prediction | [Raw trials](../research/benchmarks/typed-benchmark-results.json), [calculation code](../research/tools/summarize_benchmarks.py) |

## Historical LogShrink comparison

The [historical report](../research/benchmarks/logshrink-comparison-results.json)
used Windows, Python 3.12.10,
[w64devkit 2.11.0](https://github.com/skeeto/w64devkit/releases/tag/v2.11.0),
and [7-Zip's `7zr.exe`](https://www.7-zip.org/download.html). Its Python
dependencies were NumPy 1.26.4, pandas 2.2.3, SciPy 1.12.0, scikit-learn 1.4.2,
python-Levenshtein 0.25.1, textdistance 4.2.1, and tqdm 4.64.0.
With that environment active and `g++` and `7zr.exe` available, use `$retained`
from the corpus step above:

```powershell
git clone https://github.com/IntelligentDDS/LogShrink.git .\LogShrink
git -C .\LogShrink checkout --detach 59ce49434eec06c709c7e16027a46214a6c37961
$patch = (Resolve-Path .\research\logshrink\logshrink-environment.patch).Path
$shim = (Resolve-Path .\research\logshrink\logshrink-windows.hpp).Path
git -C .\LogShrink apply $patch
Push-Location .\LogShrink\python_compression\parser
g++ -g -std=c++11 -include $shim .\main.cpp .\template.cpp .\LengthSearch.cpp '-Wl,--stack,67108864' -o .\THULR.exe
Pop-Location
$logs = $retained | Where-Object { $_ -like '*.log' -and $_ -notmatch 'ipv4-holdout' }
python .\research\tools\compare_logshrink.py --checkout .\LogShrink --seven-zip (Get-Command 7zr.exe).Source --diagnostics .\rerun\logshrink --report .\rerun\logshrink-comparison-results.json $logs
```

Different 7-Zip versions can change archive bytes. The study distinguishes
the bare archive from the package verified to recover the exact input.
