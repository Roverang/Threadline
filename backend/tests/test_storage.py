import io

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app.storage import LocalStorage, S3Storage, StorageError


def test_local_round_trip(tmp_path):
    storage = LocalStorage(tmp_path / "root")
    storage.put("w/d", io.BytesIO(b"data"))
    with storage.open("w/d") as file:
        assert file.read() == b"data"
    assert [p.name for p in (tmp_path / "root" / "w").iterdir()] == ["d"]  # no partial files
    storage.delete("w/d")
    storage.delete("w/d")  # already gone is fine
    with pytest.raises(StorageError):
        storage.open("w/d")


@pytest.mark.parametrize("key", ["../outside", "a/../../outside", ""])
def test_local_keys_cannot_escape(tmp_path, key):
    with pytest.raises(ValueError, match="escapes"):
        LocalStorage(tmp_path / "root").put(key, io.BytesIO(b"x"))


def test_s3_requests():
    """Checks the requests against botocore's S3 model; no real bucket is involved."""
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"
    )
    storage = S3Storage(client, "bucket")
    where = {"Bucket": "bucket", "Key": "w/d"}
    source = io.BytesIO(b"data")
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, {**where, "Body": source})
        storage.put("w/d", source)

        body = StreamingBody(io.BytesIO(b"data"), 4)
        stub.add_response("get_object", {"Body": body}, where)
        with storage.open("w/d") as file:
            assert file.seekable()
            assert file.read() == b"data"

        stub.add_client_error("get_object", "NoSuchKey", expected_params=where)
        with pytest.raises(StorageError):
            storage.open("w/d")

        stub.add_response("delete_object", {}, where)
        storage.delete("w/d")
        stub.assert_no_pending_responses()
