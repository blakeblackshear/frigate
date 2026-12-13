---
id: bird_classification
title: Bird Classification
---

import ConfigTabs from "@site/src/components/ConfigTabs";
import TabItem from "@theme/TabItem";
import NavPath from "@site/src/components/NavPath";

Bird classification identifies known birds using a quantized Tensorflow model. When a known bird is recognized, its common name will be added as a `sub_label`. This information is included in the UI, filters, as well as in notifications.

:::info

Bird classification requires a one-time internet connection to download the classification model and label map from GitHub. Once cached, models work fully offline. See [Network Requirements](/frigate/network_requirements#one-time-model-downloads) for details.

:::

## Minimum System Requirements

Bird classification runs a lightweight tflite model on the CPU, there are no significantly different system requirements than running Frigate itself.

## Model

The classification model used is the MobileNet INat Bird Classification, [available identifiers can be found here.](https://raw.githubusercontent.com/google-coral/test_data/master/inat_bird_labels.txt)

## Configuration

Bird classification is disabled by default and must be enabled before it can be used. Bird classification is a global configuration setting.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Enrichments > Object classification" />.

- Set **Bird classification config > Bird classification** to on
- Set **Bird classification config > Minimum score** to the desired confidence score (default: 0.9)

</TabItem>
<TabItem value="yaml">

```yaml
classification:
  bird:
    enabled: true
```

</TabItem>
</ConfigTabs>

## Advanced Configuration

Fine-tune bird classification with these optional parameters:

- `threshold`: Classification confidence score required to set the sub label on the object.
  - Default: `0.9`.

## Geographic Filter (Geomodel)

Bird classification can optionally be filtered with the BirdNET geomodel species distribution model, which predicts which species are likely at a given location and week of year. Species that are very unlikely at the configured location do not get their classification applied as a `sub_label`. This is useful for cameras that regularly confuse similar species that never occur in the region.

The geomodel files are automatically downloaded on first use (about 11 MB) and are cached in Frigate's model directory, see [Network Requirements](/frigate/network_requirements#one-time-model-downloads). Model and labels are provided by the [BirdNET project](https://github.com/birdnet-team/geomodel), licensed Apache 2.0.

The filter uses the BirdNET taxonomy. Frigate's classifier species that cannot be mapped to the geomodel taxonomy, for example because the classifier uses an older scientific name, always pass the filter.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Enrichments > Object classification" />.

- Set **Bird classification config > Geographic filter > Enable geomodel filter** to on
- Set **Bird classification config > Geographic filter > Latitude** and **Longitude** to the decimal degree coordinates of your location
- Optionally adjust **Minimum geomodel score** (default: `0.03`)

</TabItem>
<TabItem value="yaml">

```yaml
classification:
  bird:
    enabled: true
    geomodel:
      enabled: true
      latitude: 50.83
      longitude: 12.92
      threshold: 0.03
```

</TabItem>
</ConfigTabs>

Advanced parameters:

- `latitude`: Latitude of your camera location in decimal degrees (-90 to 90). Required for the filter.
- `longitude`: Longitude of your camera location in decimal degrees (-180 to 180). Required for the filter.
- `threshold`: Minimum probability the geomodel assigns to a species at your location and week for the classification to be accepted. The scale is nonlinear: a score of `0.1` corresponds to a species being reported on roughly 0.3% of eBird checklists in the area. Lower values reduce false negatives, higher values reduce unlikely species more aggressively.
  - Default: `0.03`.
  - Species that the geomodel cannot map always pass the filter.

The filter is applied at runtime and follows the date, so it tracks the season automatically. Changes to the latitude and longitude take effect on the next classification.
While the geomodel is enabled but cannot be loaded (for example a failed download), bird sub labels are withheld rather than published unfiltered.
Both coordinates are required when the filter is enabled.

## Sub Label Language

By default, bird classification publishes the English common name from the classification model's label map. German species names can be selected so bird events get their German name as a `sub_label`, for example Kohlmeise for Parus major. The names come from a label map generated via the [iNaturalist API](https://api.inaturalist.org), which is bundled into the container image; species without a German translation keep their English name. The language can be changed at runtime without a restart.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Enrichments > Object classification" />.

- Set **Bird classification config > Sub label language** to `de`

</TabItem>
<TabItem value="yaml">

```yaml
classification:
  bird:
    enabled: true
    name_language: de
```

</TabItem>
</ConfigTabs>

The label map used for the German names is generated by the `generate_bird_labelmap_de.py` script in the repository and is updated with each Frigate release. Species names are based on iNaturalist content, licensed CC-BY(-NC).
