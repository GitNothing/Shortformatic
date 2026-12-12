"""Refresh unmodified Qt 6.10.2 license texts from Qt's source mirror.

License texts are checked into third_party/qt-licenses; this maintenance helper
is not required to build. No downloaded Python code is executed.
"""
from pathlib import Path
import json
import urllib.request

DESTINATION = Path(__file__).resolve().parents[1] / "third_party" / "qt-licenses"
SOURCE = "https://api.github.com/repos/qt/qtbase/contents/LICENSES?ref=v6.10.2"


def main() -> None:
    request = urllib.request.Request(SOURCE, headers={"User-Agent": "Shortformatic-license-collector"})
    with urllib.request.urlopen(request, timeout=60) as response:
        entries = json.load(response)
    DESTINATION.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        if entry["type"] != "file" or not entry["name"].endswith(".txt"):
            continue
        name = entry["name"]
        if Path(name).name != name:
            raise ValueError("Unexpected license filename")
        with urllib.request.urlopen(entry["download_url"], timeout=60) as response:
            (DESTINATION / name).write_bytes(response.read())
        print(name, flush=True)
    (DESTINATION / "SOURCE.txt").write_text(
        "Unmodified license texts from Qt qtbase v6.10.2 LICENSES directory.\n"
        "https://github.com/qt/qtbase/tree/v6.10.2/LICENSES\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
