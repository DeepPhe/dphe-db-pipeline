"""Stage 1 loader input-mode tests: directory, single zip, and zip directory.

These exercise the three code paths behind ``--input-dir`` / ``--input-zip`` /
``--input-zipdir`` in ``load_files_to_db``. Inputs are synthesized in ``tmp_path`` so
no binary fixtures need to be committed. Content is stored uncompressed
(``compress="none"``) so it can be compared byte-for-byte via the shared decoder.
"""

import zipfile
from pathlib import Path

import pytest

from dphe_db_pipeline.extractor.stored_content import decode_stored_content
from dphe_db_pipeline.loader.load_to_postgres import load_files_to_db
from dphe_db_pipeline.postgres import connect


def _stored_rows(database_url: str) -> dict[str, tuple[bytes, str]]:
    """Return {filename: (content_bytes, encoding)} from the files table."""
    conn = connect(database_url)
    try:
        return {
            name: (content, encoding)
            for name, content, encoding in conn.execute(
                "SELECT filename, content, encoding FROM deepphe.files"
            )
        }
    finally:
        conn.close()


def test_load_directory_recursive(tmp_path: Path, pg_database_url: str) -> None:
    source = tmp_path / "src"
    (source / "sub").mkdir(parents=True)
    (source / "a.json").write_text('{"a": 1}', encoding="utf-8")
    (source / "sub" / "b.json").write_text('{"b": 2}', encoding="utf-8")

    loaded, errors = load_files_to_db(str(source), pg_database_url, compress="none")

    assert (loaded, errors) == (2, 0)
    rows = _stored_rows(pg_database_url)
    # Keys are basenames only -- directory prefixes are stripped.
    assert set(rows) == {"a.json", "b.json"}
    assert decode_stored_content(*rows["a.json"]) == '{"a": 1}'
    assert decode_stored_content(*rows["b.json"]) == '{"b": 2}'


def test_load_deduplicates_timestamped_deepphe_documents_by_name(
    tmp_path: Path,
    pg_database_url: str,
) -> None:
    first_source = tmp_path / "first"
    second_source = tmp_path / "second"
    first_source.mkdir()
    second_source.mkdir()

    first_doc = (
        '{"id":"fake_patient1_01012026010101_D_1",'
        '"name":"fake_patient1_doc1_RAD",'
        '"type":"Radiology Report",'
        '"date":"201001231045"}'
    )
    second_doc = (
        '{"id":"fake_patient1_02012026020202_D_1",'
        '"name":"fake_patient1_doc1_RAD",'
        '"type":"Radiology Report",'
        '"date":"201001231045",'
        '"episode":"Pre-diagnostic"}'
    )
    (first_source / "fake_patient1_01012026010101_D_1_Doc.json").write_text(
        first_doc, encoding="utf-8"
    )
    (second_source / "fake_patient1_02012026020202_D_1_Doc.json").write_text(
        second_doc, encoding="utf-8"
    )

    assert load_files_to_db(str(first_source), pg_database_url, compress="none") == (1, 0)

    assert load_files_to_db(str(second_source), pg_database_url, compress="none") == (1, 0)

    rows = _stored_rows(pg_database_url)
    assert set(rows) == {"fake_patient1_doc1_RAD_Doc.json"}
    assert decode_stored_content(*rows["fake_patient1_doc1_RAD_Doc.json"]) == second_doc


def test_load_skips_os_metadata_files(tmp_path: Path, pg_database_url: str) -> None:
    source = tmp_path / "src"
    (source / "sub").mkdir(parents=True)
    (source / "real.json").write_text('{"r": 1}', encoding="utf-8")
    # OS/editor junk that must never be ingested.
    (source / ".DS_Store").write_bytes(b"\x00junk")
    (source / "sub" / ".DS_Store").write_bytes(b"\x00junk")
    (source / "._real.json").write_bytes(b"\x00resourcefork")

    loaded, errors = load_files_to_db(str(source), pg_database_url, compress="none")

    assert (loaded, errors) == (1, 0)
    assert set(_stored_rows(pg_database_url)) == {"real.json"}


def test_load_zip_skips_macosx_metadata(tmp_path: Path, pg_database_url: str) -> None:
    archive = tmp_path / "input.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("p1.json", '{"id": 1}')
        zf.writestr(".DS_Store", b"\x00junk".decode("latin-1"))
        zf.writestr("__MACOSX/._p1.json", b"\x00fork".decode("latin-1"))

    loaded, errors = load_files_to_db(
        str(tmp_path), pg_database_url, zip_file=str(archive), compress="none"
    )

    assert (loaded, errors) == (1, 0)
    assert set(_stored_rows(pg_database_url)) == {"p1.json"}


