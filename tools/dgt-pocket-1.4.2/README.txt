DGT PocketTTS verse generator v1.4.2
==================================

This standalone Linux utility reads the reviewed DGT New Testament and
writes individual mono Opus or WAV recordings. Anna is the default voice and
slot 02 is the default output slot. There is no server or deployment step.

Install
-------
Unzip into /data/tts-lab, outside DGTBible. If upgrading, activate your
existing environment. Dependencies, model revision and model cache are
the same as v1.1.0. For a fresh installation: Use Python 3.12 and an FFmpeg build with libopus.
Python 3.12.14 and FFmpeg 7.1.5 were used for local verification.

    sudo apt install python3 python3-venv ffmpeg unzip
    cd dgt-pocket-1.4.2
    python3 -m venv .venv
    . .venv/bin/activate

For a CPU-only machine or an initial CPU installation:

    python -m pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu
    python -m pip install -r requirements.txt

To benchmark CPU and CUDA in the same environment, use the CUDA build
instead of the first CPU pip command, in a fresh venv. Check nvidia-smi
and use an NVIDIA driver compatible with the chosen PyTorch CUDA wheel.
PyTorch 2.8.0 offers cu128 for a compatible Linux driver:

    python -m pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cu128
    python -m pip install -r requirements.txt
    python -c 'import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())'

A CUDA-enabled PyTorch still supports CPU profiles. The pinned PocketTTS
package is 4.0.1 and NumPy is 2.2.6. CPU INT8 uses PocketTTS's built-in
PyTorch quantization path. It does not require torchao. The first real
run needs internet access to obtain the pinned model, tokenizer and voice
conditioning. PocketTTS can fall back from gated full weights to its
public preset-voice weights. If required assets cannot be fetched, the
utility reports a startup error. Cached upstream assets can be reused.

    https://pytorch.org/get-started/previous-versions/
    https://github.com/kyutai-labs/pocket-tts#running-on-gpu

Source and examples
-------------------
Use a clean copy of the v0.93-reviewed-nt baseline. The utility checks
chapter bytes against the bundled SHA-256 manifest and reads the selected textual layer for speech. If a selected chapter differs, it stops before
generation. An extracted copy of the reviewed tag in another directory
also works. The output root must be separate from the input checkout.

    export DGT_SOURCE=/data/path/to/your/DGTBible
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1:1' --dry-run
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1:1-10'
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1'
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1-3'
    python dgt_pocket.py --source "$DGT_SOURCE" generate John
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1:1-10, Romans 1:5'
    python dgt_pocket.py --source "$DGT_SOURCE" generate NT --dry-run
    python dgt_pocket.py voices

Remove --dry-run from the NT example only when you deliberately want all
7,939 reviewed verses. A dry run checks and prints the text and destination
without creating audio or loading a model. It does not inspect existing
outputs. Named voices are passed to PocketTTS's preset resolver. A preset
must have conditioning for the pinned English checkpoint. Check its terms
before publishing recordings. An unavailable preset fails at startup.

The target for John 1:14 is audio/slot-02/John/001/014.opus. Slot 01 is
English male, 02 English female, 03 custom, and 04 Greek. Use --slot 03 for a custom narrator. Each slot is pinned to its voice and
model revision. Use a separate output root for an alternate narrator in
an occupied slot.

Custom voices
-------------
Use a local .safetensors PocketTTS conditioning state compatible with the
pinned English model, or a local .wav voice prompt. Use recordings you have
permission to clone. For a WAV prompt, accept Kyutai's terms and authenticate
to Hugging Face so PocketTTS can load its cloning-enabled weights:
https://huggingface.co/kyutai/pocket-tts

    python dgt_pocket.py --source "$DGT_SOURCE" \
      --output /data/DGTBible-Audio/dgt-audio-24k generate 'John 1:1' \
      --slot 03 --voice "/data/voices/narrator.safetensors" --bitrate 24

A WAV file can be supplied in the same way. Use a short, clean clip of one
speaker. PocketTTS conditions on the prompt once per worker. The generator
records the voice file SHA-256 in the slot and verse manifests. Renaming an
identical file is safe. A re-encoded WAV, exported state, or any other change
to the file bytes is a different identity and requires a fresh slot or
output root. A dry run validates the path and prints the SHA-256 without
loading the model. File contents are decoded when actual generation starts.

Model selection for custom voices
---------------------------------
Canned voices and existing commands keep the english_2026-01 default.
Use --model english_2026-10 for a custom state exported with the default
English model of PocketTTS 4.0.1. A voice state must match its model.

