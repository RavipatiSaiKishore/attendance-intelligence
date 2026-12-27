"""Build and verify an allowlisted assessment ZIP without workspace state."""

import argparse
import hashlib
import re
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "attendance-intelligence-assessment"
ROOT_FILES = {
    "README.md", "pyproject.toml", ".env.example", ".gitignore", ".dockerignore",
    "docker-compose.yml", "docker/Dockerfile", "docker/Dockerfile.semantic-reuse",
}
FOLDERS = {
    "app": {".py"}, "scripts": {".py"}, "tests": {".py"},
    "docs": {".md", ".json", ".txt"},
    "sample_data": {".csv", ".xlsx", ".pdf", ".png", ".docx", ".json"},
}
EVIDENCE = {
    "docs/assessment-rehearsal/finance-export.pdf",
    "docs/assessment-rehearsal/finance-export.xlsx",
}
REQUIRED = ROOT_FILES | EVIDENCE | {
    "docs/architecture/assessment-submission-signoff.md", "docs/architecture/system-architecture.md",
    "docs/schema/attendance-record.json", "docs/openapi/openapi.json", "docs/tested-dependencies.txt",
    "docs/assessment-rehearsal/walkthrough.json", "sample_data/expected/canonical_records.json",
}


def package_files(root: Path) -> list[str]:
    files = set(ROOT_FILES | EVIDENCE)
    for folder, suffixes in FOLDERS.items():
        for path in (root / folder).rglob("*"):
            relative = path.relative_to(root)
            if any(part.startswith((".", "~$")) or part == "__pycache__" for part in relative.parts):
                continue
            if path.is_file() and path.suffix in suffixes:
                files.add(relative.as_posix())
    for name in files:
        path = root / name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f"Invalid submission file: {name}")
    if missing := REQUIRED - files:
        raise ValueError(f"Missing required submission files: {', '.join(sorted(missing))}")
    return sorted(files)


def validate_links(root: Path, files: list[str]) -> None:
    names = set(files)
    for name in files:
        if not name.endswith(".md"):
            continue
        for link in re.findall(r"\]\(([^)]+)\)", (root / name).read_text(encoding="utf-8")):
            target = link.split("#", 1)[0].strip("<>")
            if not target or re.match(r"https?://|mailto:", target):
                continue
            path = ((root / name).parent / target).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"Link leaves submission: {name} → {link}")
            relative = path.relative_to(root).as_posix()
            if relative not in names and not any(item.startswith(relative + "/") for item in names):
                raise ValueError(f"Link target absent from submission: {name} → {link}")


def build(root: Path, output: Path) -> tuple[Path, str, int]:
    files = package_files(root)
    validate_links(root, files)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{NAME}.zip"
    sidecar = output / f"{NAME}.sha256"
    with tempfile.TemporaryDirectory(dir=output, prefix=".assessment-") as scratch:
        candidate = Path(scratch) / archive.name
        checksum_file = Path(scratch) / sidecar.name
        with ZipFile(candidate, "w") as bundle:
            for name in files:
                member = ZipInfo("attendance-intelligence/" + name)
                bundle.writestr(member, (root / name).read_bytes(), compress_type=ZIP_DEFLATED)
        with ZipFile(candidate) as bundle:
            if bundle.testzip() is not None or bundle.namelist() != ["attendance-intelligence/" + name for name in files]:
                raise ValueError("Submission ZIP validation failed.")
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        checksum_file.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        candidate.replace(archive)
        checksum_file.replace(sidecar)
    return archive, digest, len(files)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "submission")
    arguments = parser.parse_args()
    archive, digest, count = build(ROOT, arguments.output_dir.resolve())
    print(f"{archive.name}: {count} files, SHA-256 {digest}")


if __name__ == "__main__":
    main()
