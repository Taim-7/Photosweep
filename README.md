# PhotoSweep

PhotoSweep is a Windows desktop app for comparing photos, finding exact copies,
and sorting photos locally. This is the editable source for **1.18.13**.
A scan does not move files. Quarantine is a separate action you confirm.

Built with help from AI.

## Use the portable app

This source checkout is not the portable Windows package. If you already have
the verified Windows ZIP, extract it into a new folder and open its
`PhotoSweep/START.cmd`. Don't commit that ZIP or its extracted runtime to Git.

## Run the source

Use 64-bit Python 3.12 on Windows. From this checkout in Command Prompt:

```bat
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install PySide6-Essentials==6.10.0 numpy==2.3.5 scipy==1.17.0 Pillow==12.1.1 pillow-heif==1.3.0 onnxruntime-directml==1.24.1 Send2Trash==1.8.3 mutagen==1.47.0
set "PHOTOSWEEP_DATA=%LOCALAPPDATA%\PhotoSweep-source-trial"
.venv\Scripts\python.exe app\run.py
```

Turn off **Sort images by type with local AI** to try duplicate comparison without the
optional model files. Photo type suggestions and automatic orientation need
their respective assets. This repo does not ship any model weights, embeddings,
dictionaries or runtime. See [model provenance](docs/model-provenance/) for
upstream references and checksums. Keep any local, appropriately licensed
assets in the ignored `app/models/` folder.

`START.cmd` and `Troubleshoot.cmd` are the original portable-package launchers;
they expect the bundled interpreter in `app/runtime/`. Use the direct Python
command above for a source checkout.

## Portable packaging

[Build script](app/source/build_portable.py) and
[archive and wheel hashes](app/source/dependency-lock.json) are included.
See the build script's `--help`. Building the full portable edition requires
separately sourced runtime, dependency wheels and model assets. Do not publish
a binary package before verifying applicable model, runtime and codec terms
and providing its notices and corresponding-source information.

PhotoSweep application source is GPL-3.0 as supplied. See [LICENSE](LICENSE)
and [third-party notices](THIRD_PARTY_NOTICES.md) for component ownership and
licence boundaries. The source-file checksums are in `SOURCE_MANIFEST.sha256`.
