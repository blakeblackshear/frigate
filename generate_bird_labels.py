#!/usr/bin/env python3
"""Generate bird species i18n keys for the web UI.

Bird classification publishes scientific species names as sub labels. This
script turns them into translation keys (sub_label.parus_major) in the
objects namespace so the web UI can display the translated common name:

- web/public/locales/en/objects.json: scientific -> English common name
- web/public/locales/de/objects.json: scientific -> German common name

English names come from the classifier label map (the same file that is
downloaded at runtime), German names are resolved once from the iNaturalist
API with locale=de. Species without a German name get no de key and fall
back to English in the UI. Existing keys are preserved, only new species
keys are added.

Usage (from the repo root):
    python3 generate_bird_labels.py              # update locale files
    python3 generate_bird_labels.py --lang de    # requery names from iNaturalist
"""

import json
import sys
import time

import requests

LABELS_URL = "https://raw.githubusercontent.com/google-coral/test_data/master/inat_bird_labels.txt"
INAT_API = "https://api.inaturalist.org/v1/taxa"
CACHE_FILE = ".bird-labelmap-de.cache.json"
REQUEST_PACING_SECONDS = 1.1

WEB_LOCALES = "web/public/locales"

# de keys are written when the locale file is regenerated after a new frigate
# release; a cache allows an interrupted iNaturalist crawl to resume
GERMAN_KEYS = "de"


def normalize_key(name: str) -> str:
    # mirrors normalizeLabelKey in web/src/utils/i18n.ts
    key = name.strip().lower()
    for sep in ("-", "'", " "):
        key = key.replace(sep, "_")
    while "__" in key:
        key = key.replace("__", "_")
    return key.strip("_")


def load_classifier_labels() -> dict[str, str]:
    """Scientific name -> English common name from the classifier labelmap."""
    r = requests.get(LABELS_URL, timeout=30)
    r.raise_for_status()

    species: dict[str, str] = {}
    for line in r.text.splitlines():
        line = line.strip()

        if not line or line == "background":
            continue

        start, end = line.find(" ("), line.rfind(")")

        # common names may contain further parentheses, so the first " ("
        # starts the common name and the last ")" ends it
        if start == -1 or end <= start:
            print(f"unexpected label line, skipping: {line}", file=sys.stderr)
            continue

        species[line[:start].strip()] = line[start + 2 : end].strip()

    if len(species) < 900:
        raise RuntimeError(
            f"classifier label list is incomplete: {len(species)} taxa parsed"
        )

    return species


def load_german_names(species: dict[str, str], refresh: bool) -> dict[str, str]:
    try:
        with open(CACHE_FILE) as f:
            cache: dict[str, str | None] = json.load(f)
    except FileNotFoundError:
        cache = {}

    def query(scientific: str) -> str | None:
        r = requests.get(
            INAT_API,
            params={"q": scientific, "locale": "de", "per_page": 30},
            timeout=30,
        )
        r.raise_for_status()

        target = scientific.lower()

        for result in r.json().get("results", []):
            if result.get("name", "").lower() != target:
                continue

            preferred = result.get("preferred_common_name", "").strip()

            if preferred and preferred.lower() != target:
                return preferred

            return None

        return None

    def german(scientific: str) -> str | None:
        if scientific in cache:
            return cache[scientific]

        german_name = query(scientific)

        # subspecies often have no German common name themselves, fall back
        # to the species level name for their display
        if german_name is None and len(scientific.split()) > 2:
            binomial = " ".join(scientific.split()[:2])
            german_name = cache.get(binomial) or query(binomial)

        cache[scientific] = german_name

        with open(CACHE_FILE, "w") as f:
            json.dump(cache, f)

        print(f"{scientific} -> {german_name}", flush=True)
        time.sleep(REQUEST_PACING_SECONDS)
        return german_name

    return {sci: name for sci in species if (name := german(sci))}


def update_locale(path: str, keys: dict[str, str]) -> None:
    with open(path) as f:
        locale: dict[str, str | dict[str, str]] = json.load(f)

    sub_label: dict[str, str] = locale.get("sub_label") or {}
    new_entries = {k: v for k, v in keys.items() if k not in sub_label}

    if not new_entries:
        print(f"{path}: no new species keys")
        return

    locale["sub_label"] = {**sub_label, **dict(sorted(new_entries.items()))}
    with open(path, "w") as f:
        json.dump(locale, f, indent=2, ensure_ascii=False, sort_keys=False)
        f.write("\n")

    print(f"{path}: added {len(new_entries)} species keys")


def main() -> None:
    refresh_german = GERMAN_KEYS in sys.argv
    species = load_classifier_labels()
    de_names = load_german_names(species, refresh_german)

    en_keys = {normalize_key(sci): common for sci, common in species.items()}
    update_locale(f"{WEB_LOCALES}/en/objects.json", en_keys)

    if refresh_german:
        de_keys = {normalize_key(sci): de for sci, de in de_names.items()}
        update_locale(f"{WEB_LOCALES}/de/objects.json", de_keys)


if __name__ == "__main__":
    main()
