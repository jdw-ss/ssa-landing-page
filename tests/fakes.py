"""In-memory stand-in for the slice of google.cloud.firestore the partner
bridge uses (api/partner.py): documents with get/set/create/delete, a
transaction that reads then deletes or creates, and where(...).stream() with
the comparison its sweep queries need. Not collected by pytest (no test_
prefix); import it by name, never with `import *`.

Used with `firestore.transactional` monkeypatched to the identity, as
tests/test_partner_launch.py::test_jti_consumed_once does, so a transactional
function just runs once against the FakeTransaction.
"""

from __future__ import annotations

import operator

_OPS = {"==": operator.eq, "<": operator.lt, "<=": operator.le,
        ">": operator.gt, ">=": operator.ge}


class AlreadyExists(Exception):
    """What DocumentReference.create raises for an existing document."""


class FakeSnapshot:
    def __init__(self, ref, data):
        self.reference = ref
        self.id = ref.id
        self.exists = data is not None
        self._data = data

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class FakeDocRef:
    def __init__(self, collection, doc_id):
        self._collection = collection
        self.id = doc_id

    @property
    def _docs(self):
        return self._collection.docs

    def get(self, transaction=None):
        return FakeSnapshot(self, self._docs.get(self.id))

    def set(self, data, **kwargs):
        self._docs[self.id] = dict(data)

    def create(self, data):
        if self.id in self._docs:
            raise AlreadyExists(self.id)
        self._docs[self.id] = dict(data)

    def delete(self):
        self._docs.pop(self.id, None)


class FakeQuery:
    def __init__(self, collection, filters):
        self._collection = collection
        self._filters = filters

    def where(self, field, op, value):
        return FakeQuery(self._collection, self._filters + [(field, _OPS[op], value)])

    def stream(self):
        for doc_id, data in list(self._collection.docs.items()):
            if all(field in data and op(data[field], value)
                   for field, op, value in self._filters):
                yield FakeSnapshot(FakeDocRef(self._collection, doc_id), data)


class FakeCollection:
    def __init__(self, name):
        self.name = name
        self.docs: dict[str, dict] = {}

    def document(self, doc_id):
        return FakeDocRef(self, doc_id)

    def where(self, field, op, value):
        return FakeQuery(self, [(field, _OPS[op], value)])

    def stream(self):
        return FakeQuery(self, []).stream()


class FakeTransaction:
    def create(self, ref, data):
        ref.create(data)

    def set(self, ref, data, **kwargs):
        ref.set(data)

    def delete(self, ref):
        ref.delete()


class FakeFirestore:
    def __init__(self):
        self.collections: dict[str, FakeCollection] = {}

    def collection(self, name):
        return self.collections.setdefault(name, FakeCollection(name))

    def transaction(self):
        return FakeTransaction()

    def docs(self, name) -> dict[str, dict]:
        return self.collection(name).docs
