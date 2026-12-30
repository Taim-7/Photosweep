# Source licences and provenance

The PhotoSweep application source uses GNU GPL version 3 as supplied with
PhotoSweep. The licence text reproduced from the portable build is in
[LICENSE](LICENSE).

### Included third-party code

Some filename comparisons, grouping and copy-name tie-breakers use
[dupeGuru 4.3.1, commit db097a030150b3d4ea9f492b85e7e4e4bcb3f789](https://github.com/arsenetar/dupeguru/tree/db097a030150b3d4ea9f492b85e7e4e4bcb3f789),
copyright Hardcoded Software and contributors. Its source and
[licence](app/vendor/dupeguru/LICENSE) are included. The included `hscommon`
code also retains its [own licence](app/vendor/dupeguru/hscommon/LICENSE).
PhotoSweep is not an official dupeGuru release.

### Runtime dependencies and model files

- CPython, PySide6/Qt and Shiboken6, Microsoft DirectML, ONNX Runtime, NumPy,
  SciPy, Pillow, pillow-heif, Send2Trash, Mutagen and their dependency/runtime
  components retain their own licences. Versions/checksums are recorded
  in [the original build metadata](app/source/). See the
  [Qt distributor guidance](https://www.qt.io/development/open-source-lgpl-obligations)
  before bundling Qt binaries.
- The original visual classifier used [Apple MobileCLIP-S0](https://github.com/apple-aiml-research/ml-mobileclip)
  through [Xenova's ONNX conversion](https://huggingface.co/Xenova/mobileclip_s0).
  Apple's [current model terms](https://github.com/apple-aiml-research/ml-mobileclip/blob/main/LICENSE_MODELS)
  are separate from the software terms and limit use to scientific research.
  Verify the historical licence for the exact checkpoint and conversion before
  relying on different terms. This snapshot does not distribute those files.
- The original orientation model is attributed to [DuarteBarbosa](https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection)
  (MIT); text detection and Arabic/English recognition are attributed to
  [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) (Apache-2.0).
  The [original provenance files](docs/model-provenance/) record model URLs and hashes.

The source and Windows launcher include the PaddleOCR detector, Arabic and English
readers, their character table and their [licence and provenance](app/models/).
The launcher also includes the pinned [CPU runtime wheels for this reader](packaging/windows-launcher/ocr-wheels/).
The main Python and Qt runtime is fetched separately on first use. The general
vision classifier and automatic orientation model are not included.
