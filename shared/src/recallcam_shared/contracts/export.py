"""Export the v1 wire schemas with python -m recallcam_shared.contracts.export."""

import argparse
import inspect
import json
from pathlib import Path

from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from recallcam_shared.contracts import (
    captions,
    common,
    embeddings,
    evidence,
    indexing,
    jobs,
    perception,
    preparation,
    processing_config,
    selection,
    summaries,
)

SCHEMA_PATH = Path("configs/schemas/processing-v1.json")
MODULES = (
    common,
    evidence,
    jobs,
    processing_config,
    preparation,
    perception,
    selection,
    captions,
    summaries,
    embeddings,
    indexing,
)


def public_models() -> tuple[type[BaseModel], ...]:
    return tuple(
        sorted(
            {
                value
                for module in MODULES
                for _, value in inspect.getmembers(module, inspect.isclass)
                if issubclass(value, BaseModel) and value.__module__ == module.__name__
            },
            key=lambda model: model.__name__,
        )
    )


def schema_bundle() -> dict:
    _, bundle = models_json_schema(
        [(model, "validation") for model in public_models()],
        by_alias=True,
        title="RecallCam processing contracts v1.0",
    )
    bundle["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    bundle["$id"] = "urn:recallcam:processing:1.0"
    return bundle


def schema_text() -> str:
    return json.dumps(schema_bundle(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the committed bundle differs")
    args = parser.parse_args()
    expected = schema_text()
    if args.check:
        if not SCHEMA_PATH.exists() or SCHEMA_PATH.read_text(encoding="utf-8") != expected:
            parser.exit(1, f"Schema bundle is stale. Run python -m {__spec__.name}\n")
        print(f"Schema bundle matches {len(public_models())} contracts.")
    else:
        SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEMA_PATH.write_text(expected, encoding="utf-8")
        print(f"Exported {len(public_models())} contracts to {SCHEMA_PATH}.")


if __name__ == "__main__":
    main()
