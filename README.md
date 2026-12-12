![Screenshot](./2026-12-11 23_12_21-6568706-uhd_4096_2160_25fps_trim_01.mp4 — Shortformatic.png)

# Shortformatic

Turn a long video into short, shareable moments.

Shortformatic is a Windows app for picking the best parts of a video and saving
them as shorter videos. Open a recording, choose the moments you want to keep,
and save each one as its own clip—or put several moments together into one
highlight video. You can do it all without learning a complicated video editor.

## What can you make with it?

- **TikTok, Instagram Reels, and YouTube Shorts clips:** pull a memorable story,
  useful tip, or funny moment from a longer recording and save it as a short video
  to upload. For example, turn a 45-minute podcast into five separate clips,
  each featuring a different takeaway.
- **Podcast and interview highlights:** cut out the questions, answers, and
  conversations your audience will want to share.
- **Gaming and livestream highlights:** collect great plays, unexpected moments,
  or reactions from a long session. Save them separately or combine your favorites.
- **Quick lessons and demonstrations:** take one helpful explanation from a
  recorded class, webinar, or tutorial so people can watch just that part.
- **Personal highlight videos:** bring together favorite moments from a trip,
  celebration, or family recording into a shorter video to share.

Shortformatic helps you choose and shorten moments; you decide which parts to
keep. It keeps the video's original shape, so a landscape recording stays
landscape. If you want a vertical crop or captions for your social posts, add
those in another editor or the app where you plan to post.

## Get started

Shortformatic runs on 64-bit Windows 10 and Windows 11. You do not need to install
Python or any other developer tools to use the Windows release.

## Run the Windows release

Extract `Shortformatic-win64.zip`, open the `Shortformatic` folder, and
double-click `Shortformatic.exe`. No installer is needed. Keep the **entire
folder** together when moving it to another computer; the app needs the other
files inside it to run.

If you are using a copy built from this project, the app is at
`dist\Shortformatic\Shortformatic.exe` and the ZIP is at
`dist\Shortformatic-win64.zip`.

## Use

1. **Open your long video.** Click **Open video…** or drag a video file onto
   the window. Common formats such as MP4, MOV, MKV, and AVI are supported.
2. Drag either green handle to choose a clip's start and end. Drag inside the
   highlighted range to move it without changing its duration. Enter precise
   timestamps in the row's timing controls. Clicking or dragging activates that
   row in the shared preview.
3. Use **+ Add Trim** to add independent rows. New trims inherit the last row's
   fades, fade durations, volume setting, and mute setting. Each starts with the
   full video selected and its own filename; later changes affect only that row.
   Ranges may overlap. Each row has
   its own name, fade-in and fade-out switches and fade durations. Fades start
   disabled. Preview a row to play its selected segment, including its fades.
   **Play** loops the active trim until you pause. **Preview** starts that trim
   from its beginning and loops it too. Selecting another trim during playback
   switches the loop to that trim.
   Check **Adjust volume** to set that trim's audio from 0–100%, or check
   **Mute trim** to silence the whole segment. Mute overrides the volume setting;
   unmuting restores it. These controls apply to preview and both export modes,
   and audio fades still apply. These settings remain editable while muted or
   when the source has no audio; a video without audio will remain silent.
4. **Save your clips.** Choose a folder and a quality option. **Optimized for
   Web** creates MP4 videos for sharing online. Click
   **Export Each Trim** to save each row as a separate file. Drag a row's dotted handle
   to reorder it. **Export Combined** saves one video in top-to-bottom row order
   with a name ending in `_combined`. Each trim keeps its own fades, volume,
   and mute settings in the combined video. Cancel stops the active
   export; files that already finished remain available.

For a TikTok workflow, for example: open your podcast recording, add a trim for
each interesting moment, give the clips recognizable names, choose
**Optimized for Web**, and click **Export Each Trim**. You can then upload the
saved clips to TikTok and add any final touches there. Use **Export Combined**
instead when you want several selected moments in one video.

Your original recording stays intact. You can experiment with different cuts
without changing it. Existing exported files are protected too: if a name is
already taken, Shortformatic adds a number to the new file's name.

