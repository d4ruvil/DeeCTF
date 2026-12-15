"""
User-facing Routes - Container operations for players
"""

import logging

from flask import Blueprint, jsonify, request

from CTFd.models import db
from CTFd.utils import get_config
from CTFd.utils.decorators import (
    authed_only,
    during_ctf_time_only,
    ratelimit,
    require_verified_emails,
)
from CTFd.utils.modules import can_access_challenge
from CTFd.utils.user import get_current_user

from ..models.challenge import ContainerChallenge
from ..models.config import ContainerConfig
from ..models.instance import ContainerInstance
from ..services.container_service import SlotsFull, instances_per_team

logger = logging.getLogger(__name__)

user_bp = Blueprint("containers_user", __name__, url_prefix="/api/v1/containers")

# Injected by the plugin's load()
container_service = None
flag_service = None
anticheat_service = None


def set_services(c_service, f_service, a_service):
    """Inject services"""
    global container_service, flag_service, anticheat_service
    container_service = c_service
    flag_service = f_service
    anticheat_service = a_service


def get_account_id():
    """
    Get account ID based on CTF mode.

    Returns: (account_id, is_team_mode)
    """
    user = get_current_user()
    if not user:
        raise ValueError("User not authenticated")

    is_team_mode = get_config("user_mode") == "teams"
    if is_team_mode:
        if not user.team_id:
            raise ValueError("You must be on a team to access this feature")
        return user.team_id, True
    return user.id, False


def _serialize_instance(instance, challenge):
    """Build the JSON payload for an instance."""
    info = instance.connection_info or {}
    return {
        "instance_uuid": instance.uuid,
        "status": instance.status,
        "connection": {
            "host": instance.connection_host,
            "port": instance.connection_port,
            "ports": instance.connection_ports,
            "type": info.get("type"),
            "info": info.get("info"),
            "urls": info.get("urls"),
        },
        "expires_at": int(instance.expires_at.timestamp() * 1000)
        if instance.expires_at
        else None,
        "renewal_count": instance.renewal_count or 0,
        "max_renewals": challenge.get_max_renewals() if challenge else 0,
        "renew_minutes": _renew_minutes(),
    }


def _mine(challenge_id, user):
    """user id that keys the caller's own instance, or None when the team shares one (N = 1)."""
    return user.id if instances_per_team(challenge_id) > 1 else None


def _team_payload(challenge, account_id, user):
    """Per-member mode only: slot usage and the teammates' instances (read-only)."""
    slots = instances_per_team(challenge.id)
    if slots <= 1:
        return None
    active = container_service.team_instances(challenge.id, account_id)
    return {
        "slots": slots,
        "used": len(active),
        "teammates": [
            dict(
                _serialize_instance(i, challenge), owner=container_service.owner_name(i)
            )
            for i in active
            if i.user_id != user.id
        ],
    }


def _controlled_instance(data, user, account_id):
    """
    The running instance the caller may renew/stop: the team's shared one
    (N = 1) or their own (N > 1). Returns (instance, error_response).
    """
    challenge_id = int(data.get("challenge_id"))
    mine = _mine(challenge_id, user)
    q = ContainerInstance.query.filter_by(
        challenge_id=challenge_id, account_id=account_id, status="running"
    )
    if data.get("instance_uuid"):
        instance = q.filter_by(uuid=str(data["instance_uuid"])).first()
        if instance and mine and instance.user_id != user.id:
            owner = container_service.owner_name(instance)
            return None, (
                jsonify(
                    {
                        "error": f"This instance belongs to {owner}; you can only control your own"
                    }
                ),
                403,
            )
    else:
        instance = (q.filter_by(user_id=mine) if mine else q).first()
    if not instance:
        return None, (jsonify({"error": "No running container found"}), 404)
    return instance, None


def _renew_minutes():
    """Minutes added by one renewal, as configured by the admin."""
    try:
        return int(ContainerConfig.get("renew_extension_minutes", 5) or 5)
    except (TypeError, ValueError):
        return 5


