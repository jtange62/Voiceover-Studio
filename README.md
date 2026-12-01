# Voiceover Studio

Clone a consenting speaker's voice from a few minutes of recordings, then narrate YouTube explainer
scripts in that voice. Runs on your PC, in the browser or as a Windows desktop app.

## Start

Double-click `run.bat`, or:

```bash
uv run --extra local uvicorn app.main:app --port 8321
```

Then open http://localhost:8321.

## Desktop app (Windows)

Run `build.bat` to package the app as a normal Windows program with its own window:

```
dist\Voiceover Studio\Voiceover Studio.exe
```

- It is a folder, not a single file, of about 130 MB. Keep the folder together; make a shortcut to
  the `.exe` if you like.
- The ElevenLabs engine works straight away. The local engine (PyTorch, several GB) is not inside:
  **Install offline engine** at the top of the window downloads it into
  `%LOCALAPPDATA%\Voiceover Studio\local-engine`, picking the PyTorch build for the PC's graphics
  card (NVIDIA, Intel Arc, or CPU; set `LOCAL_TORCH=cuda|xpu|cpu` in `.env` to override). Delete
  that folder to remove it. The speech model itself still downloads on first use.
- Voices, projects, exports and the log live in `Documents\Voiceover Studio`, separate from the
  `data/` folder the browser version uses.
- For ElevenLabs, paste your API key under **Settings**. It is checked with ElevenLabs and saved in
  `Documents\Voiceover Studio\.env` (a `.env` file placed there by hand works too, see `.env.example`).
- `build.bat full` builds the old all-in-one folder (several GB) with the local engine inside.

### Installer

With [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed (`winget install JRSoftware.InnoSetup`),
`build.bat` also produces `dist\VoiceoverStudio-Setup-<version>.exe` from `installer.iss`. The
version comes from `pyproject.toml`.

- It installs for the current user into `%LOCALAPPDATA%\Programs\Voiceover Studio` without asking for
  administrator rights, and adds a Start menu shortcut. Running a newer installer upgrades in place.
- Uninstalling asks whether to remove the offline engine too. Voices and projects in
  `Documents\Voiceover Studio` are always kept. A silent uninstall removes the engine unless given
  `/KEEPENGINE`.
- The installer is not code-signed, so Windows SmartScreen warns on first run ("More info", then
  "Run anyway").

To run the same window from source without building: `uv run --extra local --extra desktop python -m app.desktop`.

## Workflow

1. **New voice**: upload or record 1–3 minutes of clean speech, name the speaker, and confirm they
   have given permission. Any audio format your browser can play works (WAV, MP3, M4A, ...).
2. **New project**: pick the voice and an engine, paste the script.
   - Each paragraph becomes its own take, so you can redo one without redoing the rest.
   - Lines starting with `#` are section headings: not read aloud, they add a longer pause.
   - Text in `[square brackets]` is a production note and is skipped.
3. **Generate narration**, listen, and **Redo** any paragraph you don't like.
4. **Export**: a 48 kHz WAV, an MP3 and an SRT caption file, saved in
   `data/projects/<id>/exports/` and downloadable from the page.

Editing a paragraph only invalidates that paragraph. Changing voice, engine or sliders marks finished
takes as "Out of date" until you regenerate.

## Engines

| | ElevenLabs (cloud) | Local (Chatterbox) |
|---|---|---|
| Setup | Paste your API key under **Settings** (or put `ELEVENLABS_API_KEY` in `.env`) | Nothing when run from source; one click in the desktop app. Model weights download on first use |
| Cost | Paid plan (instant voice cloning is not on the free tier) | Free |
| Speed | Seconds per paragraph | About 1.5s of compute per second of audio on an Arc B580 (a 10-minute video takes roughly 15 minutes); about 2x on CPU |
| Privacy | Samples and script are sent to ElevenLabs | Nothing leaves the PC |
| Speed slider | Yes | No |

Neither engine trains a model in the classic sense: both condition a pretrained model on the samples
("instant" cloning). On ElevenLabs the clone is created the first time you generate with a voice and
is deleted from your account when you delete the voice here.

**From ElevenLabs** (next to New voice) lists the voices already in your ElevenLabs account: their
premade voices, ones you added from the Voice Library and ones you cloned on their site. Adding one
links it rather than copying it, so it works with the ElevenLabs engine only, and removing it here
leaves it in your account.

The local engine uses Chatterbox's Turbo model and picks an NVIDIA or Intel Arc GPU automatically,
falling back to CPU. The first paragraph after starting the app takes about 30 seconds longer while
the model loads. Turbo is English-only and has no emotion control, so the Expressiveness slider only
adjusts how much the delivery varies. Set `LOCAL_MODEL=standard` in `.env` for the slower original
model (about 4x slower) with finer expressiveness control, or `LOCAL_DEVICE=cpu` to force CPU.

Local output carries Chatterbox's inaudible watermark identifying it as AI-generated.

## Consent

Only clone a voice with the speaker's permission. The app records who the speaker is and when you
confirmed consent (`data/voices/<id>/voice.json`). YouTube also asks you to disclose realistic
synthetic voices in some cases; check its altered-content policy when uploading.

## Development

```bash
uv run --extra local pytest
```

- `app/engines/` - one class per engine; add another by subclassing `Engine` and registering it in `__init__.py`
- `app/engines/local_worker.py` - the Chatterbox model; imported in-process when it is installed
  next to the app, otherwise run as a worker by the offline engine add-on's Python
- `app/addon.py` - installs that add-on with the bundled `uv`; `app/local-constraints.txt` holds its
  pinned versions and is regenerated from `uv.lock` by `build.bat`
- `app/script.py` - script splitting and chunking
- `app/jobs.py` - background narration queue
- `app/export.py` - stitching, loudness peak, captions
- `static/` - the UI (plain HTML/JS, no build step)

## License

[MIT](LICENSE). The libraries and models the app downloads (PyTorch, Chatterbox and others) carry
their own licenses.
