import pytest

from medical_iot.api.auth import ApiError
from medical_iot.api.cursors import Cursors


def test_cursor_bound_to_actor_and_filters():
    codec = Cursors("x" * 64)
    scope = codec.scope("alice", "devices", {"health": "healthy"})
    token = codec.encode(scope, ["PUMP-00001"], "2026-12-11T00:00:00Z")
    assert codec.decode(token, scope)["last"] == ["PUMP-00001"]
    for wrong in (
        codec.scope("bob", "devices", {"health": "healthy"}),
        codec.scope("alice", "devices", {"health": "offline"}),
    ):
        with pytest.raises(ApiError):
            codec.decode(token, wrong)
    with pytest.raises(ApiError):
        codec.decode(token[:-5] + "wrong", scope)
