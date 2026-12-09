"""Messages carry the stamp a recipient requires, even right after its first announce."""

import pytest

import RNS.vendor.umsgpack as umsgpack
from tests.test_reactions import PEER
from tests.test_replies import FakeConversation, service  # noqa: F401 (fixture)

DEST = bytes.fromhex(PEER)


class FakeRouter:
    def __init__(self, cost=None):
        self.costs = {} if cost is None else {DEST: cost}
        self.updates = []

    def get_outbound_stamp_cost(self, destination_hash):
        return self.costs.get(destination_hash)

    def update_stamp_cost(self, destination_hash, stamp_cost):
        self.updates.append(stamp_cost)
        self.costs[destination_hash] = stamp_cost


class RecordingConversation(FakeConversation):
    """Notes the cost LXMF would apply when NomadNet hands the message over."""

    def __init__(self, router):
        super().__init__()
        self.router = router
        self.cost_at_send = []

    def send(self, content="", title="", fields=None):
        self.cost_at_send.append(self.router.costs.get(DEST))
        return super().send(content=content, title=title, fields=fields)


@pytest.fixture
def send(service, monkeypatch):
    service.peer_known = lambda dest: True
    monkeypatch.setattr("retchat.reticulum_service.RNS.Transport.hops_to", lambda h: 1)

    def run(app_data, known_cost=None):
        router = FakeRouter(known_cost)
        conv = RecordingConversation(router)
        service.conversation = lambda dest: conv
        service.app.message_router = router
        monkeypatch.setattr("retchat.reticulum_service.RNS.Identity.recall_app_data",
                            lambda h: app_data if h == DEST else None)
        result = service.send_message(PEER, "hallo")
        return router, conv, result
    return run


def test_cost_from_announce_is_set_before_sending(send):
    router, conv, _ = send(umsgpack.packb([b"Alice", 20]))
    assert router.updates == [20] and conv.cost_at_send == [20]


def test_known_cost_is_left_alone(send):
    router, conv, _ = send(umsgpack.packb([b"Alice", 20]), known_cost=20)
    assert router.updates == [] and conv.cost_at_send == [20]


def test_dropped_cost_is_taken_over(send):
    router, conv, _ = send(umsgpack.packb([b"Alice", None]), known_cost=20)
    assert router.updates == [None] and conv.cost_at_send == [None]


def test_without_announce_data_nothing_changes(send):
    router, conv, _ = send(None, known_cost=8)
    assert router.updates == [] and conv.cost_at_send == [8]


def test_errors_do_not_stop_sending(send):
    _, conv, result = send(b"\x93garbage")
    assert len(conv.sent) == 1 and not result["message_hash"].startswith("out_")
