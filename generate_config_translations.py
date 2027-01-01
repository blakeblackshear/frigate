#!/usr/bin/env python3
"""Generate the English settings translations from Frigate's JSON schema."""

import json
import logging
import sys
from pathlib import Path
from typing import Any

from frigate.config.config import FrigateConfig

logger = logging.getLogger(__name__)

Schema = dict[str, Any]


def _metadata(node: Schema) -> dict[str, str]:
    """Read the label and description of a schema node."""
    result = {}
    if "title" in node:
        result["label"] = node["title"]
    if "description" in node:
        result["description"] = node["description"]
    return result


def _resolve(node: Schema, definitions: Schema) -> Schema:
    """Merge a referenced model into the node that points at it."""
    if "$ref" not in node:
        return node
    name = node["$ref"].removeprefix("#/$defs/")
    model: Schema = definitions[name]
    return model | node


def _fields(properties: Schema, definitions: Schema) -> dict[str, Any]:
    """Collect translations for each property and the fields nested under it."""
    result = {}
    for name, field in properties.items():
        field = _resolve(field, definitions)
        entry: dict[str, Any] = _metadata(field)

        # Dicts, lists, and optional models keep their own label and only take
        # the nested fields from the model they hold

        for variant in field.get("anyOf", [field]):
            child = variant.get("additionalProperties", variant.get("items"))

            # additionalProperties is a boolean on regular models

            node = _resolve(child if isinstance(child, dict) else variant, definitions)
            entry.update(_fields(node.get("properties", {}), definitions))

        # These two names hold the parent's own text

        if entry and name not in ("label", "description"):
            result[name] = entry
    return result


def _attribute_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Reword the object filters for attributes such as face and license_plate.

    The settings editor picks this variant in buildTranslationPath.
    """

    # Match whole phrases so unrelated text like "JSON object" is left alone

    def rewrite(text: str) -> str:
        for source, replacement in (
            ("Object filters", "Attribute filters"),
            ("detected objects", "detected attributes"),
            ("object area", "attribute area"),
            ("object type", "attribute"),
            ("the object", "the attribute"),
        ):
            text = text.replace(source, replacement)
        return text

    variant: dict[str, Any] = {
        key: rewrite(value)
        if isinstance(value, str)
        else {k: rewrite(v) for k, v in value.items() if isinstance(v, str)}
        for key, value in filters.items()
    }
    variant["min_score"]["description"] = (
        "Minimum single-frame detection confidence required "
        "to associate this attribute with its parent object."
    )
    return variant


def _camera_wording(translations: dict[str, Any]) -> dict[str, Any]:
    """Reword descriptions of global settings for a single camera."""
    result = {}
    for key, value in translations.items():
        if isinstance(value, dict):
            value = _camera_wording(value)
        elif key == "description":
            value = value.replace(
                "for all cameras; can be overridden per-camera", "for this camera"
            )
        result[key] = value
    return result


def generate_translations() -> dict[str, dict[str, Any]]:
    """Build both locale namespaces from the config model."""

    # get_config_schema can reshape sections for the settings form, which would
    # drop their translations

    schema = FrigateConfig.model_json_schema()
    definitions = schema["$defs"]
    properties = schema["properties"].copy()
    camera = _resolve(properties.pop("cameras")["additionalProperties"], definitions)
    sections = _fields(properties, definitions)
    cameras: dict[str, Any] = _metadata(camera)
    cameras.update(_fields(camera["properties"], definitions))

    # Profiles hold the same sections as the camera, so skip their nested fields

    cameras["profiles"] = _metadata(camera["properties"]["profiles"])

    objects = sections["objects"]
    objects["filters_attribute"] = _attribute_filters(objects["filters"])

    # These fields only exist on cameras

    for section, field in (
        ("birdseye", "order"),
        ("ffmpeg", "inputs"),
        ("lpr", "expire_time"),
        ("semantic_search", "triggers"),
    ):
        sections[section][field] = cameras[section][field]

    # Global settings already use the names mqtt and ui

    sections["camera_mqtt"] = cameras["mqtt"]
    sections["camera_ui"] = cameras["ui"]
    sections["onvif"] = cameras["onvif"]

    return {"global": sections, "cameras": _camera_wording(cameras)}


def main() -> None:
    """Write the two locale files, preserving any other files in the directory."""
    logging.basicConfig(level=logging.INFO)
    output_dir = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).parent / "web" / "public" / "locales" / "en" / "config"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, translations in generate_translations().items():
        path = output_dir / f"{name}.json"
        with path.open("w", encoding="utf-8") as output:
            json.dump(translations, output, indent=2, ensure_ascii=False)
            output.write("\n")
        logger.info("Generated %s", path)


if __name__ == "__main__":
    main()
