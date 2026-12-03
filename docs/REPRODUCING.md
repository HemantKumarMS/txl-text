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
| Source-conditioned event prediction and message grouping | [Calculated comparison](../research/benchmarks/conversation-summary.json), [development results](../research/benchmarks/conversation-development-results.json), [holdout results](../research/benchmarks/conversation-holdout-results.json), [holdout manifest](../research/benchmarks/conversation-holdout-manifest.json) |
| Reversible wavelet screen and extended clock formats | [Clock lane experiments](../research/benchmarks/clock-wavelet-screen.json), [combined comparison](../research/benchmarks/extended-clock-summary.json) |

## Conversation experiment

The experiment treats a recurring, normalized header field as a proxy for a
source, not as a verified connection or session ID. It tests a global
last-successor predictor, the same predictor with separate state per source,
and stable grouping of message rows by source. The decoder recovers the
grouping from header fields already in the archive; no extra per-row IDs are
stored. Only the message stream changes, and each archived candidate is
expanded and compared byte for byte with the input.

The four full development logs overlap with LogPrism's published benchmark.
Those ratios are estimates, not measured LogPrism archives. HPC and
HealthApp are independent 2 MiB-or-smaller prefixes selected before testing
this model. Compare against the smallest **released** TXL candidate per file,
not just the shared typed layout. The experiment uses its own `TXC1` archive
magic; it does not add a mode to the released `txl` CLI.

```powershell
$holdouts = @(python .\research\tools\benchmark_inputs.py --conversation --fetch)
if ($LASTEXITCODE -ne 0) { throw 'Holdout verification failed' }
$full = $retained | Where-Object { (Split-Path (Split-Path $_) -Leaf) -eq 'full-loghub' }
python -m research.tools.compare_conversations $full --json .\rerun\conversation-development-results.json
python -m research.tools.compare_conversations $holdouts --json .\rerun\conversation-holdout-results.json
python .\txl.py bench $holdouts --transform template-delta --transform header-columns-typed --json .\rerun\conversation-holdout-baselines.json
python .\research\tools\summarize_conversations.py --runs .\rerun
```

For the wavelet screen, the three methods share the input clock lane,
exception flags, framing, and LZMA2 settings. The screen measures individual
clock lanes, not complete archives. The second stage only adds ordinary
deltas for bracket-ended clocks and comma-separated milliseconds, with
exceptions preserved literally. These two forms informed development
on Proxifier and ZooKeeper; the original holdouts remain unchanged.

```powershell
$clock = $full | Where-Object { (Split-Path $_ -Leaf) -in 'Proxifier.log','Zookeeper.log' }
$wave = $full | Where-Object { (Split-Path $_ -Leaf) -in 'Proxifier.log','Linux.log','Zookeeper.log' }
python -m research.tools.compare_clock_wavelets $wave --json .\rerun\clock-wavelet-screen.json
python -m research.tools.compare_conversations $clock --extended-clocks --json .\rerun\extended-clock-development-results.json
python -m research.tools.compare_conversations $holdouts --extended-clocks --json .\rerun\extended-clock-holdout-results.json
python .\research\tools\summarize_conversations.py --extended --runs .\rerun
```

The first-stage grouping model saved 4,209 bytes on Proxifier. Both Haar
variants lost to ordinary deltas on all three clock lanes. Extending the
ordinary delta model and retaining the best archive per file gave:

| Full log | Previous TXL | Best prototype | Improvement |
|---|---:|---:|---:|
| Apache | 77,431 B | 77,431 B | None |
| Linux | 63,831 B | 63,831 B | None |
| Proxifier | 88,768 B | 83,670 B | 5.7% |
| ZooKeeper | 74,545 B | 70,247 B | 5.8% |
| Total | 304,575 B | 295,179 B | 3.1% |

That total is about 1.2% below the 298,809 bytes implied by LogPrism's
published ratios, not a head-to-head win. On the two frozen holdouts, the
best prototype saved only 4 bytes in total compared with the best released
TXL candidates. In particular, the typed-only baseline on HealthApp was
not the smallest released candidate: the older template-delta mode won.

## Exact PNG storage experiment

