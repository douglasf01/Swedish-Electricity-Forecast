"""The Cloud Storage adapter runs against an in-memory stand-in for a bucket, which keeps the
two rules of the real service that the adapter relies on: every write gives the object a new
generation, and a write with a generation condition fails if the object has moved on.

The Blob Storage adapter runs against the Azurite emulator when AZURITE_CONNECTION_STRING is
set, and is skipped otherwise:

    docker run -p 10000:10000 mcr.microsoft.com/azure-storage/azurite azurite-blob --blobHost 0.0.0.0
"""

import os
import uuid
from pathlib import Path

import pytest
from google.api_core.exceptions import NotFound, PreconditionFailed

from elforecast.cloud.storage import AzureStorage, GcsStorage, LocalStorage
from elforecast.config import Settings

CONNECTION = os.environ.get("AZURITE_CONNECTION_STRING")


def test_local_storage_reads_the_state_file(settings):
    storage = LocalStorage(settings)
    assert storage.read_state() is None
    settings.state_path.write_text('{"ok": true}')
    assert storage.read_state() == b'{"ok": true}'


@pytest.fixture
def container():
    from azure.storage.blob import ContainerClient

    client = ContainerClient.from_connection_string(CONNECTION, f"test-{uuid.uuid4().hex[:12]}")
    client.create_container()
    yield client
    client.delete_container()


def write_run(settings: Settings, database: bytes, models: dict[str, bytes]) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.db_path.write_bytes(database)
    settings.state_path.write_text('{"run": true}')
    for name, content in models.items():
        path = settings.model_dir / name / "q50.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


class FakeBlob:
    def __init__(self, bucket: "FakeBucket", name: str, generation: int | None = None):
        self.bucket, self.name, self.generation = bucket, name, generation

    def upload_from_filename(self, filename, if_generation_match=None, content_type=None):
        current = self.bucket.objects.get(self.name)
        generation = current[1] if current else 0
        if if_generation_match is not None and generation != if_generation_match:
            raise PreconditionFailed("the object has another generation")
        self.bucket.counter += 1
        self.bucket.objects[self.name] = (Path(filename).read_bytes(), self.bucket.counter)

    def download_to_filename(self, filename):
        Path(filename).write_bytes(self.download_as_bytes())

    def download_as_bytes(self) -> bytes:
        if self.name not in self.bucket.objects:
            raise NotFound(self.name)
        return self.bucket.objects[self.name][0]

    def delete(self):
        del self.bucket.objects[self.name]


class FakeBucket:
    def __init__(self):
        self.objects: dict[str, tuple[bytes, int]] = {}
        self.counter = 0

    def blob(self, name: str) -> FakeBlob:
        return FakeBlob(self, name)

    def get_blob(self, name: str) -> FakeBlob | None:
        if name not in self.objects:
            return None
        return FakeBlob(self, name, self.objects[name][1])

    def list_blobs(self, prefix: str = "") -> list[FakeBlob]:
        return [FakeBlob(self, name) for name in sorted(self.objects) if name.startswith(prefix)]


def test_gcs_a_second_machine_gets_what_the_first_one_pushed(tmp_path):
    bucket = FakeBucket()
    first = Settings(data_dir=tmp_path / "a")
    storage = GcsStorage(first, bucket)
    assert storage.read_state() is None
    storage.pull()  # nothing there yet
    write_run(first, b"db-1", {"price-1": b"champion", "price-2": b"challenger"})
    storage.push()

    second = Settings(data_dir=tmp_path / "b")
    other = GcsStorage(second, bucket)
    other.pull()
    assert second.db_path.read_bytes() == b"db-1"
    assert (second.model_dir / "price-2" / "q50.txt").read_bytes() == b"challenger"
    assert other.read_state() == b'{"run": true}'

    # A retired model's files disappear from the bucket on the next push.
    (second.model_dir / "price-1" / "q50.txt").unlink()
    (second.model_dir / "price-1").rmdir()
    second.db_path.write_bytes(b"db-2")
    second.state_path.write_text("{}")
    other.push()
    assert set(bucket.objects) == {"elforecast.sqlite", "state.json", "models/price-2/q50.txt"}
    assert bucket.objects["elforecast.sqlite"][0] == b"db-2"


