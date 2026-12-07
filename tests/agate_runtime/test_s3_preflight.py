"""Run-create preflight: refuse S3 runs that would finish with zero items."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from agate_runtime.s3_batch import sha256_hex
from agate_runtime.s3_preflight import ensure_s3_prefix_has_new_usable_file
from backfield_db import AgateS3IngestionLedger
from sqlmodel import Session, SQLModel, create_engine

_BUCKET = "my-bucket"
_PREFIX = "p/"
_SOURCE_ID = "src"
_PROJECT_ID = 1
_WHEN = datetime(2024, 1, 1)  # SQLite returns naive timestamps


class _FakeBody:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self) -> bytes:
        return self._buf.read()


class _FakeS3:
    """Lists and serves objects; counts reads so tests can see how little was fetched."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.reads: list[str] = []

    def list_objects_v2(self, **_kwargs: Any) -> dict[str, Any]:
        contents = [
            {"Key": key, "ETag": '"v1"', "Size": len(body), "LastModified": _WHEN}
            for key, body in sorted(self.objects.items())
        ]
        return {"Contents": contents, "IsTruncated": False}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = str(kwargs["Key"])
        self.reads.append(key)
        return {"Body": _FakeBody(self.objects[key])}


def _article(text: str = "Body.") -> bytes:
    return json.dumps({"text": text}).encode()


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db_session:
        yield db_session


def _record_succeeded(session: Session, key: str, body: bytes, *, etag: str = '"v1"') -> None:
    _record_ledger_row(session, key, body, status="succeeded", etag=etag)


def _record_processing(session: Session, key: str, body: bytes, *, lease_minutes: int) -> None:
    _record_ledger_row(
        session,
        key,
        body,
        status="processing",
        lease_expires_at=datetime.now(UTC) + timedelta(minutes=lease_minutes),
    )


def _record_ledger_row(
    session: Session,
    key: str,
    body: bytes,
    *,
    status: str,
    etag: str = '"v1"',
    lease_expires_at: datetime | None = None,
) -> None:
    session.add(
        AgateS3IngestionLedger(
            project_id=_PROJECT_ID,
            source_id=_SOURCE_ID,
            logical_item_id=f"{_BUCKET}/{key}",
            bucket=_BUCKET,
            key=key,
            content_fingerprint=sha256_hex(body),
            etag=etag,
            size_bytes=len(body),
            last_modified=_WHEN,
            status=status,
            lease_expires_at=lease_expires_at,
            attempt_count=1,
        )
    )
    session.commit()


def _check(
    session: Session,
    s3_client: _FakeS3,
    *,
    source_id: str = _SOURCE_ID,
    reprocess_unchanged: bool = False,
) -> None:
    ensure_s3_prefix_has_new_usable_file(
        session,
        s3_client,
        project_id=_PROJECT_ID,
        bucket=_BUCKET,
        prefix=_PREFIX,
        source_id=source_id,
        reprocess_unchanged=reprocess_unchanged,
    )


def test_passes_and_stops_reading_at_first_usable_file(session: Session) -> None:
    s3_client = _FakeS3({f"p/{n}.json": _article() for n in "abc"})
    _check(session, s3_client)
    assert s3_client.reads == ["p/a.json"]


def test_rejects_prefix_with_no_json_files(session: Session) -> None:
    s3_client = _FakeS3({"p/readme.txt": b"hello"})
    with pytest.raises(ValueError, match="No JSON objects found under s3://my-bucket/p/"):
        _check(session, s3_client)


def test_rejects_when_every_file_was_already_processed(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body, "p/b.json": body})
    _record_succeeded(session, "p/a.json", body)
    _record_succeeded(session, "p/b.json", body)
    with pytest.raises(ValueError, match="all 2 were already processed"):
        _check(session, s3_client)
    assert s3_client.reads == []


def test_passes_when_one_file_is_new(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body, "p/b.json": body})
    _record_succeeded(session, "p/a.json", body)
    _check(session, s3_client)
    assert s3_client.reads == ["p/b.json"]


def test_reprocess_unchanged_allows_already_processed_files(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_succeeded(session, "p/a.json", body)
    _check(session, s3_client, reprocess_unchanged=True)


def test_rejects_file_reuploaded_with_identical_content(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_succeeded(session, "p/a.json", body, etag='"old-upload"')
    with pytest.raises(ValueError, match="all 1 were already processed"):
        _check(session, s3_client)


def test_new_source_has_nothing_processed_yet(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_succeeded(session, "p/a.json", body)
    _check(session, s3_client, source_id="")


def test_rejects_when_no_file_has_usable_text(session: Session) -> None:
    s3_client = _FakeS3(
        {
            "p/empty.json": json.dumps({"text": ""}).encode(),
            "p/list.json": b"[]",
            "p/broken.json": b"not json",
            "p/binary.json": b"\xff\xfe",
        }
    )
    with pytest.raises(ValueError, match="No new JSON files with a non-empty text field"):
        _check(session, s3_client)


def test_skips_unusable_files_to_find_a_usable_one(session: Session) -> None:
    s3_client = _FakeS3({"p/a.json": b"not json", "p/b.json": _article()})
    _check(session, s3_client)
    assert s3_client.reads == ["p/a.json", "p/b.json"]


def test_gives_up_checking_and_allows_run_after_reading_limit(session: Session) -> None:
    objects = {f"p/{index:02d}.json": b"not json" for index in range(12)}
    s3_client = _FakeS3(objects)
    _check(session, s3_client)
    assert len(s3_client.reads) == 10


def test_rejects_when_every_file_is_being_processed_by_another_run(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_processing(session, "p/a.json", body, lease_minutes=10)
    with pytest.raises(ValueError, match="all 1 were already processed or are being processed"):
        _check(session, s3_client)


def test_counts_processed_and_in_progress_files_together(session: Session) -> None:
    body_a = _article("A.")
    body_b = _article("B.")
    s3_client = _FakeS3({"p/a.json": body_a, "p/b.json": body_b})
    _record_succeeded(session, "p/a.json", body_a)
    _record_processing(session, "p/b.json", body_b, lease_minutes=10)
    with pytest.raises(ValueError, match="all 2 were already processed or are being processed"):
        _check(session, s3_client)


def test_in_progress_file_is_skipped_even_when_reprocessing(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_processing(session, "p/a.json", body, lease_minutes=10)
    with pytest.raises(ValueError, match="being processed by another run"):
        _check(session, s3_client, reprocess_unchanged=True)


def test_passes_when_processing_lease_has_expired(session: Session) -> None:
    body = _article()
    s3_client = _FakeS3({"p/a.json": body})
    _record_processing(session, "p/a.json", body, lease_minutes=-10)
    _check(session, s3_client)


def test_passes_when_another_file_is_new_despite_one_in_progress(session: Session) -> None:
    body_a = _article("A.")
    body_b = _article("B.")
    s3_client = _FakeS3({"p/a.json": body_a, "p/b.json": body_b})
    _record_processing(session, "p/a.json", body_a, lease_minutes=10)
    _check(session, s3_client)