For an isolated test outside the published audio library:

    python dgt_pocket.py --source "$DGT_SOURCE" \
      --output /data/tts-lab/october-test generate 'John 1:1' \
      --slot 03 --bitrate 24 --model english_2026-10 \
      --voice "/data/tts-lab/voices/narrator.safetensors"

A slot created with the January model cannot be reused with October,
even with --force. Keep or move the old slot separately before starting
a fresh October slot. The model and weights are recorded in the manifest.

Performance and benchmark
-------------------------
Each spawned worker loads one model and one voice state and reuses them.
Version 1.4 removes the previous single-worker CUDA policy. Each process
has independent CUDA and model state, so VRAM and host RAM increase with
worker count. CUDA defaults to one intra-op CPU thread per worker and
PyTorch uses one inter-op thread. CPU thread counts respect CPU affinity.
CUDA still requires nonquantized inference. Each worker checks its actual
device. The parent process alone publishes recordings and writes manifests
under the existing exclusive slot lock.

PocketTTS 4.0.1 exposes single-text generation. Its inference and voice
state initialize with batch size 1, with per-utterance EOS and decoder
state. Combining verses into one utterance would change prosody and would
need audio alignment to produce independent files. This release retains
one inference call per verse and uses independent processes to overlap work.

Warm the model cache with a short test first. Stop other GPU-heavy work
for a fair comparison. This command runs the same chapter at 1, 2, 4,
and 8 workers, with one CPU thread per worker and 24 kbps mono Opus:

    bench_dir=$(mktemp -d)
    python dgt_pocket.py --source "$DGT_SOURCE" \
      benchmark 'John 1' --voice paul --cuda-workers 1 2 4 8 \
      --cuda-threads 1 --bitrate 24 --report "$bench_dir/cuda.json"

To test a custom narrator, replace --voice paul with the custom voice file
and add --model english_2026-10 if that matches its exported state. Try
1, 2, and 4 first if memory is tight. An 8-worker run may run out of VRAM
or host RAM without improving speed. The benchmark writes audio to
automatically removed temporary directories, independently of --output.
Only the JSON report persists. Reported wall time includes startup,
synthesis, encoding, verification and worker shutdown. Real-time factor
is total encoded audio seconds divided by wall seconds. Peak worker VRAM
is the highest sampled sum of active benchmark workers' memory from
nvidia-smi, approximately every 200 ms plus query overhead. It excludes
other processes and can miss brief spikes. If process memory cannot be
measured, the report shows unavailable rather than zero.

Use --cpu-only for CPU-only comparisons. For normal generation, pass
--device cuda --workers N --threads 1 --bitrate 24 or use --benchmark-report
with the matching host, voice and model. Listen to a few clips from the
winning configuration first. This release was fixture-tested with multiple
workers. Actual CUDA throughput and VRAM were unavailable in the workspace.

Resuming with pinned weights
---------------------------
Existing slots use the exact weight bundle recorded in their manifest.
A public-weight slot keeps using that bundle even when signed in to
Hugging Face. A slot that used cloning-enabled weights requires access to
that same bundle. New slots keep PocketTTS's normal weight selection.
No manifest migration or separate cache is required.

Corrections, resume and listening copies
-----------------------------------------
Copy corrections.example.json to your own file. Change its version when
you revise it, and add string-to-string entries under replacements.
Matching is case-sensitive and uses whole-word boundaries. Longer phrases
take precedence and replacements are applied once to the spoken copy.
Pass --corrections /path/to/file.json before the subcommand. The original
DGT text and its source checksum are retained separately. When the spoken
text changes, the affected recordings are regenerated. Unaffected existing
recordings retain their original dictionary version and hash.

Rerun the same command to resume. A prior file is skipped only if the
manifest's source and spoken hashes, recorded size and audio SHA-256 match.
Each new file is validated as decodable mono Opus before atomic publication.
The per-slot manifest.sqlite3 records model and voice assets, source and
audio checksums, dictionary version and hash, duration and runtime details.
Keep it together with the audio directory. The slot lock prevents two
generator runs from publishing into the same slot at once. A hard kill may
leave a .staging-* directory. It is never used to validate a recording.
Counters and durations in the terminal refer to the current selection.
If any verse failed, the command exits nonzero.

    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1:1-10' --regenerate 'John 1:4-5'
    python dgt_pocket.py --source "$DGT_SOURCE" generate 'John 1:1' --force
    python dgt_pocket.py --source "$DGT_SOURCE" combine 'John 1' --file john-001-listening.opus
    python dgt_pocket.py --source "$DGT_SOURCE" combine John --file john-listening.opus

Use the same corrections file for combine. It stops if any recording has
changed, is absent or is corrupt. It decodes verses in selection order
and re-encodes one listening copy. This produces a seamless container and
leaves the individual Opus files intact. Keep listening copies outside the
verse slot. Combined audio is for review, so expect an additional lossy
encode. The default per-verse format is mono Opus at a 32 kbps constrained
variable target. Check sound quality and target browser support.