def test_gcs_a_run_that_lost_the_race_does_not_overwrite_the_database(tmp_path):
    bucket = FakeBucket()
    seed = Settings(data_dir=tmp_path / "seed")
    seeding = GcsStorage(seed, bucket)
    seeding.pull()
    write_run(seed, b"db-0", {})
    seeding.push()

    slow = GcsStorage(Settings(data_dir=tmp_path / "slow"), bucket)
    fast = GcsStorage(Settings(data_dir=tmp_path / "fast"), bucket)
    slow.pull()
    fast.pull()
    write_run(fast.settings, b"db-fast", {})
    fast.push()
    write_run(slow.settings, b"db-slow", {})
    with pytest.raises(PreconditionFailed):
        slow.push()
    assert bucket.objects["elforecast.sqlite"][0] == b"db-fast"


def test_gcs_two_first_runs_cannot_both_create_the_database(tmp_path):
    bucket = FakeBucket()
    one = GcsStorage(Settings(data_dir=tmp_path / "one"), bucket)
    two = GcsStorage(Settings(data_dir=tmp_path / "two"), bucket)
    one.pull()
    two.pull()
    write_run(one.settings, b"db-one", {})
    one.push()
    write_run(two.settings, b"db-two", {})
    with pytest.raises(PreconditionFailed):
        two.push()
    assert bucket.objects["elforecast.sqlite"][0] == b"db-one"


@pytest.mark.skipif(not CONNECTION, reason="needs the Azurite emulator")
def test_a_second_machine_gets_what_the_first_one_pushed(container, tmp_path):
    first = Settings(data_dir=tmp_path / "a")
    storage = AzureStorage(first, container)
    storage.pull()  # nothing there yet
    write_run(first, b"db-1", {"price-1": b"champion", "price-2": b"challenger"})
    storage.push()

    second = Settings(data_dir=tmp_path / "b")
    other = AzureStorage(second, container)
    other.pull()
    assert second.db_path.read_bytes() == b"db-1"
    assert (second.model_dir / "price-2" / "q50.txt").read_bytes() == b"challenger"
    assert other.read_state() == b'{"run": true}'

    # A retired model's files disappear from the container on the next push.
    (second.model_dir / "price-1" / "q50.txt").unlink()
    (second.model_dir / "price-1").rmdir()
    second.db_path.write_bytes(b"db-2")
    second.state_path.write_text("{}")
    other.push()
    names = {blob.name for blob in container.list_blobs()}
    assert names == {"elforecast.sqlite", "state.json", "models/price-2/q50.txt"}


@pytest.mark.skipif(not CONNECTION, reason="needs the Azurite emulator")
def test_a_run_that_lost_the_race_does_not_overwrite_the_database(container, tmp_path):
    from azure.core.exceptions import ResourceModifiedError

    seed = Settings(data_dir=tmp_path / "seed")
    seeding = AzureStorage(seed, container)
    seeding.pull()
    write_run(seed, b"db-0", {})
    seeding.push()

    slow = AzureStorage(Settings(data_dir=tmp_path / "slow"), container)
    fast = AzureStorage(Settings(data_dir=tmp_path / "fast"), container)
    slow.pull()
    fast.pull()
    write_run(fast.settings, b"db-fast", {})
    fast.push()
    write_run(slow.settings, b"db-slow", {})
    with pytest.raises(ResourceModifiedError):
        slow.push()
    assert container.download_blob("elforecast.sqlite").readall() == b"db-fast"


@pytest.mark.skipif(not CONNECTION, reason="needs the Azurite emulator")
def test_two_first_runs_cannot_both_create_the_database(container, tmp_path):
    from azure.core.exceptions import ResourceExistsError

    one = AzureStorage(Settings(data_dir=tmp_path / "one"), container)
    two = AzureStorage(Settings(data_dir=tmp_path / "two"), container)
    one.pull()
    two.pull()
    write_run(one.settings, b"db-one", {})
    one.push()
    write_run(two.settings, b"db-two", {})
    with pytest.raises(ResourceExistsError):
        two.push()