These are complete storage sizes for **the original PNG file**, not just
its pixels. The experiment retains non-IDAT bytes and the original IDAT
chunk boundaries. It records a zlib or Pillow encoder recipe only if replay
matches the original compressed stream exactly. The filtered-scanline and
raster variants then use XZ, lossless WebP, or TXL's pixel predictor as
internal storage. The exported PNG is checked byte for byte, including its
original metadata and chunk layout. A file with no matching recipe can
fall back to released TXL raw mode or remain unchanged.

On the nine [frozen Pillow fixtures](../research/benchmarks/png-holdout-manifest.json),
the best TXL variant or the unchanged original came to 72,058 bytes, versus
74,121 bytes for the smallest measured external result per file (2.8% less).
TXL won six, tied one, and lost two. Of the six wins, five used PNG replay
with WebP as an internal payload, and one used released TXL raw DEFLATE.
On the eight deliberately controlled development inputs, the same comparison
was 936,018 versus 1,253,961 bytes (25.4% less). This small, mostly 8-bit
corpus does not establish a world best. In particular, recipe-based
reconstruction depends on the replay encoder producing the same bytes,
which has only been verified with the versions in these reports.

Use Pillow and NumPy as recorded in the results, the [7-Zip 26.06
standalone CLI](https://github.com/ip7z/7zip/releases/tag/26.06), and
the [Preflate v0.7.6](https://github.com/microsoft/preflate-rs/tree/v0.7.6)
utility (build with `cargo build --locked --release -p preflate_util`).
Preflate runs with its round-trip verifier and reports both its full
container size and the no-transform Zstandard size control at level 14.
Stock ZIP, 7z, XZ, and TXL candidates are individually decoded and compared
against the original. `store` is the original file with zero wrapper bytes.

```powershell
$manifest = Get-Content .\research\benchmarks\png-holdout-manifest.json -Raw | ConvertFrom-Json
$dir = New-Item -ItemType Directory -Force .\compression-lab-inputs\png-holdout
$holdouts = foreach ($source in $manifest.files) {
    $file = Join-Path $dir.FullName (Split-Path $source.path -Leaf)
    if (-not (Test-Path -LiteralPath $file)) {
        curl.exe -fsSL -o $file ($manifest.base_url + $source.path)
        if ($LASTEXITCODE -ne 0) { throw 'PNG fixture download failed' }
    }
    if ((Get-Item -LiteralPath $file).Length -ne $source.input_bytes -or
        (Get-FileHash -LiteralPath $file).Hash -ine $source.sha256) { throw 'PNG fixture hash mismatch' }
    $file
}
$photoDir = New-Item -ItemType Directory -Force .\compression-lab-inputs\image-pilot
$photo = Join-Path $photoDir.FullName 'nasa-blue-marble.jpg'
if (-not (Test-Path -LiteralPath $photo)) {
    curl.exe -fsSL -o $photo 'https://images-assets.nasa.gov/image/as17-148-22727/as17-148-22727~small.jpg'
    if ($LASTEXITCODE -ne 0) { throw 'NASA fixture download failed' }
}
# Set $sevenZip and $preflate to the paths of 7za.exe and preflate_util.exe.
python -m research.tools.compare_png_archives --photo $photo --7zip $sevenZip --preflate $preflate --json .\rerun\png-archive-replay-development.json
python -m research.tools.compare_png_archives $holdouts --7zip $sevenZip --preflate $preflate --json .\rerun\png-archive-holdout.json
python -m research.tools.summarize_png_archives --reports .\rerun
```

See the [calculated comparison](../research/benchmarks/png-archive-summary.json),
[development runs](../research/benchmarks/png-archive-replay-development.json),
and [holdout runs](../research/benchmarks/png-archive-holdout.json).

The [JPEG XL follow-up](../research/benchmarks/png-jpegxl-comparison.json)
keeps the same metadata and PNG replay instructions but tries a JPEG XL
raster payload at lossless distance 0 and efforts 7, 9, and 10. It keeps
WebP and earlier methods in the comparison. The script checks the original
SHA-256 and confirms the previous TXL candidate sizes reproduce before
adding any new result. It decodes every new archive and compares the
complete PNG with the input.

JPEG XL brought the 359,174-byte NASA test PNG down to 191,425 bytes
(46.7% smaller), versus 215,186 bytes with WebP as the internal payload.
On the nine frozen files, selection across all TXL variants or the original
totaled 68,917 bytes, 7.0% below the best external result per file. JPEG XL
replaced the earlier winner on four holdout files; WebP still won on the
synthetic interface and did better than JPEG XL on the synthetic gradient.

```powershell
# Set $jpegXLTools to the directory containing cjxl.exe and djxl.exe from libjxl v0.13.0.
python -m research.tools.compare_png_jpegxl $holdouts --photo $photo --jpeg-xl-tools $jpegXLTools --json .\rerun\png-jpegxl-comparison.json
```

### Predicting a PNG from traces of an earlier JPEG

The [next experiment](../research/benchmarks/png-jpeg-predictor-comparison.json)
tries treating a JPEG as a predictor rather than as the stored output image.
It looks for repeated quantization patterns in the PNG's luma DCT coefficients
and optionally inverts the approximate smoothing from JPEG chroma upsampling.
It stores the new JPEG prediction, **all** of the RGB corrections, and the same
PNG reconstruction data. The decoder does not estimate the JPEG settings or
run the optimization; it decodes the stored prediction and applies the exact
correction before replaying the PNG. The original source JPEG is not used by
the PNG-only encoder. The distinct source-assisted NASA trial is a reference
only, not part of the PNG-only comparison.

The NASA test PNG fell from 359,174 bytes to 65,471 bytes (81.8% smaller)
with exact original PNG recovery, versus 191,425 bytes with the earlier
JPEG XL payload. A [layout control](../research/benchmarks/png-jpegxl-layout-comparison.json)
measured JPEG XL effort 11 with a 30-second per-file limit, plus three
reversible layouts at effort 10. Standard effort 11 did not complete on
the NASA test within that limit. The transposed candidate took 191,250 bytes.

Estimating JPEG quantization history from pixels is
[prior work](https://www.ipol.im/pub/art/2022/399/); using these particular
signals for exact PNG archival is a research prototype, not a novelty or
world-best claim. JPEG decoder rounding and PNG encoder replay have only
been verified in the tested software environment. The `txl` source CLI uses
the PNG-only WebP and JPEG-residual candidates with the optional `png`
dependencies. JPEG XL, layout search, and source-assisted results remain
research-only. The CLI adds its own integrity and codec-version header,
so its archive sizes are slightly larger than the prototype results.

```powershell
python -m research.tools.compare_png_layouts $holdouts --photo $photo --jpeg-xl-tools $jpegXLTools --json .\rerun\png-jpegxl-layout-comparison.json
python -m research.tools.compare_png_predictors $holdouts --photo $photo --json .\rerun\png-jpeg-predictor-comparison.json
$photos = Get-Content .\research\benchmarks\png-predictor-photo-manifest.json -Raw | ConvertFrom-Json
$dir = New-Item -ItemType Directory -Force .\compression-lab-inputs\png-predictor-photo-holdout
foreach ($source in $photos.files) {
    $target = Join-Path $dir.FullName $source.name
    if (-not (Test-Path -LiteralPath $target)) {
        curl.exe -fsSL -o $target ($photos.base_url + $source.name)
        if ($LASTEXITCODE -ne 0) { throw 'Photo fixture download failed' }
    }
}
python -m research.tools.compare_png_predictors --fresh-dir $dir.FullName --jpeg-xl-tools $jpegXLTools --json .\rerun\png-jpeg-predictor-photo-holdout.json
```

The [fresh photo comparison](../research/benchmarks/png-jpeg-predictor-photo-holdout.json)
uses [three pinned JPEG-derived PNGs](../research/benchmarks/png-predictor-photo-manifest.json)
to test generalization within that source class, not across all PNGs.
The predictor won on two photos and the third kept JPEG XL. The total
was 47,295 bytes versus 126,118 bytes for the best non-predictor archives
tested (62.5% smaller). On the older mixed nine-file holdout, only
`hopper.png` benefited from the new predictor. The archived results retain
the losses on gradients, interface graphics, and noise rather than presenting
JPEG prediction as the default for all PNGs.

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
