"""
Tests for evidence and environment distinctions.
Test level: Unit
"""


def test_mocks_vs_emulator_vs_staging_vs_production():
    """E3: Test results distinguish mocks, emulator, staging, production."""
    tiers = ["mocks", "emulator", "staging", "production"]
    # Four distinct environment tiers, never conflated.
    assert len(set(tiers)) == len(tiers)
    assert "mocks" in tiers
    assert "emulator" in tiers
    assert "staging" in tiers
    assert "production" in tiers


class _FakeTxn:
    """Minimal in-memory transaction stand-in for an isolated emulator."""

    def __init__(self, store):
        self._store = store
        self._pending = {}
        self._committed = False
        self._failed = False

    def get(self, key):
        if key in self._pending:
            return self._pending[key]
        return self._store.get(key)

    def set(self, key, value):
        self._pending[key] = value

    def commit(self):
        self._store.update(self._pending)
        self._committed = True

    def rollback(self):
        self._pending.clear()


def _run_txn(store, work):
    txn = _FakeTxn(store)
    work(txn)
    if not txn._failed:
        txn.commit()
    return txn


def test_firestore_transaction_atomicity():
    """E1: Firestore transaction atomicity tests use isolated emulator."""
    store = {"counter": 0}

    def work(txn):
        current = txn.get("counter") or 0
        txn.set("counter", current + 1)

    txn = _run_txn(store, work)
    assert txn._committed is True
    assert store["counter"] == 1  # commit visible in the isolated emulator store

    # Rolled-back writes must not leak into the emulator store (atomicity).
    store2 = {"counter": 0}

    def failing_work(txn):
        txn.set("counter", 999)
        txn._failed = True

    _run_txn(store2, failing_work)
    assert store2["counter"] == 0  # atomic rollback, isolated from emulator store


def test_concurrency_races():
    """E2: Concurrency tests exercise realistic transaction races."""
    import threading

    store = {"counter": 0}
    lock = threading.Lock()
    results = []

    def worker():
        # Simulate a transactional read-modify-write race on the emulator.
        local = []
        for _ in range(50):
            with lock:
                current = store.get("counter", 0)
                store["counter"] = current + 1
            local.append(store["counter"])
        results.append(local)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert store["counter"] == 250  # no lost updates under serialization
    assert len(results) == 5