Default names follow `original_trim_01`, `original_trim_02`, etc. The output
extension follows the selected preset. Existing files and the source video are
never overwritten: a conflicting output gets a numbered suffix. Size estimates
for re-encoded quality-based outputs are inherently uncertain; the final size
depends on scene complexity.

## Projects and automatic saving

Click **New Project** (`Ctrl+N`), to the left of **Open Project**, to start with
an empty workspace, then use **Open video…** to choose a recording. Unsaved
changes trigger a Save / Discard / Cancel prompt before the current project is cleared.

Use **Save Project** (`Ctrl+S`) to create a single `.shortformatic` project containing
the source video, trim order, names, times, fades, volume/mute settings, export
preset and output folder. **Open Project** (`Ctrl+O`), dropping a `.shortformatic` file
onto the window, or passing its path when starting Shortformatic reopens it. The
original source video does not need to remain on the computer. **File → Save
Project As…** (`Ctrl+Shift+S`) creates another self-contained copy.

Existing `.cliplet` projects remain compatible. Preferences and recent projects
from the previous app name are imported the first time Shortformatic starts.

**Restore on load** is a global preference. When checked, starting Shortformatic
without a file argument opens the most recently modified project among the
projects opened or saved in this app. Missing projects are skipped. An explicit
video or project argument takes priority.

After saving or opening a project, **Save per seconds** enables autosave. The
default interval is **60 seconds**; the minimum is **31 seconds** (strictly
greater than 30). Uncheck it to disable autosave. Autosave writes only when
there are changes and never overlaps another project operation. Its interval
and enabled state are saved in the project. If saving fails, edits stay open
and Shortformatic reports the error; failed autosave is disabled until re-enabled.

**Save on exit** is a global preference. When checked, exiting saves unsaved
changes, asking for a project filename if needed. Otherwise, unsaved changes
trigger a **Save / Discard / Cancel** prompt. During exit, choosing **Cancel**
or cancelling the save-file dialog closes the app without saving. A failed save
keeps the app open. Opening another video or project also prompts before
discarding changes; cancelling those prompts keeps the current project open.

Project reads and writes run in the background. The first save embeds a full
copy of the video; subsequent saves update only the editing settings in a
transaction, without recopying the video. Keep the app open until saving
finishes. Opening a project temporarily extracts its video for playback and
export, so enough free disk space for that copy is needed. Finished saves are
self-contained; no media sidecar files need to travel with the project.

## Presets

For Apple recordings with both a standard audio track and an Apple APAC spatial
audio alternate, exports that process video or audio use the standard track and
omit the APAC alternate. The export explanation identifies this choice. Original
stream-copy exports with no effects retain all original streams. If APAC is the
only audio track, effects that require decoding report an error instead of
silently removing the sound.

| Preset | Result |
| --- | --- |
| **Original** (default) | Preserves the source container. Copies original video and audio without quality loss when both cut boundaries permit safe stream copying and no fades or audio adjustments are enabled. Volume and mute changes re-encode audio while keeping stream-copy video when possible. Other cuts re-encode for accurate boundaries; the row explains this before export. Uses the source codec where an appropriate encoder is available. |
| **High Quality – Storage** | HEVC/H.265 at a high quality setting with slower CPU compression. Intended for archival viewing with less storage; this is a lossy re-encode, not a lossless guarantee. |
| **Optimized for Web** | MP4, H.264 video, AAC audio and fast-start metadata. HDR is tone-mapped to SDR for compatibility. |

All presets preserve the source pixel dimensions and timing; none reduce
resolution or frame rate to save space. Display orientation and aspect ratio
are retained. Audio fades follow enabled video fades. Hardware encoding is
used when applicable and supported, with CPU fallback after an unavailable
hardware encoder; Storage favors slow CPU encoding for compression efficiency.

