#!/usr/bin/env python3
"""Generate a Markdown inventory from npm's lockfile-backed CycloneDX SBOM."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def license_names(component: dict) -> list[str]:
    names: set[str] = set()
    for entry in component.get("licenses", []):
        if isinstance(entry.get("expression"), str):
            names.add(entry["expression"])
        elif isinstance(entry.get("license"), dict):
            license_data = entry["license"]
            value = license_data.get("id") or license_data.get("name")
            if isinstance(value, str) and value.strip():
                names.add(value.strip())
    return sorted(names)


def main() -> int:
    result = subprocess.run(
        ["npm", "sbom", "--package-lock-only", "--sbom-format=cyclonedx", "--sbom-type=application"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        sys.stderr.write(result.stderr)
        return result.returncode
    try:
        sbom = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"npm sbom returned invalid JSON: {exc}") from exc

    components = sorted(
        sbom.get("components", []),
        key=lambda item: (item.get("name", "").casefold(), item.get("version", "")),
    )
    if not components:
        raise SystemExit("npm sbom did not report any dependency components")

    lines = [
        "# Farside npm dependency license inventory",
        "",
        "Generated from `package-lock.json` by `python3 scripts/generate-npm-license-inventory.py`.",
        "The inventory includes the locked npm dependency graph (including development dependencies).",
        "License values come from npm package metadata in the lockfile and are not a legal opinion.",
        "It does not cover Firefox, uBlock Origin, container base images, OS packages, fonts, or other runtime artifacts.",
        "",
        f"Components: {len(components)}",
        "",
        "| Package | Version | Declared license |",
        "|---|---:|---|",
    ]
    missing: list[str] = []
    for component in components:
        name = component.get("name", "(unnamed)")
        version = component.get("version", "(unknown)")
        licenses = license_names(component)
        if not licenses:
            missing.append(f"{name}@{version}")
        license_text = ", ".join(licenses) if licenses else "Not declared in npm metadata"
        safe_name = name.replace("|", "\\|")
        safe_license = license_text.replace("|", "\\|")
        lines.append(f"| `{safe_name}` | `{version}` | {safe_license} |")
    if missing:
        lines.extend(["", "## Missing license metadata", ""])
        lines.extend(f"- `{item}`" for item in missing)

    output = ROOT / "DEPENDENCY-LICENSES.md"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {output.name}: {len(components)} components, {len(missing)} without declared license metadata")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
