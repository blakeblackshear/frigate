#!/usr/bin/env python3
"""Generate a German bird labelmap aligned to the bird classifier labels.

Queries the iNaturalist API with locale=de for every species in the
classifier label map (the same map downloaded at runtime in
frigate/data_processing/real_time/bird.py) and writes bird-labelmap-de.txt
at the repo root. Lines are index aligned to inat_bird_labels.txt (the final
"background" line is preserved) so the runtime can pair classifier output
indices with German names.

The script is resumable: progress is cached in .bird-labelmap-de.cache.json
in the current directory, so an interrupted run continues where it stopped.

Usage:
    python3 generate_bird_labelmap_de.py

Requires network access to api.inaturalist.org (paced to stay well below
the documented rate limit).
"""

import datetime
import json
import os
import sys
import time

import requests

INAT_API = "https://api.inaturalist.org/v1/taxa"
LABELS_URL = "https://raw.githubusercontent.com/google-coral/test_data/master/inat_bird_labels.txt"
OUTPUT_FILE = "bird-labelmap-de.txt"
CACHE_FILE = ".bird-labelmap-de.cache.json"
REQUEST_PACING_SECONDS = 1.1
BACKGROUND_LINE = "background"


def fetch_classifier_labels() -> list[str]:
    r = requests.get(LABELS_URL, timeout=30)
    r.raise_for_status()

    labels = []
    for line in r.text.splitlines():
        line = line.strip()

        if not line:
            continue

        # lines look like "Scientific name (Common name)", final background;
        # common names may contain further parentheses, so parse on the
        # first " (" separator consistently
        start, end = line.find(" ("), line.find(")")

        if start != -1 and end > start:
            scientific = line[:start].strip()
            english = line[start + 2 : end].strip()
            labels.append(f"{scientific} ({english})")
        else:
            labels.append(line)  # the "background" line

    taxonomy = [line for line in labels if line != BACKGROUND_LINE]

    # a truncated or error page must never overwrite a good label map
    if len(taxonomy) < 900 or not all(" (" in line for line in taxonomy):
        raise RuntimeError(
            f"classifier label list is incomplete: {len(taxonomy)} taxa parsed"
        )

    return labels


def fetch_german_name(scientific: str) -> str | None:
    """Get the iNaturalist German name for an exact scientific name."""
    r = requests.get(
        INAT_API,
        params={"q": scientific, "locale": "de", "per_page": 30},
        timeout=30,
    )
    r.raise_for_status()

    target = scientific.lower()

    for result in r.json().get("results", []):
        name = result.get("name", "")

        # exact taxon match, case sensitive on the second word is not
        # reliable in the wild, so compare lowercase scientific names
        if name.lower() != target:
            continue

        german = result.get("preferred_common_name", "").strip()

        # a locale fallback would return the English name; only accept a
        # name that is actually German and not identical to the input
        if german and german.lower() != scientific.lower():
            return german

        return None

    return None


def main() -> None:
    labels = fetch_classifier_labels()
    taxonomy_lines = [line for line in labels if line != BACKGROUND_LINE]
    print(f"{len(taxonomy_lines)} classifier species to translate", flush=True)

    cache: dict[str, str | None] = {}
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f:
            cache = {k: v for k, v in json.load(f).items()}
        print(f"resuming with {len(cache)} cached results", flush=True)

    # the label file uses trinomials for some subspecies, but the taxon
    # matching handles both binomial and trinomial queries
    scientific_names = [line.split(" (")[0] for line in taxonomy_lines]

    for i, scientific in enumerate(scientific_names):
        if scientific in cache:
            continue

        while True:
            try:
                cache[scientific] = fetch_german_name(scientific)
                break
            except requests.RequestException as e:
                print(f"retrying {scientific}: {e}", flush=True)
                time.sleep(10)

        done = len(cache)
        german = cache[scientific] or "<keep english>"
        print(
            f"[{done}/{len(scientific_names)}] {scientific} -> {german}",
            flush=True,
        )

        # flush the cache frequently so an interrupted run keeps progress
        with open(CACHE_FILE, "w") as f:
            json.dump(cache, f)

        time.sleep(REQUEST_PACING_SECONDS)

    translated = sum(1 for v in cache.values() if v)
    print(
        f"{translated}/{len(scientific_names)} species have a German name",
        flush=True,
    )

    lines = []
    for taxonomy_line in taxonomy_lines:
        # parse on the first " (" like the collection phase so scientific
        # names stay stable even when the English name contains parentheses
        start = taxonomy_line.find(" (")
        scientific = taxonomy_line[:start].strip()
        german = cache.get(scientific)

        # an empty translation keeps the English label at runtime
        lines.append(f"{scientific} ({german or ''})")

    # keep index parity with the runtime label map, background stays last
    lines.append(BACKGROUND_LINE)

    with open(OUTPUT_FILE, "w") as f:
        f.write("\n".join(lines) + "\n")

    timestamp = datetime.datetime.now().isoformat(timespec="seconds")
    print(f"wrote {OUTPUT_FILE} ({len(lines)} lines) at {timestamp}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
