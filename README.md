# PhotoSweep

Version 1.18.24.

Optional text recognition now reuses a category decision for another current file only after verifying identical file contents, not a matching name, thumbnail, size or partial fingerprint. Distinct files and manually chosen categories keep their own decisions. More Arabic receipts can be recognised from their transaction, item table and amount layout; unclear receipts remain for review. Previous ambiguous narrow images may be rechecked once when text reading is enabled; established categories and wider cached photos are preserved.

Previously scanned categories are preserved when reopening the application. Optional text reading can recognise more receipts on creased or photographed paper while checking for transaction evidence and accounting exercises. First-time text reading may take longer; saved decisions are reused. When repeating an unchanged visual comparison of an incoming folder and saved library, PhotoSweep can reuse the verified matches rather than comparing the same images again. Any changed files, library folders, settings, ignored matches or partial results trigger a fresh comparison.

When comparing several folders, PhotoSweep now determines which folder owns each directory once instead of rechecking it for every photo. Protected subfolders remain protected. Scans can recognise sideways scanned or exported pages using the same text-line checks as upright pages, without turning the original image. Quarantine and temporary recovery copies stay out of results even if you choose one directly; Undo still restores them.

The application and bundled offline help use the same PhotoSweep icon.

Activity → Copy diagnostics shows whether text reading was switched on, ran, reused cached results or was unavailable. The presence check includes the required character table.

Optional text recognition can withhold a camera-based photo suggestion when receipt-like prices and text are actually read. Quick sorting is unchanged; existing manually chosen categories are preserved.

PhotoSweep finds duplicate and visually similar photos on Windows. Scanning is read-only. Moving a file to quarantine is a separate action, and you can undo it.

## [Download PhotoSweep for Windows](https://github.com/Taim-7/Photosweep/releases/latest/download/PhotoSweep.exe)

Open **PhotoSweep.exe**. The first start downloads about 150 MB of verified components, including Python, for your Windows user account. Later starts work offline. No separate setup program, ZIP extraction or administrator access is needed. Windows 10/11 x64. The download is unsigned.

The public build supports duplicate matching, linked full-size review, group navigation, sorting by photo type without looking for duplicates, manual category corrections (including multiple photos), manual orientation, quarantine and undo. The larger vision classifier is not redistributed. Optional **Read text for better sorting** uses the bundled local Arabic/English PaddleOCR models on ambiguous layouts only; normal sorting stays fast when this option is off. Nothing is uploaded. If Windows cannot load the optional runtime, normal PhotoSweep still works. Existing full portable copies keep their features and catalogue.

The **Code → Download ZIP** button downloads source, not the Windows program. Developers: [Windows build](packaging/windows-launcher/README.md) · [source setup](docs/windows-source-setup.md) · [third-party notices](THIRD_PARTY_NOTICES.md).

### New folder from an old drive?
Scan the folders you normally keep first. Choose **Compare a new folder…**, then choose the incoming folder. PhotoSweep refreshes the folder listings and reuses unchanged image analysis. Exact matches and similar matches are shown separately; nothing is selected or removed automatically. Library originals are protected. Unavailable drives are reported, not guessed. To include the incoming folder in future searches, choose **Remember this folder for future comparisons** under Scan folders. Otherwise you can compare it again after making changes. Use **Library folders…** to see or forget previously scanned folders without deleting any photos.

To sort without checking duplicates, choose **Sort by photo type**. During a duplicate scan, **Suggest photo types without a model** is optional. It uses capture information, layout and your labels on matching copies. Only identical file contents or verified identical image pixels can inherit a label. This can recognise a screenshot after its metadata is removed, or reuse your receipt category on another lossless copy. A thumbnail is only a shortcut to find possible matches; both original images are checked. If labels conflict, the unlabelled copy stays in **Needs review**. Different pictures are never assigned a category by a matching thumbnail alone. In **Activity → Copy diagnostics**, copy a short technical report without your photos, filenames, folder paths or image text.

## Reproduce the release

Download the complete [1.18.24 source archive](https://github.com/Taim-7/Photosweep/releases/download/v1.18.24/PhotoSweep-1.18.24-source.zip) for an exact rebuild. It contains the optional local OCR models and pinned Windows runtime wheels; those large dependencies are intentionally kept out of Git history. The frozen `SOURCE_MANIFEST.sha256` is the manifest of that exact release archive, including its original README. The main branch contains the reviewed application code, build recipes and tests.
