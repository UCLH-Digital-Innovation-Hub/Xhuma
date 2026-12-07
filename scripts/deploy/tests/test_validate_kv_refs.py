import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.deploy.validate_kv_refs import NIR_REFERENCES, unresolved_references


def reference(name, vault="play-kv", status="Resolved"):
    return {"name": name, "properties": {"vaultName": vault, "status": status}}


def test_shared_checks_retained_without_enabling_local_nir():
    payload = {
        "value": [
            reference("SHARED_OK", "shared-kv"),
            reference("SHARED_FAILED", "SHARED-KV", "SecretNotFound"),
            reference("EPIC_CA_CERT", status="SecretNotFound"),
            reference("NIR_SIGNING_KEY", status="SecretNotFound"),
            {"name": "NON_KV_SETTING", "properties": {"vaultName": None}},
        ]
    }
    assert unresolved_references(payload, "shared-kv") == ["SHARED_FAILED"]


@pytest.mark.parametrize("failure", ["missing", "SecretNotFound", "AccessDenied"])
def test_enabled_nir_requires_every_reference(failure):
    items = [reference(name) for name in NIR_REFERENCES if name != "NIR_SIGNING_CERT"]
    if failure != "missing":
        items.append(reference("NIR_SIGNING_CERT", status=failure))
    assert unresolved_references({"value": items}, "shared-kv", True) == ["NIR_SIGNING_CERT"]


@pytest.mark.parametrize("resolved", [True, False])
def test_cli_reports_status_without_secret_values(tmp_path, resolved):
    payload = {"value": [reference(name) for name in NIR_REFERENCES] if resolved else []}
    payload["value"].append({"name": "UNRELATED", "properties": {"value": "must-not-be-printed"}})
    path = tmp_path / "references.json"
    path.write_text(json.dumps(payload))
    result = subprocess.run(
        [
            sys.executable,
            "scripts/deploy/validate_kv_refs.py",
            str(path),
            "--shared-vault",
            "shared-kv",
            "--nir-enabled",
            "true",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == (0 if resolved else 1)
    assert "must-not-be-printed" not in result.stdout + result.stderr


def test_only_play_opts_into_sandbox_and_workflow_checks_live_flag():
    play = Path("infra/env/play.tfvars").read_text()
    assert "nir_discovery_enabled = true" in play
    assert 'nir_env               = "sandbox"' in play
    for environment in ("int", "prd"):
        assert "nir_discovery_enabled = true" not in Path(f"infra/env/{environment}.tfvars").read_text()
    settings = Path("infra/main.tf").read_text()
    for name in NIR_REFERENCES:
        line = next(line for line in settings.splitlines() if f'"{name}"' in line)
        assert "var.nir_discovery_enabled ?" in line
        assert "azurerm_key_vault.local_kv.name" in line
    workflow = Path(".github/workflows/matrix-deploy.yml").read_text()
    assert "[?name=='NIR_DISCOVERY_ENABLED'].value | [0]" in workflow
    assert "python scripts/deploy/validate_kv_refs.py kv_refs.json" in workflow
