"""Event-level helpers shared by the falling object tracker and processor."""

from frigate.config.camera.camera import CameraConfig


def falling_object_has_clip(camera_config: CameraConfig) -> bool:
    """Return whether a falling object event can be retained as a clip.

    Falling object events do not produce tracked objects or standard motion
    boxes, so the normal event retention checks do not apply. A clip is
    retained when the event creates a review item (alerts enabled) or when a
    continuous or motion retention window is configured for the camera.
    """
    record_config = camera_config.record
    if not record_config.enabled:
        return False

    return bool(
        camera_config.review.alerts.enabled
        or record_config.continuous.days > 0
        or record_config.motion.days > 0
    )


def should_save_falling_object_snapshot(
    camera_config: CameraConfig, area_name: str
) -> bool:
    """Return whether a falling object track should save a clean snapshot.

    The snapshot settings mirror tracked object snapshots. A configured
    required zone is matched against the named detection area the track was
    found in, since falling object cameras do not evaluate standard zones.
    """
    snapshot_config = camera_config.snapshots
    if not snapshot_config.enabled:
        return False

    required_zones = snapshot_config.required_zones
    if required_zones and area_name not in required_zones:
        return False

    return True
