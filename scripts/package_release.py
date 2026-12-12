"""Zip the complete portable Windows build and record its checksum."""
from pathlib import Path
import hashlib
import shutil
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def main(bundle_dir: Path | None = None) -> None:
    folder = (bundle_dir or ROOT / "dist" / "Shortformatic").resolve()
    if not (folder / "Shortformatic.exe").is_file():
        raise RuntimeError("Build the Windows application first.")
    for name in ("README.md", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, folder / name)
    archive = ROOT / "dist" / "Shortformatic-win64.zip"
    partial = archive.with_suffix(".zip.part")
    print("Creating portable Shortformatic-win64.zip...", flush=True)
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                output.write(path, path.relative_to(folder.parent))
    with zipfile.ZipFile(partial) as check:
        corrupt_entry = check.testzip()
        if corrupt_entry:
            raise RuntimeError(f"Archive verification failed for {corrupt_entry}")
    partial.replace(archive)
    checksum = hashlib.sha256()
    with archive.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(block)
    archive.with_suffix(".zip.sha256").write_text(f"{checksum.hexdigest()}  {archive.name}\n", encoding="ascii")
    print(f"Created {archive.name} ({archive.stat().st_size / (1024 * 1024):.1f} MB).", flush=True)


if __name__ == "__main__":
    main()
