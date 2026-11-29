# DGTBible-Audio

This repository hosts prerecorded verse narration for DGTBible.

[Main DGTBible GitHub repository](https://github.com/darethehair/DGTBible) · [Open the DGTBible PWA](https://darethehair.github.io/DGTBible/)

## Optional narrator ZIP downloads

**[Download Darren’s complete NT narrator ZIP](https://github.com/darethehair/DGTBible-Audio/releases/download/darren-nt-v1/darren-nt.zip)** · [SHA-256 checksum](https://github.com/darethehair/DGTBible-Audio/releases/download/darren-nt-v1/darren-nt.zip.sha256)

In DGTBible v0.102 or newer, open **Offline audio → Personal narrators**, then select the ZIP under **Import narrator ZIP**. Importing the package saves a local copy in that browser. Darren remains available for ordinary playback in hosted slot 03.

See [Releases](https://github.com/darethehair/DGTBible-Audio/releases) for published ZIPs and the [narrator package format](https://github.com/darethehair/DGTBible/blob/main/docs/narrator-package-v1.md) for compatibility details. Maintainers can run the **Publish optional narrator ZIP** workflow for any hosted slot. Release assets are published separately from the streaming library.

## Generate verse recordings with Pocket TTS

Install the [DGT PocketTTS generator](tools/dgt-pocket-1.4.2/README.txt).

### Extract the reviewed NT data

Download [DGTBible-v0.93-reviewed-nt-data.zip](https://github.com/darethehair/DGTBible/releases/download/v0.93-reviewed-nt/DGTBible-v0.93-reviewed-nt-data.zip). The commands below assume you saved it in `~/Downloads` on Linux. Adjust the archive path if needed.

```bash
export DGT_SOURCE="$HOME/dgtbible-nt-source"
mkdir -p "$DGT_SOURCE"
unzip "$HOME/Downloads/DGTBible-v0.93-reviewed-nt-data.zip" -d "$DGT_SOURCE"
ls "$DGT_SOURCE/data/books.json"
(cd "$DGT_SOURCE" && sha256sum -c baseline/v0.93-reviewed-nt.sha256)
```

`DGT_SOURCE` points to the directory **containing** `data/`. Reuse it as `--source "$DGT_SOURCE"` in generation and packaging commands. Run the `export` line again in each new terminal.

From the [generator directory](tools/dgt-pocket-1.4.2/) with its Python environment active, start with a preset voice:

```bash
python dgt_pocket.py --source "$DGT_SOURCE" --output ./my-audio \
  generate 'John 1:1' --slot 01 --voice paul --bitrate 24
```

The generator writes `my-audio/slot-01/John/001/001.opus` directly, using FFmpeg internally. Run `python dgt_pocket.py voices` for preset names. The public preset weights are available without signing in to Hugging Face.

For a cloned voice, use a WAV sample you have permission to clone. Accept Kyutai’s model terms and authenticate with a Hugging Face read token to access the cloning-enabled weights. The WAV is the voice prompt. The generated verse is still Opus. [Kyutai model access](https://huggingface.co/kyutai/pocket-tts)

```bash
python dgt_pocket.py --source "$DGT_SOURCE" --output ./my-audio \
  generate 'John 1:1' --slot 03 --voice ./my-voice.wav \
  --model english_2026-10 --bitrate 24
```

You can also pass a Pocket TTS `.safetensors` voice export with the model it was created for. Add `--dry-run` to check the selected Scripture and text without generating audio.

### Choose a Scripture range

| Selection | Records |
| --- | --- |
| `'John 1:1'` | One verse |
| `'John 1:1-10'` | One verse range |
| `'John 1'` | One chapter |
| `'John 1-3'` | Multiple chapters |
| `'John'` | One book |
| `'John 1:1-10, Romans 1:5'` | Multiple selections |
| `'NT'` | The whole New Testament |

The same selection syntax works with `package`. If another tool produces WAV recordings, encode each verse to Ogg Opus before packaging. [Pocket TTS project and CLI guide](https://github.com/kyutai-labs/pocket-tts)

## Make your own narrator ZIP

A package can contain a single verse, a book, or a complete narrator library. You can make and import one locally without a GitHub account or an upload.

- **If you already use the DGT PocketTTS generator (v1.4.2 or newer):** use its `package` command to bundle existing verified recordings. See the [generator export example](https://github.com/darethehair/DGTBible/blob/main/docs/narrator-package-v1.md#generator-export) for the command and options.
- **If you make recordings with another tool:** create an Ogg Opus file per verse, with paths like `John/001/001.opus`. Add a `manifest.json` at the ZIP root with a unique `personal-` narrator ID, display name, corpus version, text layer, and the SHA-256 checksums of each recording and its exact DGT source verse. The [package format](https://github.com/darethehair/DGTBible/blob/main/docs/narrator-package-v1.md) has a manifest example and checksum rules.

Start with one or two verses and import the ZIP under **Offline audio → Personal narrators**. Reuse the same narrator ID to add more verses to that library.

## Licensing

- **Original repository code**, including the standalone DGT PocketTTS generator and packaging tools, is available under the [MIT License](LICENSE).
- **Original project documentation** is available under [Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/) (CC BY 4.0). Credit **DGTBible contributors** and link to this repository when reusing it.
- **Darren’s finished New Testament recordings**, including the narrator ZIP, may be streamed, downloaded, imported into DGTBible, and kept for personal, noncommercial listening. This permission covers those uses. Redistribution, commercial use, adaptation, and voice cloning require separate permission where applicable.
- **Paul, Anna, and Greek transliteration recordings** are available through the app. This repository has not assigned those recordings a general redistribution or adaptation license.
- **Voice and source credits** appear under their own terms. The recordings were generated with [Kyutai’s Pocket TTS](https://github.com/kyutai-labs/pocket-tts). Kyutai identifies Paul and Anna as VCTK speakers p259 and p228, respectively. [Kyutai’s voice mapping](https://github.com/kyutai-labs/pocket-tts/blob/main/pocket_tts/utils/utils.py) · [University of Edinburgh CSTR VCTK Corpus](https://datashare.ed.ac.uk/handle/10283/3443)
- **Scripture and source data** are credited in the [main DGTBible license section](https://github.com/darethehair/DGTBible#licensing).

## Hosted audio maintenance

Publish 24 kbps Opus recordings under `dgt-audio-24k/slot-NN/Book/CCC/VVV.opus`. Use the canonical English book name and three digits for the chapter and verse. The slots are 01 English male, 02 English female, 03 Darren, and 04 experimental Greek transliteration.

GitHub Pages builds [availability.json](https://darethehair.github.io/DGTBible-Audio/dgt-audio-24k/availability.json) from the `.opus` files in the deployment. Keep branch-based Pages with Jekyll enabled so pushes that add or remove recordings update the manifest in the same deployment. DGTBible refreshes the small inventory independently of its own deployment. The schema is `{"version":1,"files":["slot-02/John/001/001.opus"]}` with paths relative to the audio base URL.

To export the browser inventory directly from the native generator’s per-slot SQLite manifests, run `python3 scripts/export-availability.py dgt-audio-24k -o /tmp/availability.json`. The export includes registered recordings whose files are present. The deployed inventory is generated by Pages from the published files.
