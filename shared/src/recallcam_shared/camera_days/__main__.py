"""P05 camera-day tooling.

    python -m recallcam_shared.camera_days scan  --dataset ucf-crime --footage-root DIR [--uca F]
                                                 [--name-from stem|path]
    python -m recallcam_shared.camera_days check [--specs DIR]
    python -m recallcam_shared.camera_days build --spec FILE --footage-root DIR --output DIR
                                                 [--uca F] [--citic-gt DIR] [--allow-short]

Paths default to the repository's configs/footage/ files. Footage and built videos stay
outside the repository.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from recallcam_shared.camera_days.build import build_camera_day, probe_sources, sha256_file
from recallcam_shared.camera_days.citic import load_presence
from recallcam_shared.camera_days.models import CameraDaySpec, FootageManifest, FootageSource
from recallcam_shared.camera_days.timeline import (
    MAX_SECONDS,
    MIN_SECONDS,
    CameraDayError,
    plan_camera_day,
)
from recallcam_shared.media import InvalidMedia, probe_video
from recallcam_shared.settings import Settings

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_MANIFEST = ROOT / "configs" / "footage" / "manifest.json"
DEFAULT_SPECS = ROOT / "configs" / "footage" / "camera_days"
TARGET_DAYS, TARGET_HOURS = (5, 8), 20


def load_manifest(path: Path) -> FootageManifest:
    return FootageManifest.model_validate_json(path.read_text(encoding="utf-8"))


def save_manifest(manifest: FootageManifest, path: Path) -> None:
    data = manifest.model_dump(mode="json", exclude_none=True)
    data["sources"] = sorted(data["sources"], key=lambda s: s["source_id"])
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_spec(path: Path) -> CameraDaySpec:
    return CameraDaySpec.model_validate_json(path.read_text(encoding="utf-8"))


def source_name(relative: Path, name_from: str) -> str:
    """`stem`: the dataset clip name (UCF-Crime). `path`: the relative path without its
    suffix, folders joined by `-`, for datasets that reuse file names across folders."""
    if name_from == "stem":
        return relative.stem
    return "-".join([*relative.parent.parts, relative.stem])


def scan(args) -> int:
    manifest = load_manifest(args.manifest)
    if args.dataset not in {d.dataset for d in manifest.datasets}:
        print(f"Unknown dataset {args.dataset}; record its terms in the manifest first.")
        return 2
    uca = set(json.loads(args.uca.read_text(encoding="utf-8"))) if args.uca else set()
    settings, root = Settings(), args.footage_root.resolve()
    found = {s.source_id: s for s in manifest.sources}
    scanned: dict[str, list[str]] = {}
    added = failed = 0
    for path in sorted(root.glob(args.pattern)):
        if not path.is_file():
            continue
        try:
            duration = probe_video(path, settings).duration
        except InvalidMedia:
            failed += 1
            print(f"unreadable: {path.relative_to(root).as_posix()}")
            continue
        relative = path.relative_to(root)
        source_id = source_name(relative, args.name_from)
        scanned.setdefault(source_id, []).append(relative.as_posix())
        try:
            source = FootageSource(
                source_id=source_id,
                dataset=args.dataset,
                path=relative.as_posix(),
                sha256=sha256_file(path),
                duration_seconds=round(duration, 3),
                annotations=["uca"] if path.stem in uca else [],
            )
        except ValidationError:
            failed += 1
            print(f"unusable name: {relative.as_posix()} gives source ID {source_id!r}")
            continue
        added += source.source_id not in found
        found[source.source_id] = source
    duplicates = {k: v for k, v in scanned.items() if len(v) > 1}
    if duplicates:
        for source_id, paths in sorted(duplicates.items()):
            print(f"duplicate source ID {source_id}: {', '.join(paths)}")
        print("Nothing recorded. Rerun with --name-from path to name sources by folder.")
        return 2
    save_manifest(manifest.model_copy(update={"sources": list(found.values())}), args.manifest)
    print(f"{len(found)} sources recorded ({added} new, {failed} unreadable).")
    return 1 if failed else 0


def check(args) -> int:
    manifest = load_manifest(args.manifest)
    specs = sorted(args.specs.glob("*.json")) if args.specs.is_dir() else []
    errors, total, usage, days = [], 0.0, Counter(), 0
    durations = {s.source_id: s.duration_seconds for s in manifest.sources if s.duration_seconds}
    for path in specs:
        try:
            plan = plan_camera_day(load_spec(path), manifest, durations)
        except (ValidationError, CameraDayError) as error:
            errors.append(f"{path.name}: {error}")
            continue
        days, total = days + 1, total + plan.duration
        usage.update(c.source.source_id for c in plan.clips)
        print(f"{plan.spec.camera_day_id}: {plan.duration / 3600:.2f} h, {len(plan.clips)} clips")
    for source_id, count in usage.items():
        if count > 1:
            errors.append(f"{source_id} is used by {count} camera-days; SurvQA splits need one.")
    for terms in manifest.datasets:
        if not terms.approved_by:
            print(f"note: terms of {terms.dataset} are not yet approved by a team member")
    hours = total / 3600
    print(
        f"{days} valid camera-days, {hours:.1f} h. Specification: "
        f"{TARGET_DAYS[0]}-{TARGET_DAYS[1]} days of {MIN_SECONDS // 3600}-"
        f"{MAX_SECONDS // 3600} h, at least {TARGET_HOURS} h in total."
    )
    if not (TARGET_DAYS[0] <= days <= TARGET_DAYS[1] and hours >= TARGET_HOURS):
        print("note: the specification target is not met yet")
    for error in errors:
        print(f"error: {error}")
    return 1 if errors else 0


def build(args) -> int:
    manifest, spec = load_manifest(args.manifest), load_spec(args.spec)
    settings = Settings()
    durations = probe_sources(
        manifest, [c.source_id for c in spec.clips], args.footage_root, settings
    )
    plan = plan_camera_day(spec, manifest, durations, allow_short=args.allow_short)
    uca = json.loads(args.uca.read_text(encoding="utf-8")) if args.uca else None
    presence = load_presence(args.citic_gt) if args.citic_gt else None
    folder = build_camera_day(
        plan, manifest, args.footage_root, args.output, settings, uca=uca, presence=presence
    )
    print(f"{spec.camera_day_id}: {plan.duration / 3600:.2f} h written to {folder}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m recallcam_shared.camera_days")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("scan", help="record local source files in the manifest")
    p.add_argument("--dataset", required=True)
    p.add_argument("--footage-root", type=Path, required=True)
    p.add_argument("--pattern", default="**/*.mp4")
    p.add_argument("--uca", type=Path, help="UCA JSON; marks annotated sources")
    p.add_argument(
        "--name-from",
        choices=("stem", "path"),
        default="stem",
        help="source ID from the file name (default) or from its folders and name",
    )
    p.set_defaults(run=scan)
    p = commands.add_parser("check", help="validate the manifest and camera-day specs")
    p.add_argument("--specs", type=Path, default=DEFAULT_SPECS)
    p.set_defaults(run=check)
    p = commands.add_parser("build", help="encode one camera-day and write its records")
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("--footage-root", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--uca", type=Path, help="UCA JSON to retime onto the camera-day")
    p.add_argument(
        "--citic-gt",
        type=Path,
        help="CITIC-MTMC folder with capture<n>_gt.mot.txt and map_config/: presence annotations",
    )
    p.add_argument("--allow-short", action="store_true", help="development builds under 2 h")
    p.set_defaults(run=build)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (CameraDayError, ValidationError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
