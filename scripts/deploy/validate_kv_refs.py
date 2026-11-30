"""Report unresolved required App Service references without printing secret data."""

import argparse
import json
from pathlib import Path

NIR_REFERENCES = {
    "NIR_SIGNING_KEY",
    "NIR_SIGNING_CERT",
    "NIR_ISSUER",
}


def unresolved_references(payload: dict, shared_vault: str, nir_enabled: bool = False) -> list[str]:
    """Keep shared-vault checks and require all three local NIR references when enabled."""
    references = {item["name"]: item.get("properties") or {} for item in payload["value"]}
    required = {
        name
        for name, properties in references.items()
        if (properties.get("vaultName") or "").lower() == shared_vault.lower()
    }
    if nir_enabled:
        required.update(NIR_REFERENCES)
    return sorted(name for name in required if references.get(name, {}).get("status") != "Resolved")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("response", type=Path)
    parser.add_argument("--shared-vault", required=True)
    parser.add_argument("--nir-enabled", choices=("true", "false"), required=True)
    args = parser.parse_args()
    failed = unresolved_references(json.loads(args.response.read_text()), args.shared_vault, args.nir_enabled == "true")
    if failed:
        print("Unresolved required Key Vault references: " + ", ".join(failed))
        return 1
    print("All required Key Vault references are Resolved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
