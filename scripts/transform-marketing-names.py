#!/usr/bin/env python3
"""
Transform Cisco device-type YAML files where `model` is a marketing name:
  1. Move the marketing model name to `description`
  2. Copy `part_number` into `model`
  3. Regenerate `slug` based on the new model (part_number)

If an existing `description` is already present, its value is appended to `comments`
(or placed in a new `comments` line) before being overwritten.

Usage:
  python scripts/transform-marketing-names.py          # dry-run (no files changed)
  python scripts/transform-marketing-names.py --apply  # write changes
  python scripts/transform-marketing-names.py --apply --dir device-types/Cisco
"""

import argparse
import yaml
from os import walk, path


# Brand prefixes that indicate a marketing/product name even without a space
BRAND_PREFIXES = (
    "catalyst",
    "nexus",
    "meraki",
    "aironet",
    "firepower",
    "unified",
)


def is_marketing_name(model: str) -> bool:
    """Return True if the model value looks like a marketing/product name."""
    if " " in model:
        return True
    lower = model.lower()
    return any(lower.startswith(prefix) for prefix in BRAND_PREFIXES)


def slugify_part_number(value: str) -> str:
    """
    Slugify a part_number value using the same logic as tests/device_types.py
    _slugify_part_number().
    """
    slugified = (
        value.casefold()
        .replace(" ", "-")
        .replace("-+", "-plus")
        .replace("+", "-plus-")
        .replace("_", "-")
        .replace("&", "-and-")
        .replace("!", "")
        .replace("/", "-")
        .replace(",", "")
        .replace("'", "")
        .replace("*", "-")
        .replace("(", "")
        .replace(")", "")
        .replace(";", "")
    )
    if slugified.endswith("-"):
        slugified = slugified[:-1]
    return slugified


def make_new_slug(manufacturer_slug: str, part_number: str) -> str:
    """Build the new slug from manufacturer slug and part_number."""
    slug_pn = slugify_part_number(part_number)
    new_slug = f"{manufacturer_slug}-{slug_pn}"
    # Deduplicate manufacturer prefix (e.g. cisco-cisco-xxx → cisco-xxx),
    # matching the logic in scripts/fix-slugs.py.
    mfr_dash = f"{manufacturer_slug}-"
    if manufacturer_slug != "apple" and new_slug.count(mfr_dash) > 1:
        new_slug = new_slug.replace(mfr_dash, "", 1)
    if new_slug.endswith("-"):
        new_slug = new_slug[:-1]
    return new_slug


def yaml_scalar(value: str) -> str:
    """
    Return a YAML-safe inline scalar string for the given value (no trailing newline).
    Uses PyYAML to handle quoting automatically. width=2**31 prevents line wrapping.
    """
    dumped = yaml.dump(
        {"v": value},
        default_flow_style=False,
        allow_unicode=True,
        width=2**31,
    )
    # dumped is like "v: some value\n" or "v: 'quoted value'\n"
    return dumped[3:].rstrip("\n")


def parse_line_value(line: str):
    """Extract the Python value from a top-level 'key: value' YAML line."""
    rest = line.split(": ", 1)[1].rstrip("\n")
    try:
        return yaml.safe_load(rest)
    except yaml.YAMLError:
        return rest


