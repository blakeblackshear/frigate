---
id: objects
title: Available Objects
---

import ConfigTabs from "@site/src/components/ConfigTabs";
import TabItem from "@theme/TabItem";
import NavPath from "@site/src/components/NavPath";
import labels from "../../../labelmap.txt";

Frigate includes the 80-class COCO object labels listed below (`/labelmap.txt`) for CPU, OpenVINO, and the legacy EdgeTPU MobileDet model. The default EdgeTPU (Coral) YOLOv9s model uses a focused 18-class surveillance and wildlife labelmap (`/edgetpu_yolov9s_labelmap.txt`): `person`, `bicycle`, `car`, `motorcycle`, `airplane`, `bus`, `train`, `truck`, `boat`, `bird`, `cat`, `dog`, `horse`, `sheep`, `cow`, `elephant`, `bear`, and `animal`.

Please note:

- In `/labelmap.txt`, `car` is listed twice because `truck` has been renamed to `car` by default. These object types are frequently confused.
- `person` is the only tracked object by default. To track additional objects, configure them in the objects settings.

<ul>
  {labels.split("\n").map((label) => (
    <li>{label.replace(/^\d+\s+/, "")}</li>
  ))}
</ul>

## Configuring Tracked Objects

By default, Frigate only tracks `person`. To track additional object types, add them to the tracked objects list.

<ConfigTabs>
<TabItem value="ui">

1. Navigate to <NavPath path="Settings > Global configuration > Objects" />.
   - Add the desired object types to the **Objects to track** list (e.g., `person`, `car`, `dog`)

To override the tracked objects list for a specific camera:

1. Navigate to <NavPath path="Settings > Camera configuration > Objects" />.
   - Add the desired object types to the **Objects to track** list

</TabItem>
<TabItem value="yaml">

```yaml
objects:
  track:
    - person
    - car
    - dog
```

To override at the camera level:

```yaml
cameras:
  front_door:
    objects:
      track:
        - person
        - car
```

</TabItem>
</ConfigTabs>

## Filtering Objects

Object filters help reduce false positives by constraining the size, shape, and confidence thresholds for each object type. Filters can be configured globally or per camera.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Objects" />.

| Field                                              | Description                                                              |
| -------------------------------------------------- | ------------------------------------------------------------------------ |
| **Object filters > Person > Minimum object area**  | Minimum bounding box area in pixels (or decimal for percentage of frame) |
| **Object filters > Person > Maximum object area**  | Maximum bounding box area in pixels (or decimal for percentage of frame) |
| **Object filters > Person > Minimum aspect ratio** | Minimum width/height ratio of the bounding box                           |
| **Object filters > Person > Maximum aspect ratio** | Maximum width/height ratio of the bounding box                           |
| **Object filters > Person > Minimum confidence**   | Minimum score for the object to initiate tracking                        |
| **Object filters > Person > Confidence threshold** | Minimum computed score to be considered a true positive                  |

To override filters for a specific camera, navigate to <NavPath path="Settings > Camera configuration > Objects" />.

</TabItem>
<TabItem value="yaml">

```yaml
objects:
  filters:
    person:
      min_area: 5000
      max_area: 100000
      min_ratio: 0.5
      max_ratio: 2.0
      min_score: 0.5
      threshold: 0.7
```

To override at the camera level:

```yaml
cameras:
  front_door:
    objects:
      filters:
        person:
          min_area: 5000
          threshold: 0.7
```

</TabItem>
</ConfigTabs>

## Object Filter Masks

Object filter masks prevent specific object types from being detected in certain areas of the camera frame. These masks check the bottom center of the bounding box. A global mask applies to all object types, while per-object masks apply only to the specified type.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Camera configuration > Masks / Zones" /> and select a camera. Use the mask editor to draw object filter masks directly on the camera feed. Global object masks and per-object masks can both be configured from this view.

</TabItem>
<TabItem value="yaml">

```yaml
objects:
  # Global mask applied to all object types
  mask:
    mask1:
      friendly_name: "Object filter mask area"
      enabled: true
      coordinates: "0.000,0.000,0.781,0.000,0.781,0.278,0.000,0.278"
  # Per-object mask
  filters:
    person:
      mask:
        mask1:
          friendly_name: "Person filter mask"
          enabled: true
          coordinates: "0.000,0.000,0.781,0.000,0.781,0.278,0.000,0.278"
```

</TabItem>
</ConfigTabs>

:::note

The global mask is combined with any object-specific mask. Both are checked based on the bottom center of the bounding box.

:::

## Custom Models

Models for both CPU and EdgeTPU (Coral) are bundled in the image. You can use your own models with volume mounts:

- CPU Model: `/cpu_model.tflite`
- EdgeTPU Model (default, YOLOv9s): `/edgetpu_yolov9s_model.tflite` (labels: `/edgetpu_yolov9s_labelmap.txt`)
- EdgeTPU Model (legacy MobileDet): `/edgetpu_model.tflite` (labels: `/labelmap.txt`)
- Default SSD Labels: `/labelmap.txt`

You also need to update the [model config](advanced/system.md#model) if they differ from the defaults.
