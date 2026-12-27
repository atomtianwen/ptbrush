import threading
from contextlib import contextmanager
from datetime import datetime

from flask import Blueprint, jsonify, request

from web.auth import login_required

api_torrents_bp = Blueprint("api_torrents", __name__)

_refresh_lock = threading.Lock()
_refresh_state = {"running": False, "started_at": "", "finished_at": "", "error": ""}

ACTIONS = {
    "stop": "stop_torrent",
    "start": "start_torrent",
    "reannounce": "reannounce_torrent",
}


@contextmanager
def _brush_service():
    from tasks.services import BrushService

    service = BrushService()
    try:
        yield service
    finally:
        try:
            service._qb.close()
        except Exception:
            pass


@api_torrents_bp.route("/api/torrents")
@login_required
def list_torrents():
    try:
        with _brush_service() as service:
            return jsonify(service.seedbox_overview())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@api_torrents_bp.route("/api/torrents/<torrent_hash>/<action>", methods=["POST"])
@login_required
def torrent_action(torrent_hash, action):
    method = ACTIONS.get(action)
    if not method:
        return jsonify({"error": "不支持的操作"}), 400
    try:
        with _brush_service() as service:
            if not service._qb.owns_torrent(torrent_hash):
                return jsonify({"error": "种子不存在或不由 ptbrush 管理"}), 404
            getattr(service._qb, method)(torrent_hash)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@api_torrents_bp.route("/api/torrents/<torrent_hash>", methods=["DELETE"])
@login_required
def delete_torrent(torrent_hash):
    delete_files = request.args.get("delete_files", "1") != "0"
    try:
        with _brush_service() as service:
            if not service._qb.owns_torrent(torrent_hash):
                return jsonify({"error": "种子不存在或不由 ptbrush 管理"}), 404
            service._qb.delete_torrent(torrent_hash, delete_files=delete_files)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _now_text():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _run_site_refresh():
    error = ""
    try:
        from tasks.services import PtTorrentService

        PtTorrentService().fetcher()
    except Exception as e:
        error = str(e)
    with _refresh_lock:
        _refresh_state.update(running=False, finished_at=_now_text(), error=error)


def _start_site_refresh() -> bool:
    with _refresh_lock:
        if _refresh_state["running"]:
            return False
        _refresh_state.update(running=True, started_at=_now_text(), error="")
    threading.Thread(target=_run_site_refresh, daemon=True).start()
    return True


def _refresh_snapshot() -> dict:
    with _refresh_lock:
        return dict(_refresh_state)


@api_torrents_bp.route("/api/seedbox/refresh", methods=["POST"])
@login_required
def seedbox_refresh():
    started = _start_site_refresh()
    return jsonify({"started": started, "refresh": _refresh_snapshot()})


@api_torrents_bp.route("/api/seedbox/check")
@login_required
def seedbox_check():
    try:
        with _brush_service() as service:
            data = service.seedbox_preview()
        data["refresh"] = _refresh_snapshot()
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@api_torrents_bp.route("/api/seedbox/add", methods=["POST"])
@login_required
def seedbox_add():
    payload = request.get_json(silent=True) or {}
    site = payload.get("site")
    torrent_id = payload.get("torrent_id")
    if not site or not torrent_id:
        return jsonify({"error": "缺少 site 或 torrent_id"}), 400
    try:
        with _brush_service() as service:
            result = service.seedbox_manual_add(site, str(torrent_id))
        if not result.get("ok"):
            return jsonify({"error": result.get("error")}), 409
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