Verification
------------
All requested selection forms and the 260 protected chapter hashes were
verified. With a fixture synthesizer and real FFmpeg, the development
tests covered parallel processing, Opus validity, skip, deliberate
regeneration, corrupt-file repair, wrong-voice rejection and combination.
Version 1.3.0 was tested with canned and custom voice fixtures, real Opus
encoding, multiple workers, slot checksum mismatch rejection, and resume
and regeneration of a canned recording made with 1.2.0. A real PocketTTS
run was blocked by HTTP 403 while fetching weights. CUDA was unavailable
in the test environment.
The pinned real PocketTTS and CPU PyTorch dependencies installed. Real
Anna synthesis could not start because the workspace proxy denied access
to the Hugging Face weights. No complete NT recording was generated.

Encoding and listening comparison
---------------------------------
The default remains mono Opus at a 32 kbps constrained VBR target. Use
--bitrate 16, 24, 32, 48 or 64 for Opus, or --format wav for uncompressed
mono float32 PCM WAV at the model's sample rate. WAV does not take --bitrate.

    python dgt_pocket.py --source "$DGT_SOURCE" compare 'John 1:1-5' --directory "/data/tts-lab/anna-bitrate-test"
    python dgt_pocket.py --source "$DGT_SOURCE" --output "/data/tts-lab/dgt-audio-24k" generate 'John 1:1' --bitrate 24
    python dgt_pocket.py --source "$DGT_SOURCE" --output "/data/tts-lab/dgt-audio-wav" generate 'John 1:1' --format wav

Compare uses one model and one synthesis per verse. It saves the original
WAV plus 16, 24 and 32 kbps Opus variants encoded from the exact same PCM.
Each verse appears under its book/chapter path with names such as 001.wav,
001-16k.opus, 001-24k.opus and 001-32k.opus. Use a new directory outside your
permanent audio root and slots. The comparison manifest records the codec,
settings, duration, file size and checksum per variant. --device cuda works
for compare if CUDA synthesis works for your installed PocketTTS.

The permanent per-slot manifest records encoding per verse. Verified v1.0
rows receive their known 32 kbps settings when encountered. Existing slots
keep their original encoding. Use a different output root to change
bitrate or format. This keeps archived recordings and manifests consistent.
Combine accepts either source format and retains its 32 kbps Opus listening
output. Types, bitrates, manifest fields, legacy skip, and byte-identical
decoded comparison re-encodes were tested with a fixture and real FFmpeg.

Textual layers
--------------
generate accepts --text-layer {dgt,transliteration,greek,literal}. Slots
01 through 03 default to dgt. Slot 04 defaults to transliteration.
Transliteration joins the protected chapter's stored alignment.translit
token text and each token's trailing punctuation and spacing. It preserves
Unicode, including ē and ō, as stored. Greek and literal are read from
their original verse fields. A dry run prints the exact string passed to
PocketTTS after applying any chosen pronunciation corrections.

    python dgt_pocket.py --source "$DGT_SOURCE" --output /data/tts-lab/dgt-audio generate 'John 1:1' --slot 04 --dry-run
    python dgt_pocket.py --source "$DGT_SOURCE" --output /data/tts-lab/dgt-audio generate 'John 1:1' --slot 04 --device cuda
    python dgt_pocket.py --source "$DGT_SOURCE" --output /data/tts-lab/dgt-literal generate 'John 1:1' --text-layer literal --dry-run

The checkpoint remains English PocketTTS. Greek script is passed through
as supplied, and its synthesis and pronunciation are unverified. The
new option does not install Greek model weights.

Each slot is pinned to one text layer, in addition to its existing voice,
model and encoding settings. Legacy manifests are treated as DGT and
their recognized rows are annotated without requiring regeneration.
Use a separate output root to try a different layer in the same slot.
Combine uses the same slot defaults and checks the selected layer.
Compare and benchmark also accept --text-layer and default to dgt.

Export a DGTBible narrator ZIP
-----------------------------
Use a stable personal ID. Reuse it for incremental packages made from the
same narrator and text layer. The package command reads saved recordings
and verifies them against the slot manifest. It does not synthesize audio.

    python dgt_pocket.py --source "$DGT_SOURCE" \
      --output /data/DGTBible-Audio/dgt-audio-24k package 'John' \
      --slot 03 --narrator-id personal-example --name "Example narrator" \
      --file /data/tts-lab/example-john.zip

Missing verses are omitted so partial libraries can be packaged. Open
Offline audio → Personal narrators in DGTBible and select the ZIP.
