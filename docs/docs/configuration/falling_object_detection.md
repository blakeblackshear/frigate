# Falling object detection

Frigate supports a dedicated camera type for detecting objects thrown or
dropped from a building. The object does not need to match a known object
class: the detector analyzes compact moving regions, builds a short trajectory,
and reports one event when the trajectory has enough evidence.

## Configuration

Set the camera type and configure at least one detection area:

```yaml
cameras:
  sky_cam:
    type: falling_object
    detect:
      width: 1920
      height: 1080
      fps: 15
    falling_object:
      enabled: true
      areas:
        building_a:
          coordinates: "0.15,0.35,0.85,0.35,0.85,1.0,0.15,1.0"
          floors:
            - number: 8
              coordinates: "0.2,0.55,0.8,0.55,0.8,0.6,0.2,0.6"
      motion:
        threshold: 18
        analysis_height: 540
```

In the camera settings page, detection areas are drawn directly on the camera
image with the same polygon canvas used for zones and masks. Area names and
auto-generated IDs use the same name and ID control as zones. Floors are
optional and use the same editor. The YAML coordinates remain available for
configuration files and the config API.

Falling object settings are applied live: enabled, areas, and motion parameter
changes reload the running analyzer without a restart. Common controls
(threshold, minimum candidate area, and cooldown) stay visible; the remaining
motion tuning fields are collapsed under Advanced. The Debug Replay
configuration sheet exposes the same section for a replay camera so its
parameters can be tuned while reviewing the replay. Changing the camera type
still uses the normal restart-required path because it changes the camera
pipeline itself.

`detect.width`, `detect.height`, and `detect.fps` configure the existing
detect stream and its sampling rate. The dedicated pipeline never creates a
detector request or a tracked object for this camera type. Object-detection
dependent features are disabled: standard object detection, tracked objects,
the standard motion detector, face recognition, LPR, ONVIF autotracking, and
object/review GenAI descriptions. Standard zones and object masks are not
evaluated. These settings do not need to be configured for a falling object
camera. The settings navigation hides those pages for a falling object camera.
The former object detection page is shown as "Frame sampling" and keeps only
the existing `detect.width`, `detect.height`, and `detect.fps` fields, since
those configure the input frame for the dedicated analyzer. No new config
fields are introduced. Recording, snapshots, review playback, live viewing,
notifications, and audio features remain available.

`detect.fps` should be set to a rate that samples the fast end of a fall
several times. A value between 10 and 15 is a good starting point. Higher
rates increase CPU usage and decoding load. For the lowest resource usage,
use a camera substream that natively provides the desired frame rate.
Setting `detect.fps` higher does not reduce the amount of decoding done on a
high frame rate main stream.

## Areas and floors

`falling_object.areas` contains named polygons for the image regions to
search. Depending on the camera angle and framing, a falling object may appear
outside the building outline, and a false positive can occur close to a
genuine falling path.
Draw areas to cover the air space where falls are actually observed instead
of only tracing the facade. Areas can help avoid obviously irrelevant busy
regions, but they cannot reliably separate birds or foliage from a real fall
that passes through the same region.

Floors are optional. Draw a normalized polygon and give it a floor number.
When a track is confirmed, the highest configured floor that any of its
points touched is stored as `floor` in the event data. If no floor polygon
contains the track, the value is `null`. Floor numbers and floor shapes are
manual calibration, not inferred by a model.

The analysis coordinates are normalized to the detect frame, in the same
format used by zones and masks.

## Confirmation and false positive handling

A candidate becomes an event only after the track ends and passes the
configured gates: minimum point count, duration, displacement, and path
straightness. An optional relative speed-up gate is available through
`min_speedup`; it is off by default because the ratio is sensitive to the
sampling rate. The detector also removes global brightness shifts before
building candidates, resets the background for large scene changes, and
ignores oversized change regions. These checks reject moving clouds,
wind-blown foliage, scene illumination changes, and compact light flicker
better than a single frame difference.

`min_downward_progress` is optional. Leave it at `0` for camera angles where
the image direction of a fall is not predictable. On cameras where objects
always move toward the bottom of the image, a small positive value can add
another rejection gate. Do not infer that direction from the camera angle
alone: validate it against several real falls first, because a genuine
trajectory that moves upward or mostly sideways will be rejected.

After a confirmed event, a camera-wide cooldown suppresses duplicate fragments
from the same fall. The event start time is backfilled to the first point of
the confirmed trajectory.

The detector uses motion and trajectory geometry, not an object classifier.
Birds, insects, moving foliage, and reflections can therefore form a
plausible track. Tightening gates such as `min_speedup`, `min_displacement`,
or `min_track_points` may reject some of these, but the same settings can
also reject genuine falls depending on camera angle and sampling rate. Keep
those optional gates off initially, use Debug Replay with real examples, and
prefer small, validated changes over a single global tuning profile.

## Events, review, and GenAI

Falling object events use the `falling_object` label. The UI displays the
localized label "Falling object" (Chinese: "高空掉落物"). Review items created
for this camera type are always alerts while alert reviews are enabled; they
do not depend on the normal object alert label list.

GenAI is disabled for this camera type. Automatic object/review descriptions
and manual regeneration requests are rejected.

Recording is required for review playback and event clips. If recording is
disabled for a falling object camera, Frigate logs a warning and the camera
settings page and health notices show a warning.

## Trajectories in the UI

The Debug view's Paths option briefly draws the most recently confirmed falling
trajectory in orange over the latest camera image. Unconfirmed candidate
fragments are deliberately not drawn, because camera shake can briefly produce
hundreds of them. In event and review playback, the object tracking overlay
renders the saved normalized trajectory, both on the snapshot and in Tracking
Details. The Snapshot tab shows the full trajectory immediately, while Tracking
Details reveals it progressively as playback passes each timestamp, matching
normal tracked object behavior. The event payload also exposes it as
`data.falling_object.trajectory` (each entry is `[x, y, timestamp]`, normalized
to the detect frame).

## Snapshots and thumbnails

The event snapshot is taken from the final frame that actually added a point
to the confirmed trajectory. Its standard `data.box` field describes that
frame's object box, so the normal snapshot settings (bounding box, timestamp,
crop, and height) apply to falling object snapshots and can be drawn through
the event snapshot API. Snapshot saving follows the camera snapshot settings:
`snapshots.enabled` gates the clean snapshot and `has_snapshot`,
`snapshots.quality` sets its encoding quality, and `snapshots.required_zones`
matches the detection area name when configured. Thumbnails are generated
independently when a clip or snapshot needs them. Event thumbnails use the
same object-centered crop as regular tracked objects, making the small falling
item visible in the event cards.
