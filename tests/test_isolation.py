"""Profiles stay with their own user and assistant, whatever fails."""

import asyncio
import json
from pathlib import Path
import runpy
import sqlite3

import pytest

from kinmem import ModelReply, QueryMemoryStores, SQLiteProfileStore

from conftest import chat_log, profile_store

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class Gateway:
    def __init__(self):
        self.calls = []

    async def complete(self, call):
        self.calls.append(call)
        return ModelReply('{"record_ids":[],"histories":[]}')


def profile(value):
    return {
        "core_ids": ["one"],
        "records": [{
            "id": "one", "subject": "User", "field": "name", "value": value,
            "status": "current", "dates": ["2026-01-01"], "source_ids": ["db:1"],
        }],
    }


def test_a_user_without_a_profile_never_gets_another_users():
    stores = QueryMemoryStores(Gateway(), profile_store(profile("Rae"), user="a"))
    assert stores.for_user("a") is not None
    assert stores.for_user("b") is None
    assert stores.for_user("A") is None


def test_a_profile_that_fails_to_load_leaves_others_usable_and_lends_nothing():
    db = sqlite3.connect(":memory:")
    for user, payload in [("a", profile("A")), ("b", {"core_ids": [], "records": []}), ("c", profile("C"))]:
        profile_store(payload, user=user, db=db)
    db.execute("UPDATE kinmem_profiles SET profile='{' WHERE user_id='a'")
    stores = QueryMemoryStores(Gateway(), SQLiteProfileStore(db, "demo"))
    assert stores.for_user("a") is stores.for_user("b") is None
    assert stores.for_user("c").records["one"]["value"] == "C"


@pytest.mark.asyncio
async def test_bound_handle_checks_caller_before_storage_or_model_calls():
    gateway = Gateway()
    profiles = profile_store(profile("Rae"), user="a")
    profiles.create_profile("b", profile("Lee"))
    stores = QueryMemoryStores(gateway, profiles)
    store = stores.for_user("a")
    with pytest.raises(PermissionError):
        await store.synthesize("Who am I?", "b")
    with pytest.raises(PermissionError):
        await store.update_from_compression("b", None)
    assert not gateway.calls
    for user, name, other in [("a", "Rae", "Lee"), ("b", "Lee", "Rae")]:
        result = await stores.for_user(user).synthesize("Who am I?", user)
        assert name in result.context and other not in result.context
        assert gateway.calls[-1].user_id == user
        assert other not in gateway.calls[-1].prompt


def test_archived_topics_stay_with_their_user():
    profiles = profile_store(profile("A"), user="a")
    profiles.create_profile("b", profile("B"))
    for user in ("a", "b"):
        payload, version = profiles.load_profile(user)
        profiles.save_profile(user, payload, version, topics={"same-id": {"owner": user}})
    assert profiles.load_topics("a", ["same-id"]) == {"same-id": {"owner": "a"}}
    assert profiles.load_topics("b", ["same-id"]) == {"same-id": {"owner": "b"}}
    assert profiles.load_topics("c", ["same-id"]) == {}


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    return runpy.run_path(str(EXAMPLES / "sqlite_chat.py"))


def test_two_users_of_two_assistants_with_the_same_ids(host):
    """Assistants `demo` and `other` both know users 1 and 2; only demo's user 1 gets the new fact."""
    log = chat_log()
    other = SQLiteProfileStore(log.db, "other")
    first = {}
    for uid in ("1", "2"):
        first[uid] = log.append(uid, "user", f"I'm user {uid}.", timestamp="2026-04-01")
        host["create_profile"](log.profiles, uid, first[uid])
        other.create_profile(uid, profile(f"other {uid}"))
    before = {(store.assistant_id, uid): store.load_profile(uid) for store in (log.profiles, other)
              for uid in ("1", "2")}
    log.append("1", "assistant", "Hello!", timestamp="2026-04-01")
    log.append("1", "user", "My play opens on June 2.", timestamp="2026-04-02")
    log.save_l1_batch("1", "Summary", log.get_messages_without_aggregate("1"), None, False,
                      update_memory=True, previous_originals=[])

    gateway = host["FixtureGateway"]()
    with pytest.raises(PermissionError):    # a log of another assistant never feeds this store
        asyncio.run(QueryMemoryStores(gateway, other).for_user("1").update_from_compression("1", log))
    asyncio.run(QueryMemoryStores(gateway, log.profiles).for_user("1").update_from_compression("1", log))

    after = {(store.assistant_id, uid): store.load_profile(uid) for store in (log.profiles, other)
             for uid in ("1", "2")}
    changed = [key for key in after if after[key] != before[key]]
    assert changed == [("demo", "1")]
    assert "June 2" in json.dumps(after[("demo", "1")])
    for (assistant, uid), (payload, _) in after.items():
        expected = f"I'm user {uid}." if assistant == "demo" else f"other {uid}"
        assert payload["records"][0]["value"] == expected
    log.db.close()
