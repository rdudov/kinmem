"""Profile ownership and sidecar reservations across one host's registry."""

import json

import pytest

from kinmem import ModelReply, QueryMemoryStores


class Gateway:
    def __init__(self):
        self.calls = []

    async def complete(self, call):
        self.calls.append(call)
        return ModelReply('{"record_ids":[],"histories":[]}')


def profile(path, value):
    path.write_text(json.dumps({
        "core_ids": ["one"],
        "records": [{
            "id": "one", "subject": "User", "field": "name", "value": value,
            "status": "current", "dates": ["2026-01-01"], "source_ids": ["db:1"],
        }],
    }), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("link", ["hardlink_to", "symlink_to"])
def test_profile_alias_does_not_create_a_second_binding(tmp_path, link):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    profile(first, "Rae")
    getattr(second, link)(first)
    stores = QueryMemoryStores(Gateway(), user_store_paths={"a": str(first), "b": str(second)})
    assert stores.writer_for_user("a") is not None
    assert stores.for_user("b") is stores.writer_for_user("b") is None


@pytest.mark.parametrize("other", [
    "a.archive.json", "a.txt", "a.json.lock", "a.json.compaction.lock", "a.json.update.lock",
])
@pytest.mark.parametrize("reverse", [True, False])
def test_overlapping_files_disable_both_stores_in_either_order(tmp_path, other, reverse):
    paths = [("a", profile(tmp_path / "a.json", "A")), ("b", profile(tmp_path / other, "B"))]
    stores = QueryMemoryStores(Gateway(), user_store_paths=dict(paths[::-1] if reverse else paths))
    assert not stores.has_any_store


def test_private_profile_cannot_be_exposed_through_shared_alias(tmp_path):
    path = tmp_path / "a.json"
    alias = tmp_path / "alias.json"
    profile(path, "A")
    alias.hardlink_to(path)
    stores = QueryMemoryStores(Gateway(), shared_store_path=str(alias), user_store_paths={"a": str(path)})
    assert stores.for_user("unregistered") is None
    assert not stores.has_any_store


@pytest.mark.asyncio
async def test_bound_handle_checks_caller_before_storage_or_model_calls(tmp_path):
    gateway = Gateway()
    stores = QueryMemoryStores(gateway, user_store_paths={
        "a": profile(tmp_path / "a.json", "Rae"),
        "b": profile(tmp_path / "b.json", "Lee"),
    })
    assert stores.for_user("unregistered") is None
    store = stores.for_user("a")
    with pytest.raises(PermissionError):
        await store.synthesize("Who am I?", "b")
    with pytest.raises(PermissionError):
        await store.update_from_compression("b", None)
    assert not gateway.calls
    assert not list(tmp_path.glob("*.lock"))
    for user, name, other in [("a", "Rae", "Lee"), ("b", "Lee", "Rae")]:
        result = await stores.for_user(user).synthesize("Who am I?", user)
        assert name in result.context and other not in result.context
        assert gateway.calls[-1].user_id == user
        assert other not in gateway.calls[-1].prompt


@pytest.mark.asyncio
async def test_shared_handle_is_read_only_even_when_called_directly(tmp_path):
    stores = QueryMemoryStores(Gateway(), shared_store_path=profile(tmp_path / "shared.json", "Public"))
    assert stores.writer_for_user("guest") is None
    store = stores.for_user("guest")
    assert "Public" in (await store.synthesize("Who?", "guest")).context
    with pytest.raises(PermissionError):
        await store.update_from_compression("guest", None)
    with pytest.raises(PermissionError):
        await store.compact_histories()
    assert not list(tmp_path.glob("*.lock"))


def test_archive_hard_link_to_another_profile_disables_both(tmp_path):
    a = profile(tmp_path / "a.json", "A")
    b = profile(tmp_path / "b.json", "B")
    (tmp_path / "a.archive.json").hardlink_to(b)
    stores = QueryMemoryStores(Gateway(), user_store_paths={"a": a, "b": b})
    assert not stores.has_any_store


def test_a_collision_leaves_unrelated_bindings_usable(tmp_path):
    stores = QueryMemoryStores(Gateway(), user_store_paths={
        "a": profile(tmp_path / "a.json", "A"),
        "b": profile(tmp_path / "a.txt", "B"),
        "c": profile(tmp_path / "c.json", "C"),
    })
    assert stores.for_user("a") is stores.for_user("b") is None
    assert stores.for_user("c").records["one"]["value"] == "C"
