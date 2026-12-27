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


def test_data_read_by_an_older_version_is_read_again(tmp_path, monkeypatch):
    updater = Updater(Settings(data_dir=tmp_path), Store(tmp_path / "db.sqlite"))
    asked = []
    for name in ("france", "switzerland", "service_areas"):
        updater._store.touch(name)
        monkeypatch.setattr(updater, f"_{name}", lambda client, name=name: asked.append(name))

    assert updater.run_once() and asked == ["france", "switzerland", "service_areas"]
    assert updater.run_once() and len(asked) == 3
