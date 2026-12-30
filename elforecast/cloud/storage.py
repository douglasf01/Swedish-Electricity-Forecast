"""Where the database, the models and the published state live between runs.

Locally that is just the data directory. In the cloud the job copies the files down from a
bucket (Cloud Storage on Google Cloud, Blob Storage on Azure), works on them and copies them
back, and the web service reads only state.json. Access is by the identity the job or the
service runs as, so there is no key or connection string anywhere.
"""

from __future__ import annotations

from pathlib import Path

from ..config import Settings

DB_BLOB = "elforecast.sqlite"
STATE_BLOB = "state.json"


class LocalStorage:
    def __init__(self, settings: Settings):
        self.settings = settings

    def pull(self) -> None:
        pass

    def push(self) -> None:
        pass

    def read_state(self) -> bytes | None:
        path = self.settings.state_path
        return path.read_bytes() if path.exists() else None


class GcsStorage:
    def __init__(self, settings: Settings, bucket=None):
        """`bucket` is a ready Bucket, which the tests pass as an in-memory stand-in."""
        self.settings = settings
        self.bucket = bucket or self._connect(settings)
        # Cloud Storage numbers every version of an object. Generation 0 means "no object".
        self._db_generation = 0

    @staticmethod
    def _connect(settings: Settings):
        from google.cloud import storage

        return storage.Client().bucket(settings.gcs_bucket)

    def pull(self) -> None:
        """Download the database and the model files."""
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        database = self.bucket.get_blob(DB_BLOB)
        if database is None:
            self._db_generation = 0
        else:
            database.download_to_filename(str(self.settings.db_path))
            self._db_generation = database.generation
        for blob in self.bucket.list_blobs(prefix="models/"):
            path = self.settings.data_dir / blob.name
            path.parent.mkdir(parents=True, exist_ok=True)
            blob.download_to_filename(str(path))

    def push(self) -> None:
        """Upload the results. The database is only replaced if it is still the version that
        was downloaded, or still missing, so two overlapping runs cannot silently overwrite
        each other. The run that lost gets google.api_core.exceptions.PreconditionFailed."""
        self.bucket.blob(DB_BLOB).upload_from_filename(
            str(self.settings.db_path), if_generation_match=self._db_generation
        )

        local = {
            path.relative_to(self.settings.data_dir).as_posix(): path
            for path in self.settings.model_dir.rglob("*")
            if path.is_file()
        }
        remote = {blob.name for blob in self.bucket.list_blobs(prefix="models/")}
        for name in remote - set(local):
            self.bucket.blob(name).delete()
        for name in set(local) - remote:
            self.bucket.blob(name).upload_from_filename(str(local[name]))
        self.bucket.blob(STATE_BLOB).upload_from_filename(
            str(self.settings.state_path), content_type="application/json"
        )

    def read_state(self) -> bytes | None:
        from google.api_core.exceptions import NotFound

        try:
            return self.bucket.blob(STATE_BLOB).download_as_bytes()
        except NotFound:
            return None


class AzureStorage:
    def __init__(self, settings: Settings, container=None):
        """`container` is a ready ContainerClient, which the tests pass for a local emulator."""
        self.settings = settings
        self.container = container or self._connect(settings)
        self._db_etag: str | None = None

    @staticmethod
    def _connect(settings: Settings):
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import ContainerClient

        return ContainerClient(
            settings.azure_account_url,
            settings.azure_container,
            credential=DefaultAzureCredential(),
        )

    def pull(self) -> None:
        """Download the database and the model files."""
        from azure.core.exceptions import ResourceNotFoundError

        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            download = self.container.download_blob(DB_BLOB)
            self.settings.db_path.write_bytes(download.readall())
            self._db_etag = download.properties.etag
        except ResourceNotFoundError:
            self._db_etag = None
        for blob in self.container.list_blobs(name_starts_with="models/"):
            path = self.settings.data_dir / blob.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.container.download_blob(blob.name).readall())

    def push(self) -> None:
        """Upload the results. The database is only replaced if nobody else changed it since the
        download, so two overlapping runs cannot silently overwrite each other."""
        from azure.core import MatchConditions

        condition = (
            {"etag": self._db_etag, "match_condition": MatchConditions.IfNotModified}
            if self._db_etag
            else {"match_condition": MatchConditions.IfMissing}
        )
        with self.settings.db_path.open("rb") as data:
            self.container.upload_blob(DB_BLOB, data, overwrite=True, **condition)

        local = {
            str(path.relative_to(self.settings.data_dir)): path
            for path in self.settings.model_dir.rglob("*")
            if path.is_file()
        }
        remote = {blob.name for blob in self.container.list_blobs(name_starts_with="models/")}
        for name in remote - set(local):
            self.container.delete_blob(name)
        for name in set(local) - remote:
            self._upload(name, local[name])
        self._upload(STATE_BLOB, self.settings.state_path)

    def _upload(self, name: str, path: Path) -> None:
        with path.open("rb") as data:
            self.container.upload_blob(name, data, overwrite=True)

    def read_state(self) -> bytes | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self.container.download_blob(STATE_BLOB).readall()
        except ResourceNotFoundError:
            return None


def make_storage(settings: Settings) -> LocalStorage | GcsStorage | AzureStorage:
    if settings.storage == "gcs":
        return GcsStorage(settings)
    if settings.storage == "azure":
        return AzureStorage(settings)
    return LocalStorage(settings)
