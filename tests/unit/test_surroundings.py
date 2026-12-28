import httpx
import pytest

from chargeontheroad.sources import amenities
from chargeontheroad.sources.amenities import BATCH, IDLE_S, LONGEST_S, PAUSE_S, Surroundings
from chargeontheroad.sources.france import Group, Site
from chargeontheroad.store import Store


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "chargers.sqlite")
    sites = [Site(f"s{i:02}", "A", "N", 46 + i / 100, 5.0, [Group(50 + i, 1)]) for i in range(BATCH + 5)]
    store.replace_sites("france", sites, {})
    return store


class Server:
    def __init__(self, *states):
        self.states, self.bodies = list(states), []

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))

    def __call__(self, request):
        self.bodies.append(request.content.decode())
        state = self.states.pop(0) if self.states else 200
        if state is None:
            raise httpx.ConnectError("refused")
        snack = {"type": "node", "lat": 46.44, "lon": 5.0, "tags": {"amenity": "cafe", "name": "Chez Lui"}}
        return httpx.Response(state, json={"elements": [snack]})


def test_every_charger_is_read_once_the_powerful_ones_first(store):
    server, surroundings = Server(), Surroundings(store, "test")
    with server.client() as client:
        assert [surroundings.step(client) for _ in range(3)] == [PAUSE_S, PAUSE_S, IDLE_S]

    assert len(server.bodies) == 2
    assert "46.44000" in server.bodies[0] and "46.00000" not in server.bodies[0]
    assert store.amenities(["s44", "s00", "other"]) == {"s44": {"cafe": ["Chez Lui"]}, "s00": {}}


def test_a_server_that_refuses_is_asked_less_and_less(store):
    server, surroundings = Server(*[None, 429] * 6), Surroundings(store, "test")
    with server.client() as client:
        waits = [surroundings.step(client) for _ in range(12)]
        assert waits == sorted(waits) and waits[0] > PAUSE_S and waits[-1] == LONGEST_S
        assert store.amenities(["s44"]) == {}
        assert surroundings.step(client) == PAUSE_S  # back to normal
    assert store.amenities(["s44"])


def test_what_is_too_old_is_read_again(store, monkeypatch):
    server, surroundings = Server(), Surroundings(store, "test")
    with server.client() as client:
        while surroundings.step(client) != IDLE_S:
            pass
        monkeypatch.setattr(amenities, "KEEP", -amenities.KEEP)
        assert surroundings.step(client) == PAUSE_S
