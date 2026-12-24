"""Handle sending notifications for Frigate via Firebase."""

import datetime
import ipaddress
import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from multiprocessing.synchronize import Event as MpEvent
from typing import Any
from urllib.parse import urlparse

import requests
from py_vapid import Vapid01
from pywebpush import WebPusher
from titlecase import titlecase

from frigate.comms.base_communicator import Communicator
from frigate.comms.config_updater import ConfigSubscriber
from frigate.config import FrigateConfig
from frigate.config.auth import AuthConfig
from frigate.config.camera.notification import NOTIFICATION_TTL_SECONDS
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import BASE_DIR, CONFIG_DIR
from frigate.models import User

logger = logging.getLogger(__name__)


@dataclass
class PushNotification:
    user: str
    payload: dict[str, Any]
    title: str
    message: str
    direct_url: str = ""
    image: str = ""
    notification_type: str = "alert"
    ttl: int = 0


# Push endpoints are opaque URLs but stay well under this in practice
MAX_ENDPOINT_LENGTH = 2048

# Suffixes that only ever resolve on the local network
INTERNAL_HOST_SUFFIXES = (".local", ".localdomain", ".internal", ".home.arpa")


# Published with a username after /notifications/register stores a subscription,
# so the running client picks it up without a restart.
NOTIFICATION_SUBSCRIPTIONS_TOPIC = "config/notification_subscriptions"


def validate_push_endpoint(endpoint: Any) -> str | None:
    """Return a reason the endpoint is unusable, or None when it is valid.

    Subscriptions are issued by the browser vendor's push service, so a valid
    endpoint is always a public https URL. Anything else is either a broken
    registration or an attempt to aim the notification sender somewhere it
    should not reach.
    """
    if not isinstance(endpoint, str) or not endpoint:
        return "endpoint must be a url"

    if len(endpoint) > MAX_ENDPOINT_LENGTH:
        return "endpoint is too long"

    try:
        parsed = urlparse(endpoint)
        port = parsed.port
    except ValueError:
        return "endpoint is not a valid url"

    if parsed.scheme != "https":
        return "endpoint must use https"

    if parsed.username or parsed.password:
        return "endpoint must not include credentials"

    if port is not None and port != 443:
        return "endpoint must use the default https port"

    hostname = parsed.hostname

    if not hostname:
        return "endpoint must include a hostname"

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None

    if address is not None:
        # A push service is never reachable at an address only this network can
        # route, so anything non-global is a misconfiguration at best
        if not address.is_global:
            return "endpoint must not use a private address"
    elif hostname == "localhost" or "." not in hostname:
        return "endpoint must use a fully qualified hostname"
    elif "" in hostname.split("."):
        return "endpoint hostname must not contain empty labels"
    elif hostname.endswith(INTERNAL_HOST_SUFFIXES):
        return "endpoint must not use an internal hostname"

    # The subscription token lives in the path
    if len(parsed.path) <= 1:
        return "endpoint must include a subscription path"

    return None


class _NoRedirectSession(requests.Session):
    """Session that never follows redirects.

    A push endpoint could otherwise redirect the send to an internal URL.
    """

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs["allow_redirects"] = False
        return super().request(*args, **kwargs)


_push_session = _NoRedirectSession()


def _vapid_audience(endpoint: str) -> str:
    parsed = urlparse(endpoint)
    return f"{parsed.scheme}://{parsed.netloc}"


def _build_web_pushers(user: str, subs: list[dict[str, Any]]) -> list[WebPusher]:
    """Build pushers for a user's stored subscriptions, skipping unusable ones."""
    pushers: list[WebPusher] = []

    for sub in subs:
        # Stored rows may predate registration validation, so only skip the
        # endpoints that would break building the VAPID audience
        endpoint = sub.get("endpoint") if isinstance(sub, dict) else None

        if not isinstance(endpoint, str):
            logger.warning(
                "Skipping notification subscription for %s: no endpoint", user
            )
            continue

        try:
            hostname = urlparse(endpoint).hostname or ""
        except ValueError:
            logger.warning(
                "Skipping notification subscription for %s: unparsable endpoint", user
            )
            continue

        if "" in hostname.split("."):
            logger.warning(
                "Skipping notification subscription for %s: invalid endpoint host %r",
                user,
                hostname,
            )
            continue

        # WebPusher decodes the stored keys and raises on malformed ones
        try:
            pushers.append(WebPusher(sub, requests_session=_push_session))
        except Exception:
            logger.warning("Skipping invalid notification subscription for %s", user)

    return pushers


