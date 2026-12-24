"""Build the single-file Ubuntu installer from this checkout."""

import argparse
import base64
import gzip
import hashlib
import io
from pathlib import Path
import subprocess
import tarfile
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts/install-ubuntu.sh"
ARCHIVE_HASH = b"@AFIME_ARCHIVE_SHA256@"
ARCHIVE_END = b"\n__AFIME_ARCHIVE_END__\n"
FILES = (
    ".dockerignore", ".env.example", "compose.yaml", "compose.vaapi.yaml", "compose.lite.yaml", "compose.search.yaml", "compose.solver.yaml", "Dockerfile", "jacred.Dockerfile",
    "rutracker.Dockerfile", "scripts/JacredLog.cs", "torrserver.Dockerfile", "manage.py", "requirements.txt", "scripts/update-ubuntu.sh",
    "scripts/release-state.sh", "scripts/postgres-backup.sh",
    "scripts/configure-rutracker.sh", "scripts/rutracker_refresh.py", "scripts/jacred-cron-job.sh", "scripts/jacred-schedule.sh",
    "scripts/jacred-rutracker-1391.patch",
    "scripts/torrserver-external-mka.patch", "scripts/torrserver-seek-recovery.patch",
)


def source_archive():
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "anime_tracker/"], cwd=ROOT,
    ).decode("utf-8").split("\0")
    application = [name for name in tracked if name]
    if "anime_tracker/settings.py" not in application:
        raise ValueError("Run the package builder from the afime Git checkout.")

    contents = io.BytesIO()
    with tarfile.open(fileobj=contents, mode="w") as archive:
        for name in sorted(set(FILES) | set(application)):
            source = ROOT / name
            if not source.is_file() or not source.resolve().is_relative_to(ROOT):
                raise ValueError(f"Unexpected application file: {name}")
            data = source.read_bytes()
            entry = tarfile.TarInfo(name)
            if source.suffix in {".sh", ".patch"} or name == ".env.example":
                data = data.replace(b"\r\n", b"\n")
            if source.suffix == ".sh":
                entry.mode = 0o755
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return gzip.compress(contents.getvalue(), mtime=0)


def build(output):
    payload = source_archive()
    header = INSTALLER.read_text(encoding="utf-8").rstrip().encode("utf-8") + b"\n"
    if header.count(ARCHIVE_HASH) != 1 or not header.endswith(b"\n__AFIME_ARCHIVE__" + ARCHIVE_END):
        raise ValueError("The installer header is missing its archive marker.")
    header = header.replace(ARCHIVE_HASH, hashlib.sha256(payload).hexdigest().encode("ascii"))
    header = header.replace(ARCHIVE_END, b"\n" + base64.encodebytes(payload) + ARCHIVE_END.lstrip(b"\n"))

    output.parent.mkdir(parents=True, exist_ok=True)
    staging = NamedTemporaryFile(dir=output.parent, delete=False)
    temporary = Path(staging.name)
    try:
        with staging:
            staging.write(header)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=ROOT / "dist/afime-ubuntu.run")
    args = parser.parse_args()
    build(args.output)
    print(f"{args.output} ({args.output.stat().st_size:,} bytes)")
