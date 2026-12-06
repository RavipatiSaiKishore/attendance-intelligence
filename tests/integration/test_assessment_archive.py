"""The submission can be reproduced without packaging workspace state."""

import shutil
from zipfile import ZipFile

import pytest

from scripts.build_assessment_archive import NAME, ROOT, build


def test_archive_is_reproducible_and_excludes_local_state(tmp_path):
    archive, checksum, count = build(ROOT, tmp_path)
    rebuilt, repeated, repeated_count = build(ROOT, tmp_path)
    assert (archive, checksum, count) == (rebuilt, repeated, repeated_count)
    assert (tmp_path / f"{NAME}.sha256").read_text(encoding="ascii") == f"{checksum}  {archive.name}\n"
    with ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert len(bundle.namelist()) == count
        assert "attendance-intelligence/docs/schema/attendance-record.json" in bundle.namelist()
        assert not any(
            name.endswith(("/.env", ".db", ".sqlite", ".pyc", ".log")) or "/__pycache__/" in name
            for name in bundle.namelist()
        )


def test_missing_required_file_does_not_replace_existing_archive(tmp_path):
    output = tmp_path / "out"
    previous, checksum, _ = build(ROOT, output)
    staged = tmp_path / "staged"
    with ZipFile(previous) as bundle:
        bundle.extractall(staged)
    source = staged / "attendance-intelligence"
    shutil.move(source / "docs/schema/attendance-record.json", tmp_path / "removed-schema.json")
    with pytest.raises(ValueError, match="Missing required submission files"):
        build(source, output)
    assert (output / f"{NAME}.sha256").read_text(encoding="ascii") == f"{checksum}  {previous.name}\n"
