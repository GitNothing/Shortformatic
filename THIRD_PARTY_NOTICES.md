Shortformatic uses independently licensed third-party components:

- Python: Python Software Foundation license. https://docs.python.org/3/license.html
- Qt for Python / PySide6, Shiboken and Qt: the open-source wheels include LGPL/GPL and other notices. License copies are bundled in `_internal/third-party-licenses`. https://doc.qt.io/qtforpython-6/licenses.html
- FFmpeg and FFprobe: see `_internal/ffmpeg/licenses` for the notices from the actual tool distribution, and `_internal/ffmpeg/runtime-manifest.json` for its exact version and executable SHA-256 values. The default Gyan essentials distribution is GPL enabled. https://www.ffmpeg.org/legal.html
- FFmpeg's external libraries (including x264 and x265) have their own licenses; consult the FFmpeg distribution's configuration and notices.

The app keeps Qt DLLs and FFmpeg executables separate in the distribution. Keep all bundled notices when copying it. Before publishing binaries to others, provide the corresponding source and any other materials required by the licenses of the exact FFmpeg/Qt build you distribute. This source project does not grant new rights to third-party components.

FFmpeg sources: https://ffmpeg.org/download.html
Gyan Windows builds: https://www.gyan.dev/ffmpeg/builds/
Qt/PySide sources: https://code.qt.io/cgit/pyside/pyside-setup.git/
