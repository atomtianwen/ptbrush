from contextlib import contextmanager
from types import SimpleNamespace

from flask import Flask

from web.blueprints import api_torrents


def _patch_service(mocker, owns=True):
    qb = mocker.Mock()
    qb.owns_torrent.return_value = owns
    service = SimpleNamespace(_qb=qb)

    @contextmanager
    def fake_service():
        yield service

    mocker.patch.object(api_torrents, "_brush_service", fake_service)
    return qb


def _call(view, *args, query_string=None):
    app = Flask(__name__)
    with app.test_request_context(query_string=query_string or {}):
        response = view.__wrapped__(*args)
    if isinstance(response, tuple):
        return response[0].get_json(), response[1]
    return response.get_json(), 200


def test_stop_action_calls_qbittorrent(mocker):
    qb = _patch_service(mocker)

    data, status = _call(api_torrents.torrent_action, "abc", "stop")

    assert status == 200 and data == {"ok": True}
    qb.stop_torrent.assert_called_once_with("abc")


def test_unknown_action_is_rejected(mocker):
    qb = _patch_service(mocker)

    _, status = _call(api_torrents.torrent_action, "abc", "recheck")

    assert status == 400
    qb.owns_torrent.assert_not_called()


def test_action_rejects_torrent_not_managed_by_ptbrush(mocker):
    qb = _patch_service(mocker, owns=False)

    _, status = _call(api_torrents.torrent_action, "abc", "start")

    assert status == 404
    qb.start_torrent.assert_not_called()


def test_delete_can_keep_files(mocker):
    qb = _patch_service(mocker)

    _, status = _call(api_torrents.delete_torrent, "abc", query_string={"delete_files": "0"})

    assert status == 200
    qb.delete_torrent.assert_called_once_with("abc", delete_files=False)


def _patch_add_service(mocker, result):
    service = mocker.Mock()
    service.seedbox_manual_add.return_value = result

    @contextmanager
    def fake_service():
        yield service

    mocker.patch.object(api_torrents, "_brush_service", fake_service)
    return service


def _post_add(payload):
    app = Flask(__name__)
    with app.test_request_context(method="POST", json=payload):
        response = api_torrents.seedbox_add.__wrapped__()
    if isinstance(response, tuple):
        return response[0].get_json(), response[1]
    return response.get_json(), 200


def test_seedbox_add_requires_site_and_id(mocker):
    service = _patch_add_service(mocker, {"ok": True})

    _, status = _post_add({"site": "M-Team"})

    assert status == 400
    service.seedbox_manual_add.assert_not_called()


def test_seedbox_add_reports_rejection(mocker):
    _patch_add_service(mocker, {"ok": False, "error": "空间不足"})

    data, status = _post_add({"site": "M-Team", "torrent_id": 1})

    assert status == 409 and data["error"] == "空间不足"


def test_seedbox_add_passes_candidate(mocker):
    service = _patch_add_service(mocker, {"ok": True, "name": "demo", "evicted": []})

    data, status = _post_add({"site": "M-Team", "torrent_id": 1})

    assert status == 200 and data["name"] == "demo"
    service.seedbox_manual_add.assert_called_once_with("M-Team", "1")


def test_site_refresh_runs_once_at_a_time(mocker):
    thread_cls = mocker.patch.object(api_torrents.threading, "Thread")
    api_torrents._refresh_state.update(running=False)

    assert api_torrents._start_site_refresh() is True
    assert api_torrents._start_site_refresh() is False
    thread_cls.return_value.start.assert_called_once()

    api_torrents._refresh_state.update(running=False)