@user_bp.route("/request", methods=["POST"])
@authed_only
@during_ctf_time_only
@require_verified_emails
@ratelimit(method="POST", limit=10, interval=60)
def request_container():
    """
    Request a new container or get the existing one.

    Body: {"challenge_id": 123}
    """
    try:
        data = request.get_json(silent=True) or {}
        challenge_id = data.get("challenge_id")
        if not challenge_id:
            return jsonify({"error": "challenge_id is required"}), 400

        try:
            challenge_id = int(challenge_id)
        except (TypeError, ValueError):
            return jsonify({"error": "challenge_id must be an integer"}), 400

        user = get_current_user()
        account_id, _ = get_account_id()

        challenge = ContainerChallenge.query.get(challenge_id)
        if not challenge:
            return jsonify({"error": "Challenge not found"}), 404

        if challenge.state != "visible":
            return jsonify({"error": "Challenge is not available"}), 403

        # Track gating: same Modules/Audiences check CTFd core applies to view/attempt.
        if not can_access_challenge(challenge, user):
            return jsonify({"error": "Challenge not found"}), 404

        mine = _mine(challenge_id, user)
        existing = container_service.get_active_instance(challenge_id, account_id, mine)
        if existing and (
            not existing.is_expired() or existing.status in ("pending", "provisioning")
        ):
            return jsonify(
                dict(
                    _serialize_instance(existing, challenge),
                    status="existing",
                    instance_status=existing.status,
                    team=_team_payload(challenge, account_id, user),
                )
            )

        # Per-team cap; per member when members run their own instances (N > 1).
        max_containers = int(
            ContainerConfig.get("container_max_concurrent_count", 3) or 3
        )
        running = ContainerInstance.query.filter_by(account_id=account_id)
        if mine:
            running = running.filter_by(user_id=user.id)
        running_count = running.filter(
            ContainerInstance.status.in_(["running", "provisioning", "pending"])
        ).count()

        if running_count >= max_containers:
            return jsonify(
                {
                    "error": f"You have reached the maximum number of concurrent containers ({max_containers})"
                }
            ), 403

        # DeeCTF ops: no twin starts for one team/challenge, and a global cap on concurrent starts.
        from CTFd.ops.limits import RETRY_AFTER, start_guard

        with start_guard(account_id, challenge_id, user_id=mine) as refused:
            if refused:
                status, message = refused
                return (
                    jsonify({"error": message, "retry_after": RETRY_AFTER}),
                    status,
                    {"Retry-After": str(RETRY_AFTER)},
                )
            instance = container_service.create_instance(
                challenge_id=challenge_id,
                account_id=account_id,
                user_id=user.id,
            )

        return jsonify(
            dict(
                _serialize_instance(instance, challenge),
                status="created",
                team=_team_payload(challenge, account_id, user),
            )
        )

    except SlotsFull as e:
        return jsonify({"error": str(e)}), 409
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        logger.error(f"Container request failed: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@user_bp.route("/info/<int:challenge_id>", methods=["GET"])
@authed_only
@during_ctf_time_only
@require_verified_emails
def get_container_info(challenge_id):
    """Get info about the running container for a challenge."""
    try:
        user = get_current_user()
        account_id, _ = get_account_id()
        challenge = ContainerChallenge.query.get(challenge_id)
        if not challenge:
            return jsonify({"error": "Challenge not found"}), 404

        team = _team_payload(challenge, account_id, user)
        instance = container_service.get_active_instance(
            challenge_id, account_id, _mine(challenge_id, user)
        )
        if not instance or instance.is_expired():
            return jsonify({"status": "not_found", "team": team})

        payload = dict(_serialize_instance(instance, challenge), team=team)
        # Do not write on every poll: only touch last_accessed_at when it is
        # actually stale, otherwise a 3s poll turns into a write storm.
        from datetime import datetime, timedelta

        now = datetime.utcnow()
        if not instance.last_accessed_at or now - instance.last_accessed_at > timedelta(
            seconds=60
        ):
            instance.last_accessed_at = now
            db.session.commit()

        return jsonify(payload)

    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        logger.error(f"Container info failed: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@user_bp.route("/renew", methods=["POST"])
@authed_only
@during_ctf_time_only
@require_verified_emails
@ratelimit(method="POST", limit=10, interval=60)
def renew_container():
    """Renew (extend) the container expiration."""
    try:
        data = request.get_json(silent=True) or {}
        challenge_id = data.get("challenge_id")
        if not challenge_id:
            return jsonify({"error": "challenge_id is required"}), 400

        user = get_current_user()
        account_id, _ = get_account_id()

        instance, refused = _controlled_instance(data, user, account_id)
        if refused:
            return refused

        instance = container_service.renew_instance(instance, user.id)
        challenge = ContainerChallenge.query.get(instance.challenge_id)

        return jsonify(
            {
                "success": True,
                "expires_at": int(instance.expires_at.timestamp() * 1000),
                "renewal_count": instance.renewal_count,
                "max_renewals": challenge.get_max_renewals() if challenge else 0,
            }
        )

    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        logger.error(f"Container renew failed: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@user_bp.route("/stop", methods=["POST"])
@authed_only
@during_ctf_time_only
@require_verified_emails
@ratelimit(method="POST", limit=10, interval=60)
def stop_container():
    """Stop the running container."""
    try:
        data = request.get_json(silent=True) or {}
        challenge_id = data.get("challenge_id")
        if not challenge_id:
            return jsonify({"error": "challenge_id is required"}), 400

        user = get_current_user()
        account_id, _ = get_account_id()

        instance, refused = _controlled_instance(data, user, account_id)
        if refused:
            return refused

        if container_service.stop_instance(instance, user.id, reason="manual"):
            return jsonify({"success": True})
        return jsonify({"error": "Failed to stop container"}), 500

    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        logger.error(f"Container stop failed: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500