Original stream copy retains the original encoded color, bit depth, HDR and
audio information. Re-encoding uses the source color information and supported
bit depth where the output codec permits it. PQ/HLG and static HDR metadata are
handled when available. When dynamic Dolby Vision/HDR10+ metadata is detected,
Original stream copy preserves the original stream. Original and Storage
re-encoding display a warning with **Continue Anyway** and **Cancel**. Continuing
exports without dynamic metadata while retaining supported HDR color and static
metadata; brightness and colors may differ. This permission applies only to that
export. Web provides the explicit SDR conversion path. Qt preview
playback and its fade overlay are a
responsive viewing approximation; a display's HDR/color processing can differ
from the exported video. Unusual codecs, corrupt files and unsupported encoding
combinations produce an error with diagnostic details rather than silently
overwriting the source.

## Development

Install 64-bit Python **3.10–3.14** on Windows, then run these commands from this
folder in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts\prepare_runtime.py
.\.venv\Scripts\python.exe main.py
```

You can also pass a source path: `python main.py "C:\Videos\example.mov"`.

`prepare_runtime.py` first checks `FFMPEG_DIR`, `tools\ffmpeg`, then FFmpeg on
PATH. Provide the complete extracted FFmpeg distribution, including its license
and adjacent DLLs if applicable. If no local toolchain exists, it downloads the
static Gyan essentials release over HTTPS, validates its distributor SHA-256,
and stages FFmpeg/FFprobe plus notices. First-time dependency/download setup
requires internet access. The generated `runtime-manifest.json` records the
exact tool versions and executable hashes used in a build.

Example explicit toolchain selection:

```powershell
$env:FFMPEG_DIR = 'C:\Tools\ffmpeg-9.0.2-full_build'
.\.venv\Scripts\python.exe scripts\prepare_runtime.py
```

Run tests:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests cover media metadata parsing, timeline and export planning, precise
trim/fade command construction, and output protection. FFmpeg integration
checks generate short synthetic media; no private video is required.

## Build a portable Windows release

Double-click **`build.bat`**, or run `.\build.bat` from a command prompt in
this folder. It creates a project-local virtual environment, installs pinned
dependencies, prepares the FFmpeg toolchain and runs PyInstaller. It builds a
windowed, one-folder application at:

```text
dist\Shortformatic\Shortformatic.exe
```

The build then runs a hidden self-check that generates a short video with the
bundled encoder, decodes it through the compiled Qt Multimedia player, and runs
both bundled tools with development tool paths removed. Its report is saved
in `build\bundle-smoke.json`. Rerun it with
`.\.venv\Scripts\python.exe scripts\verify_bundle.py`.

The build also creates `dist\Shortformatic-win64.zip` and its SHA-256 checksum file.
The archive contains the entire portable folder and is ready to extract on
another Windows computer.

The folder includes the Python runtime, Qt libraries, Qt Multimedia's FFmpeg
playback DLLs/plugins, and FFmpeg/FFprobe export tools. Zip and distribute the
whole `Shortformatic` folder. Build on Windows with a 64-bit Python interpreter;
PyInstaller does not cross-compile a Windows executable from macOS/Linux.
The executable is unsigned. Before publishing a release, verify it on a clean
Windows 10/11 machine and keep the third-party notices/source materials required
by the exact dependency licenses; see `THIRD_PARTY_NOTICES.md`.

## Source layout

```text
main.py                       Desktop entry point
video_trimmer/models.py       Shared source/trim/preset models
video_trimmer/media.py        Metadata, keyframes, tool lookup, thumbnails
video_trimmer/timeline.py     Interactive thumbnail/range widget
video_trimmer/ui.py           Shared preview and application window
video_trimmer/exporter.py     Export planning and background FFmpeg jobs
video_trimmer/projects.py     Self-contained project storage and background I/O
scripts/prepare_runtime.py    FFmpeg staging/download/checksum verification
video_trimmer.spec            PyInstaller runtime packaging
build.bat                     Automatic Windows build
tests/                        Automated checks
```

Metadata, keyframe discovery, thumbnail extraction and export run away from the
GUI thread. Each source has one bounded thumbnail cache shared by every trim
timeline. Video playback streams through Qt Multimedia; source files are not
loaded into RAM in their entirety. Export writes a private temporary file and
publishes finished clips without replacing an existing file.