def transform_file(filepath: str, apply: bool):
    """
    Analyse one YAML file and optionally transform it.

    Returns either:
      - a string status: 'unchanged' | 'skipped:<reason>'
      - a tuple: ('transformed', list_of_change_descriptions)
    """
    with open(filepath, "r", encoding="utf-8") as f:
        lines = f.readlines()

    # --- Parse top-level fields ---
    model = None
    model_idx = None
    part_number = None
    slug = None
    slug_idx = None
    description = None
    description_idx = None
    comments = None
    comments_idx = None

    for idx, line in enumerate(lines):
        # Only match top-level keys (no leading whitespace)
        if line.startswith("model: "):
            model = parse_line_value(line)
            model_idx = idx
        elif line.startswith("part_number: "):
            part_number = parse_line_value(line)
        elif line.startswith("slug: "):
            slug = parse_line_value(line)
            slug_idx = idx
        elif line.startswith("description: "):
            description = parse_line_value(line)
            description_idx = idx
        elif line.startswith("comments: "):
            comments = parse_line_value(line)
            comments_idx = idx

    # --- Guard conditions ---
    if model is None:
        return "skipped:no-model"
    model_str = str(model)
    if not is_marketing_name(model_str):
        return "unchanged"
    if not part_number:
        return "skipped:no-part_number"

    part_number_str = str(part_number)

    # --- Calculate new slug ---
    manufacturer_slug = "cisco"  # hardcoded; this script targets Cisco only
    new_slug = make_new_slug(manufacturer_slug, part_number_str)

    # --- Build mutated line list ---
    new_lines = list(lines)
    change_log = []

    # 1. Replace model value with part_number
    new_lines[model_idx] = f"model: {yaml_scalar(part_number_str)}\n"
    change_log.append(f"  model:       {model_str!r} -> {part_number_str!r}")

    # 2. Handle description field
    if description_idx is not None:
        existing_desc = str(description) if description is not None else ""
        if existing_desc:
            # Salvage existing description into comments before overwriting
            if comments_idx is not None:
                existing_comments_str = str(comments) if comments is not None else ""
                new_comments_value = existing_comments_str + " | " + existing_desc
                new_lines[comments_idx] = f"comments: {yaml_scalar(new_comments_value)}\n"
                change_log.append(f"  comments:    appended {existing_desc!r}")
            else:
                # Insert a new comments line immediately after description
                insert_at = description_idx + 1
                new_lines.insert(insert_at, f"comments: {yaml_scalar(existing_desc)}\n")
                change_log.append(f"  comments:    (new) {existing_desc!r}")
        # Overwrite description with the old marketing name
        # Re-find description_idx after possible insertion above
        for idx, line in enumerate(new_lines):
            if line.startswith("description: "):
                new_lines[idx] = f"description: {yaml_scalar(model_str)}\n"
                break
        change_log.append(f"  description: (overwritten) {model_str!r}")
    else:
        # Insert a new description line after the slug line (or after model if no slug)
        insert_after = slug_idx if slug_idx is not None else model_idx
        new_lines.insert(insert_after + 1, f"description: {yaml_scalar(model_str)}\n")
        change_log.append(f"  description: (new) {model_str!r}")

    # 3. Update slug (re-scan new_lines to handle any index shifts from insertions)
    for idx, line in enumerate(new_lines):
        if line.startswith("slug: "):
            new_lines[idx] = f"slug: {new_slug}\n"
            break
    if slug != new_slug:
        change_log.append(f"  slug:        {slug!r} -> {new_slug!r}")
    else:
        change_log.append(f"  slug:        {slug!r} (unchanged)")

    # --- Write or dry-run ---
    if apply:
        with open(filepath, "w", encoding="utf-8") as f:
            f.writelines(new_lines)

    return "transformed", change_log


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Transform Cisco device-type YAML files where `model` is a marketing name. "
            "Default mode is dry-run; pass --apply to write changes."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes to files (default: dry-run, no files changed)",
    )
    parser.add_argument(
        "--dir",
        default=None,
        help="Directory to scan (default: <repo>/device-types/Cisco)",
    )
    args = parser.parse_args()

    script_dir = path.dirname(path.realpath(__file__))
    target_dir = args.dir or path.join(script_dir, "..", "device-types", "Cisco")
    target_dir = path.normpath(target_dir)

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"Mode: {mode}")
    print(f"Directory: {target_dir}")
    print()

    n_transformed = 0
    n_skipped_no_pn = 0
    n_skipped_other = 0
    n_unchanged = 0

    for root, dirs, files in walk(target_dir):
        dirs.sort()
        for filename in sorted(files):
            if "." not in filename:
                continue
            ext = filename.rsplit(".", 1)[-1]
            if ext not in ("yaml", "yml"):
                continue

            filepath = path.join(root, filename)
            result = transform_file(filepath, apply=args.apply)

            if isinstance(result, tuple):
                status, changes = result
            else:
                status = result
                changes = []

            rel = path.relpath(filepath, target_dir)

            if status == "transformed":
                n_transformed += 1
                verb = "TRANSFORMED" if args.apply else "WOULD TRANSFORM"
                print(f"{verb}: {rel}")
                for c in changes:
                    print(c)
            elif status == "skipped:no-part_number":
                n_skipped_no_pn += 1
                print(f"SKIP (no part_number): {rel}")
            elif status.startswith("skipped:"):
                n_skipped_other += 1
            else:
                n_unchanged += 1

    print()
    print(f"{'Applied' if args.apply else 'Would transform'}: {n_transformed}")
    print(f"Skipped (no part_number):      {n_skipped_no_pn}")
    print(f"Skipped (other):               {n_skipped_other}")
    print(f"Unchanged (not marketing name): {n_unchanged}")


if __name__ == "__main__":
    main()
