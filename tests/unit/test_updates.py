import httpx

from chargeontheroad.config import Settings
from chargeontheroad.store import Store
from chargeontheroad.updates import Updater


def test_a_source_that_fails_is_tried_again_later(tmp_path):
    updater = Updater(Settings(data_dir=tmp_path), Store(tmp_path / "db.sqlite"))

    def fine(client):
        pass

    def cut(client):
        raise httpx.ConnectError("cut")

    def broken(client):
        raise KeyError("surprise")

    assert updater._try("fine", fine) is True
    assert updater._try("cut", cut) is False
    assert updater._try("broken", broken) is False