class WebPushClient(Communicator):
    """Frigate wrapper for webpush client."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        self.config = config
        self.stop_event = stop_event
        self.claim_headers: dict[str, dict[str, str]] = {}
        self.refresh: int = 0
        self.web_pushers: dict[str, list[WebPusher]] = {}
        # guards claim_headers, refresh and web_pushers, so a send never picks
        # up a pusher without a valid claim for its push service
        self.registration_lock = threading.RLock()
        self.expired_subs: dict[str, list[str]] = {}
        self.expired_subs_lock = threading.Lock()
        self.cleanup_lock = threading.Lock()
        self.suspended_cameras: dict[str, int] = {
            c.name: 0  # type: ignore[misc]
            for c in self.config.cameras.values()
        }
        self.suspension_broadcaster: Callable[[str, Any, bool], None] | None = None
        self.config_lock = threading.Lock()
        # monotonic times, so a backward wall clock step can't hold every
        # notification in cooldown. -inf means none has been sent yet
        self.last_camera_notification_time: dict[str, float] = {
            c.name: float("-inf")  # type: ignore[misc]
            for c in self.config.cameras.values()
        }
        self.last_notification_time: float = float("-inf")
        self.user_cameras: dict[str, set[str]] = {}
        self.notification_queue: queue.Queue[PushNotification] = queue.Queue()
        self.notification_thread: threading.Thread | None = None
        self.suspension_thread: threading.Thread | None = None

        if not self.config.notifications.email:
            logger.warning("Email must be provided for push notifications to be sent.")

        # Pull keys from PEM or generate if they do not exist
        self.vapid = Vapid01.from_file(os.path.join(CONFIG_DIR, "notifications.pem"))

        users: Iterator[dict[str, Any]] = (
            User.select(User.username, User.notification_tokens).dicts().iterator()
        )
        for user in users:
            self.web_pushers[user["username"]] = _build_web_pushers(
                user["username"], user["notification_tokens"]
            )

        # notification and auth config updater
        self.global_config_subscriber = ConfigSubscriber("config/")
        self.config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [CameraConfigUpdateEnum.add, CameraConfigUpdateEnum.notifications],
        )
        self._refresh_user_cameras()

    def subscribe(self, receiver: Callable) -> None:
        """Wrapper for allowing dispatcher to subscribe."""
        pass

    def start(self) -> None:
        self.notification_thread = threading.Thread(
            target=self._process_notifications, daemon=True
        )
        self.notification_thread.start()
        self.suspension_thread = threading.Thread(
            target=self._process_suspensions, daemon=True
        )
        self.suspension_thread.start()

    def check_registrations(self) -> None:
        with self.registration_lock:
            # check for valid claim or create new one
            now = datetime.datetime.now().timestamp()
            if len(self.claim_headers) == 0 or self.refresh < now:
                self.refresh = int(
                    (datetime.datetime.now() + datetime.timedelta(hours=1)).timestamp()
                )
                endpoints: set[str] = set()

                # get a unique set of push endpoints
                for pushers in self.web_pushers.values():
                    for push in pushers:
                        endpoint: str = push.subscription_info["endpoint"]
                        endpoints.add(_vapid_audience(endpoint))

                # create new claim
                for endpoint in endpoints:
                    self._sign_claim(endpoint)

    def _sign_claim(self, audience: str) -> None:
        claim = {
            "sub": f"mailto:{self.config.notifications.email}",
            "aud": audience,
            "exp": self.refresh,
        }
        self.claim_headers[audience] = self.vapid.sign(claim)

    def cleanup_registrations(self) -> None:
        # concurrent cleanups would each restore what the other removed
        with self.cleanup_lock:
            with self.expired_subs_lock:
                expired_subs, self.expired_subs = self.expired_subs, {}

            for user, expired in expired_subs.items():
                user_subs = []

                # get all subscriptions, removing ones that are expired
                stored_user: User | None = User.get_or_none(User.username == user)

                # the user was deleted after the endpoint expired
                if stored_user is None:
                    continue

                for token in stored_user.notification_tokens:
                    if isinstance(token, dict) and token.get("endpoint") in expired:
                        continue

                    user_subs.append(token)

                # overwrite the database and reset web pushers
                User.update(notification_tokens=user_subs).where(
                    User.username == user
                ).execute()

                with self.registration_lock:
                    self.web_pushers[user] = _build_web_pushers(user, user_subs)

                logger.info(
                    f"Cleaned up {len(expired)} notification subscriptions for {user}"
                )

    def reload_web_pushers(self, user: str) -> None:
        """Rebuild a user's pushers from the database after a new registration."""
        stored_user: User | None = User.get_or_none(User.username == user)

        if stored_user is None:
            return

        pushers = _build_web_pushers(user, stored_user.notification_tokens)
        audiences = {_vapid_audience(p.subscription_info["endpoint"]) for p in pushers}

        with self.registration_lock:
            # Sign this user's push services again, even ones with a claim:
            # cleanup leaves claims behind that may have expired since. When all
            # claims have expired, the next check_registrations() signs them.
            if self.refresh > datetime.datetime.now().timestamp():
                for audience in audiences:
                    self._sign_claim(audience)

            # swap in a new dict, loops over the pushers outside the lock keep
            # iterating the old one
            self.web_pushers = {**self.web_pushers, user: pushers}

        # a user created after startup, like the first admin on a new install,
        # is missing from the camera access cache as well
        if user not in self.user_cameras:
            self._refresh_user_cameras()

    def suspend_notifications(self, camera: str, minutes: int) -> None:
        """Suspend notifications for a specific camera."""
        suspend_until = int(
            (datetime.datetime.now() + datetime.timedelta(minutes=minutes)).timestamp()
        )
        self.suspended_cameras[camera] = suspend_until
        logger.info(
            f"Notifications for {camera} suspended until {datetime.datetime.fromtimestamp(suspend_until).strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def unsuspend_notifications(self, camera: str) -> None:
        """Unsuspend notifications for a specific camera."""
        self.suspended_cameras[camera] = 0
        logger.info(f"Notifications for {camera} unsuspended")

    def is_camera_suspended(self, camera: str) -> bool:
        return datetime.datetime.now().timestamp() <= self.suspended_cameras[camera]

    def set_suspension_broadcaster(
        self, broadcaster: Callable[[str, Any, bool], None]
    ) -> None:
        """Register the callback used to broadcast suspension state changes."""
        self.suspension_broadcaster = broadcaster

    def _process_suspensions(self) -> None:
        while not self.stop_event.wait(1):
            self._clear_expired_suspensions()

    def _clear_expired_suspensions(self) -> None:
        """Reset and broadcast cameras whose suspension window has elapsed."""
        now = datetime.datetime.now().timestamp()
        for camera, suspended_until in list(self.suspended_cameras.items()):
            if suspended_until and now > suspended_until:
                self.unsuspend_notifications(camera)
                if self.suspension_broadcaster is not None:
                    self.suspension_broadcaster(
                        f"{camera}/notifications/suspended", "0", True
                    )

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """Wrapper for publishing when client is in valid state."""
        with self.config_lock:
            # check for updated global config (notifications, auth)
            while True:
                config_topic, config_payload = (
                    self.global_config_subscriber.check_for_update()
                )
                if config_topic is None:
                    break
                if config_topic == "config/notifications" and config_payload:
                    self.config.notifications = config_payload
                elif config_topic == NOTIFICATION_SUBSCRIPTIONS_TOPIC:
                    if isinstance(config_payload, str):
                        self.reload_web_pushers(config_payload)
                elif config_topic == "config/auth":
                    if isinstance(config_payload, AuthConfig):
                        self.config.auth = config_payload
                    self._refresh_user_cameras()

            updates = self.config_subscriber.check_for_updates()

            if "add" in updates:
                for camera in updates["add"]:
                    self.suspended_cameras[camera] = 0
                    self.last_camera_notification_time[camera] = float("-inf")

                self._refresh_user_cameras()

        if topic == "reviews":
            decoded = json.loads(payload)
            camera = decoded["before"]["camera"]
            camera_config = self.config.cameras.get(camera)

            if camera_config is None or not camera_config.notifications.enabled:
                return
            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_alert(decoded)
        if topic == "triggers":
            decoded = json.loads(payload)

            camera = decoded["camera"]
            name = decoded["name"]

            # ensure notifications are enabled and the specific trigger has
            # notification action enabled
            camera_config = self.config.cameras.get(camera)

            if (
                camera_config is None
                or not camera_config.notifications.enabled
                or name not in camera_config.semantic_search.triggers
                or "notification"
                not in camera_config.semantic_search.triggers[name].actions
            ):
                return

            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_trigger(decoded)
        elif topic == "camera_monitoring":
            decoded = json.loads(payload)
            camera = decoded["camera"]
            camera_config = self.config.cameras.get(camera)

            if camera_config is None or not camera_config.notifications.enabled:
                return
            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_camera_monitoring(decoded)
        elif topic == "notification_test":
            if not self.config.notifications.enabled and not any(
                cam.notifications.enabled for cam in self.config.cameras.values()
            ):
                logger.debug(
                    "No cameras have notifications enabled, test notification not sent"
                )
                return
            self.send_notification_test()

    def send_push_notification(
        self,
        user: str,
        payload: dict[str, Any],
        title: str,
        message: str,
        direct_url: str = "",
        image: str = "",
        notification_type: str = "alert",
        ttl: int = 0,
    ) -> None:
        notification = PushNotification(
            user=user,
            payload=payload,
            title=title,
            message=message,
            direct_url=direct_url,
            image=image,
            notification_type=notification_type,
            ttl=ttl,
        )
        self.notification_queue.put(notification)

    def _process_notifications(self) -> None:
        while not self.stop_event.is_set():
            try:
                notification = self.notification_queue.get(timeout=1.0)

                # take the pushers together with their claims, so a reload in
                # between cannot hand over a pusher without a claim
                with self.registration_lock:
                    self.check_registrations()
                    sends = [
                        (
                            pusher,
                            self.claim_headers[
                                _vapid_audience(pusher.subscription_info["endpoint"])
                            ].copy(),
                        )
                        for pusher in self.web_pushers[notification.user]
                    ]

                for pusher, headers in sends:
                    endpoint = pusher.subscription_info["endpoint"]
                    headers["urgency"] = "high"

                    resp = pusher.send(
                        headers=headers,
                        ttl=notification.ttl,
                        data=json.dumps(
                            {
                                "title": notification.title,
                                "message": notification.message,
                                "direct_url": notification.direct_url,
                                "image": notification.image,
                                "id": notification.payload.get("after", {}).get(
                                    "id", ""
                                ),
                                "type": notification.notification_type,
                            }
                        ),
                        timeout=10,
                    )

                    if resp.status_code in (404, 410):
                        with self.expired_subs_lock:
                            self.expired_subs.setdefault(notification.user, []).append(
                                endpoint
                            )
                        logger.debug(
                            f"Notification endpoint expired for {notification.user}, received {resp.status_code}"
                        )
                    elif resp.status_code != 201:
                        logger.warning(
                            f"Failed to send notification to {notification.user} :: {resp.status_code}"
                        )

            except queue.Empty:
                continue
            except Exception as e:
                logger.error(f"Error processing notification: {str(e)}")

    def _refresh_user_cameras(self) -> None:
        """Rebuild the user-to-cameras access cache from the database."""
        all_camera_names = set(self.config.cameras.keys())
        roles_dict = self.config.auth.roles
        updated: dict[str, set[str]] = {}
        for user in User.select(User.username, User.role).dicts().iterator():
            allowed = User.get_allowed_cameras(
                user["role"], roles_dict, all_camera_names
            )
            updated[user["username"]] = set(allowed)
            logger.debug(
                "User %s has access to cameras: %s",
                user["username"],
                ", ".join(allowed),
            )
        self.user_cameras = updated

    def _user_has_camera_access(self, username: str, camera: str) -> bool:
        """Check if a user has access to a specific camera based on cached roles."""
        allowed = self.user_cameras.get(username)
        if allowed is None:
            logger.debug(f"No camera access information found for user {username}")
            return False
        return camera in allowed

    def _within_cooldown(self, camera: str) -> bool:
        now = time.monotonic()
        if now - self.last_notification_time < self.config.notifications.cooldown:
            logger.debug(
                f"Skipping notification for {camera} - in global cooldown period"
            )
            return True
        if (
            now - self.last_camera_notification_time[camera]
            < self.config.cameras[camera].notifications.cooldown
        ):
            logger.debug(
                f"Skipping notification for {camera} - in camera-specific cooldown period"
            )
            return True
        return False

    def send_notification_test(self) -> None:
        if not self.config.notifications.email:
            return

        self.check_registrations()

        logger.debug("Sending test notification")

        for user in self.web_pushers:
            self.send_push_notification(
                user=user,
                payload={},
                title="Test Notification",
                message="This is a test notification from Frigate.",
                direct_url="/",
                notification_type="test",
            )

    def send_alert(self, payload: dict[str, Any]) -> None:
        if (
            not self.config.notifications.email
            or payload["after"]["severity"] != "alert"
        ):
            return

        camera: str = payload["after"]["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))
        current_time = time.monotonic()

        if self._within_cooldown(camera):
            return

        self.check_registrations()

        state = payload["type"]

        # Don't notify if message is an update and important fields don't have an update
        if (
            state == "update"
            and payload["before"]["severity"] == payload["after"]["severity"]
            and len(payload["before"]["data"]["objects"])
            == len(payload["after"]["data"]["objects"])
            and len(payload["before"]["data"]["zones"])
            == len(payload["after"]["data"]["zones"])
        ):
            logger.debug(
                f"Skipping notification for {camera} - message is an update and important fields don't have an update"
            )
            return

        self.last_camera_notification_time[camera] = current_time
        self.last_notification_time = current_time

        reviewId = payload["after"]["id"]
        sorted_objects: set[str] = set()

        for obj in payload["after"]["data"]["objects"]:
            if "-verified" not in obj:
                sorted_objects.add(obj)

        sorted_objects.update(payload["after"]["data"]["sub_labels"])
        sorted_objects.update(payload["after"]["data"]["audio"])

        image = f"{payload['after']['thumb_path'].replace(BASE_DIR, '')}"
        ended = state == "end" or state == "genai"

        if state == "genai" and payload["after"]["data"]["metadata"]:
            base_title = payload["after"]["data"]["metadata"]["title"]
            threat_level = payload["after"]["data"]["metadata"].get(
                "potential_threat_level", 0
            )

            # Add prefix for threat levels 1 and 2
            if threat_level == 1:
                title = f"Needs Review: {base_title}"
            elif threat_level == 2:
                title = f"Security Concern: {base_title}"
            else:
                title = base_title

            if payload["after"]["data"]["metadata"].get("shortSummary"):
                message = payload["after"]["data"]["metadata"]["shortSummary"]
            else:
                message = f"Detected on {camera_name}"
        else:
            zone_names = payload["after"]["data"]["zones"]
            formatted_zone_names = []

            for zone_name in zone_names:
                if zone_name in self.config.cameras[camera].zones:
                    formatted_zone_names.append(
                        self.config.cameras[camera]
                        .zones[zone_name]
                        .get_formatted_name(zone_name)
                    )
                else:
                    formatted_zone_names.append(titlecase(zone_name.replace("_", " ")))

            object_names = titlecase(
                ", ".join(sorted(sorted_objects)).replace("_", " ")
            )
            title = f"{object_names}{' was' if state == 'end' else ''} detected"

            if formatted_zone_names:
                title += f" in {', '.join(formatted_zone_names)}"

            message = f"Detected on {camera_name}"

        if ended:
            logger.debug(
                f"Sending a notification with state {state} and message {message}"
            )

        # if event is ongoing open to live view otherwise open to recordings view
        direct_url = f"/review?id={reviewId}" if ended else f"/#{camera}"
        ttl = 3600 if ended else NOTIFICATION_TTL_SECONDS[self.config.notifications.ttl]

        logger.debug(f"Sending push notification for {camera}, review ID {reviewId}")

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
                direct_url=direct_url,
                image=image,
                ttl=ttl,
            )

        self.cleanup_registrations()

    def send_trigger(self, payload: dict[str, Any]) -> None:
        if not self.config.notifications.email:
            return

        camera: str = payload["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))
        current_time = time.monotonic()

        if self._within_cooldown(camera):
            return

        self.check_registrations()

        self.last_camera_notification_time[camera] = current_time
        self.last_notification_time = current_time

        trigger_type = payload["type"]
        event_id = payload["event_id"]
        name = payload["name"]
        score = payload["score"]

        title = f"{name.replace('_', ' ')} triggered on {camera_name}"
        message = f"{titlecase(trigger_type)} trigger fired for {camera_name} with score {score:.2f}"
        image = f"api/events/{event_id}/thumbnail.webp"

        direct_url = f"/explore?event_id={event_id}"
        ttl = 0

        logger.debug(
            f"Sending push notification for {camera_name}, trigger name {name}"
        )

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
                direct_url=direct_url,
                image=image,
                ttl=ttl,
            )

        self.cleanup_registrations()

    def send_camera_monitoring(self, payload: dict[str, Any]) -> None:
        camera: str = payload["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))

        self.check_registrations()

        text: str = payload.get("message") or payload.get("reasoning", "")
        title = f"{camera_name}: Monitoring Alert"
        message = (text[:197] + "...") if len(text) > 200 else text

        logger.debug(f"Sending camera monitoring push notification for {camera_name}")

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
            )

        self.cleanup_registrations()

    def stop(self) -> None:
        logger.info("Closing notification queue")
        if self.notification_thread is not None:
            self.notification_thread.join()