def test_load_directory_non_recursive_skips_subdirs(tmp_path: Path, pg_database_url: str) -> None:
    source = tmp_path / "src"
    (source / "sub").mkdir(parents=True)
    (source / "top.json").write_text("top", encoding="utf-8")
    (source / "sub" / "deep.json").write_text("deep", encoding="utf-8")

    loaded, errors = load_files_to_db(
        str(source), pg_database_url, recursive=False, compress="none"
    )

    assert (loaded, errors) == (1, 0)
    assert set(_stored_rows(pg_database_url)) == {"top.json"}


def test_load_single_zip(tmp_path: Path, pg_database_url: str) -> None:
    archive = tmp_path / "input.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("p1.json", '{"id": 1}')
        zf.writestr("nested/p2.json", '{"id": 2}')

    loaded, errors = load_files_to_db(
        str(tmp_path), pg_database_url, zip_file=str(archive), compress="none"
    )

    assert (loaded, errors) == (2, 0)
    rows = _stored_rows(pg_database_url)
    # Keys are basenames only -- the "nested/" prefix is stripped.
    assert set(rows) == {"p1.json", "p2.json"}
    assert decode_stored_content(*rows["p2.json"]) == '{"id": 2}'


def test_load_zipdir_parallel(tmp_path: Path, pg_database_url: str) -> None:
    zips = tmp_path / "zips"
    (zips / "deep").mkdir(parents=True)
    with zipfile.ZipFile(zips / "one.zip", "w") as zf:
        zf.writestr("one_a.json", "A")
        zf.writestr("one_b.json", "B")
    with zipfile.ZipFile(zips / "deep" / "two.zip", "w") as zf:
        zf.writestr("two_a.json", "C")

    loaded, errors = load_files_to_db(
        str(tmp_path),
        pg_database_url,
        zipdir=str(zips),
        num_processes=2,
        compress="none",
    )

    assert errors == 0
    assert loaded == 3
    rows = _stored_rows(pg_database_url)
    assert set(rows) == {"one_a.json", "one_b.json", "two_a.json"}
    assert decode_stored_content(*rows["one_a.json"]) == "A"


def test_load_directory_missing_path_raises(tmp_path: Path, pg_database_url: str) -> None:
    with pytest.raises(ValueError):
        load_files_to_db(str(tmp_path / "does-not-exist"), pg_database_url)


def test_load_zip_missing_file_raises(tmp_path: Path, pg_database_url: str) -> None:
    with pytest.raises(ValueError):
        load_files_to_db(
            str(tmp_path), pg_database_url, zip_file=str(tmp_path / "missing.zip")
        )


def test_files_table_has_pattern_index_and_no_redundant_index(
    tmp_path: Path, pg_database_url: str
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.json").write_text("{}", encoding="utf-8")

    load_files_to_db(str(source), pg_database_url, compress="none")

    conn = connect(pg_database_url)
    try:
        defs = [
            row[0]
            for row in conn.execute(
                "SELECT indexdef FROM pg_indexes WHERE schemaname = 'deepphe' AND tablename = 'files'"
            )
        ]
    finally:
        conn.close()
    assert any("text_pattern_ops" in d for d in defs)
    assert not any("idx_files_filename" in d for d in defs)


def test_zipdir_skips_summary_tables_and_retry_attempts(
    tmp_path: Path, pg_database_url: str
) -> None:
    zipdir = tmp_path / "zips"
    (zipdir / "piece.attempt_1").mkdir(parents=True)
    with zipfile.ZipFile(zipdir / "json_good.zip", "w") as zf:
        zf.writestr("1.json", '{"ok": 1}')
    with zipfile.ZipFile(zipdir / "piece.attempt_1" / "json_partial.zip", "w") as zf:
        zf.writestr("2.json", '{"partial": 1}')
    with zipfile.ZipFile(zipdir / "DeepPhe_Table_Cancer.bsv.zip", "w") as zf:
        zf.writestr("table.bsv", "a|b")

    loaded, errors = load_files_to_db(
        ".", pg_database_url, zipdir=str(zipdir), num_processes=2, compress="none"
    )

    assert (loaded, errors) == (1, 0)
    assert set(_stored_rows(pg_database_url)) == {"1.json"}
