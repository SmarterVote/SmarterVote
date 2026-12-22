"""In-memory Firestore and Cloud Storage for tests, with the write preconditions the API relies on."""

import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from google.api_core import exceptions as gexc
from google.api_core.exceptions import NotFound, PreconditionFailed, ServiceUnavailable
from google.cloud.firestore_v1 import SERVER_TIMESTAMP

OPERATORS = {
    "==": lambda stored, value: stored == value,
    "in": lambda stored, value: stored in value,
    ">=": lambda stored, value: type(stored) is type(value) and stored >= value,
}


class FakeSnapshot:
    def __init__(self, reference, entry):
        self.reference = reference
        self.id = reference.id
        self.exists = entry is not None
        self.update_time = entry[1] if entry else None
        self._data = copy.deepcopy(entry[0]) if entry else None

    def to_dict(self):
        return self._data


class FakeDocument:
    def __init__(self, db, path):
        self.db, self.path, self.id = db, path, path[-1]

    def collection(self, name):
        return FakeQuery(self.db, (*self.path, name))

    def get(self):
        self.db.reads += 1
        return FakeSnapshot(self, self.db.docs.get(self.path))

    def set(self, data, merge=False):
        base = self.db.docs.get(self.path, ({}, 0))[0] if merge else {}
        self.db.write(self.path, {**base, **data})

    def create(self, data):
        if self.path in self.db.docs:
            raise gexc.AlreadyExists("exists")
        self.db.write(self.path, data)

    def update(self, data, option=None):
        if self.path not in self.db.docs:
            raise gexc.NotFound("missing")
        if option is not None and option != self.db.docs[self.path][1]:
            raise gexc.FailedPrecondition("changed")
        self.set(data, merge=True)

    def delete(self):
        self.db.docs.pop(self.path, None)


class FakeQuery:
    def __init__(self, db, path, filters=(), order=None, descending=False, after=None, count=None):
        self.db, self.path = db, path
        self.state = {"filters": filters, "order": order, "descending": descending, "after": after, "count": count}

    def _with(self, **changes):
        return FakeQuery(self.db, self.path, **{**self.state, **changes})

    def document(self, doc_id):
        return FakeDocument(self.db, (*self.path, str(doc_id)))

    def where(self, field, op, value):
        return self._with(filters=(*self.state["filters"], (field, op, value)))

    def select(self, _fields):
        return self

    def order_by(self, field, direction="ASCENDING"):
        return self._with(order=field, descending=direction == "DESCENDING")

    def start_after(self, cursor):
        return self._with(after=cursor["__name__"])

    def limit(self, count):
        return self._with(count=count)

    def stream(self):
        paths = sorted(p for p in self.db.docs if p[:-1] == self.path)
        snapshots = [FakeSnapshot(FakeDocument(self.db, p), self.db.docs[p]) for p in paths]
        for field, op, value in self.state["filters"]:
            snapshots = [s for s in snapshots if OPERATORS[op](s.to_dict().get(field), value)]
        if self.state["order"] not in (None, "__name__"):
            snapshots = [s for s in snapshots if s.to_dict().get(self.state["order"]) is not None]
            snapshots.sort(key=lambda s: str(s.to_dict()[self.state["order"]]))
        if self.state["descending"]:
            snapshots.reverse()
        if self.state["after"]:
            snapshots = [s for s in snapshots if s.id > self.state["after"]]
        snapshots = snapshots[: self.state["count"]]
        self.db.reads += len(snapshots)
        return iter(snapshots)


class FakeBatch:
    def __init__(self):
        self.refs = []

    def delete(self, ref):
        self.refs.append(ref)

    def commit(self):
        for ref in self.refs:
            ref.delete()


class FakeFirestore:
    def __init__(self):
        self.docs, self.version, self.reads = {}, 0, 0

    def write(self, path, data):
        self.version += 1
        now = datetime.now(timezone.utc)
        self.docs[path] = ({k: now if v is SERVER_TIMESTAMP else v for k, v in data.items()}, self.version)

    def collection(self, name):
        return FakeQuery(self, (name,))

    def batch(self):
        return FakeBatch()

    @staticmethod
    def write_option(last_update_time):
        return last_update_time

    def data(self, *path):
        entry = self.docs.get(path)
        return entry[0] if entry else None

    def all(self, name):
        return [data for path, (data, _) in self.docs.items() if path[:-1] == (name,)]


class FakeBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name, self.generation = bucket, name, None

    def _match(self, generation):
        current = self.bucket.blobs.get(self.name, (None, 0))[1]
        if generation is not None and generation != current:
            raise PreconditionFailed("generation changed")

    def exists(self):
        return self.name in self.bucket.blobs

    def reload(self):
        if not self.exists():
            raise NotFound("missing")
        self.generation = self.bucket.blobs[self.name][1]

    def download_as_text(self, if_generation_match=None):
        if not self.exists():
            raise NotFound("missing")
        self._match(if_generation_match)
        return self.bucket.blobs[self.name][0]

    def upload_from_string(self, text, content_type=None, if_generation_match=None):
        if self.bucket.before_write:
            self.bucket.before_write.pop()()
        self._match(if_generation_match)
        self.bucket.generation += 1
        self.bucket.blobs[self.name] = (text, self.bucket.generation)

    def delete(self, if_generation_match=None):
        if self.bucket.fail_deletes:
            raise ServiceUnavailable("outage")
        if not self.exists():
            raise NotFound("missing")
        self._match(if_generation_match)
        del self.bucket.blobs[self.name]


class FakeBucket:
    def __init__(self):
        self.blobs, self.generation = {}, 0
        self.before_write, self.fail_deletes, self.fail_copies = [], False, False

    @property
    def client(self):
        return SimpleNamespace(bucket=lambda _name: self)

    def blob(self, name):
        return FakeBlob(self, name)

    def copy_blob(self, blob, _bucket, name):
        if self.fail_copies:
            raise ServiceUnavailable("outage")
        self.put(name, self.get(blob.name))

    def put(self, name, data):
        self.generation += 1
        self.blobs[name] = (json.dumps(data), self.generation)

    def get(self, name):
        return json.loads(self.blobs[name][0]) if name in self.blobs else None

    def list_blobs(self, prefix, start_offset="", max_results=None):
        names = sorted(name for name in self.blobs if name.startswith(prefix) and name >= start_offset)
        return [self.blob(name) for name in names[:max_results]]
