from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.nir.config import NIRDiscoveryConfig
from scripts.deploy import ensure_nir_signing as provision


class Vault:
    def __init__(self):
        self.secrets = {}
        self.writes = []
        self.fail_certificate = False

    def get_secret(self, name):
        if name not in self.secrets:
            error = ResourceNotFoundError()
            error.error = SimpleNamespace(code="SecretNotFound")
            raise error
        return self.secrets[name]

    def set_secret(self, name, value, **kwargs):
        if self.fail_certificate and name == provision.CERT_NAME:
            raise HttpResponseError("Simulated interrupted certificate write")
        self.writes.append(name)
        self.secrets[name] = SimpleNamespace(
            value=value,
            properties=SimpleNamespace(enabled=True, not_before=None, expires_on=kwargs.get("expires_on")),
        )


def ensure(vault, **kwargs):
    return provision.ensure_signing_pair(vault, environment="sandbox", common_name="Xhuma Play NIR", **kwargs)


@pytest.fixture
def vault():
    vault = Vault()
    ensure(vault)
    vault.writes.clear()
    return vault


def test_generated_pair_loads_in_application_and_signs(monkeypatch):
    vault = Vault()
    status, cert = ensure(vault)
    assert status == "Created sandbox signing pair"
    assert vault.writes == [provision.KEY_NAME, provision.CERT_NAME]
    key_pem = vault.secrets[provision.KEY_NAME].value
    cert_pem = vault.secrets[provision.CERT_NAME].value
    for name in ("NIR_SIGNING_KEY_PATH", "NIR_SIGNING_CERT_PATH", "NIR_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "NIR_DISCOVERY_ENABLED": "true",
        "NIR_ENV": "sandbox",
        "NIR_SIGNING_KEY": key_pem,
        "NIR_SIGNING_CERT": cert_pem,
        "NIR_ISSUER": "urn:test:xhuma",
    }.items():
        monkeypatch.setenv(name, value)
    config = NIRDiscoveryConfig.from_env()
    assert config.signing_key.key_size == 3072
    signature = config.signing_key.sign(b"NIR assertion", padding.PKCS1v15(), hashes.SHA256())
    cert.public_key().verify(signature, b"NIR assertion", padding.PKCS1v15(), hashes.SHA256())
    cert.public_key().verify(cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(), hashes.SHA256())
    assert cert.extensions.get_extension_for_class(x509.KeyUsage).value.digital_signature
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert timedelta(days=364) < cert.not_valid_after_utc - datetime.now(UTC) <= timedelta(days=365)


def test_repeat_does_not_create_versions_or_rotate(vault):
    values = {name: secret.value for name, secret in vault.secrets.items()}
    status, _ = ensure(vault)
    assert status == "Reused existing signing pair"
    assert vault.writes == []
    assert {name: secret.value for name, secret in vault.secrets.items()} == values


def test_retry_after_certificate_write_failure_preserves_key():
    vault = Vault()
    vault.fail_certificate = True
    with pytest.raises(HttpResponseError):
        ensure(vault)
    key_pem = vault.secrets[provision.KEY_NAME].value
    vault.fail_certificate = False
    status, cert = ensure(vault)
    assert status == "Created certificate for existing sandbox key"
    assert vault.writes.count(provision.KEY_NAME) == 1
    assert vault.secrets[provision.KEY_NAME].value == key_pem
    assert cert.public_key().public_numbers() == provision.load_key(key_pem).public_key().public_numbers()


def test_certificate_without_key_is_not_replaced(vault):
    del vault.secrets[provision.KEY_NAME]
    with pytest.raises(ValueError, match="restore the matching key"):
        ensure(vault)
    assert vault.writes == []


@pytest.mark.parametrize(
    "state",
    [
        "malformed-key",
        "malformed-cert",
        "mismatch",
        "expired-cert",
        "disabled",
        "expired-secret",
        "future-secret",
        "empty",
    ],
)
def test_invalid_existing_material_is_not_replaced(vault, state):
    key_secret = vault.secrets[provision.KEY_NAME]
    cert_secret = vault.secrets[provision.CERT_NAME]
    if state == "malformed-key":
        key_secret.value = "not a key"
    elif state == "malformed-cert":
        cert_secret.value = "not a certificate"
    elif state == "mismatch":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key_secret.value = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
    elif state == "expired-cert":
        key = provision.load_key(key_secret.value)
        subject = x509.load_pem_x509_certificate(cert_secret.value.encode()).subject
        expired = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=2))
            .not_valid_after(datetime.now(UTC) - timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        cert_secret.value = expired.public_bytes(serialization.Encoding.PEM).decode()
    elif state == "disabled":
        key_secret.properties.enabled = False
    elif state == "expired-secret":
        cert_secret.properties.expires_on = datetime.now(UTC) - timedelta(days=1)
    elif state == "future-secret":
        key_secret.properties.not_before = datetime.now(UTC) + timedelta(days=1)
    elif state == "empty":
        key_secret.value = ""
    with pytest.raises(ValueError):
        ensure(vault)
    assert vault.writes == []


@pytest.mark.parametrize("code", ["VaultNotFound", "Forbidden", "timeout"])
def test_access_errors_are_not_treated_as_missing_secrets(code):
    client = MagicMock()
    error = ResourceNotFoundError() if code == "VaultNotFound" else HttpResponseError()
    error.error = SimpleNamespace(code=code)
    client.get_secret.side_effect = error
    with pytest.raises(HttpResponseError):
        ensure(client)
    client.set_secret.assert_not_called()


@pytest.mark.parametrize("environment", ["int", "production"])
def test_other_environments_rejected_before_vault_access(environment):
    client = MagicMock()
    with pytest.raises(ValueError, match="restricted to sandbox"):
        provision.ensure_signing_pair(client, environment=environment, common_name="test")
    client.get_secret.assert_not_called()
    client.set_secret.assert_not_called()


def test_cli_does_not_print_pem_or_azure_error_body(monkeypatch, capsys, vault):
    monkeypatch.setattr(provision, "AzureCliCredential", MagicMock())
    client_factory = MagicMock()
    client_factory.return_value.__enter__.return_value = vault
    monkeypatch.setattr(provision, "SecretClient", client_factory)
    args = ["--vault-name", "xhuma-app-play-kv", "--environment", "sandbox"]
    assert provision.main(args) == 0
    output = capsys.readouterr()
    assert "SHA-256" in output.out
    assert "PRIVATE KEY" not in output.out + output.err
    vault.get_secret = MagicMock(side_effect=HttpResponseError("private-secret-value"))
    assert provision.main(args) == 1
    output = capsys.readouterr()
    assert "private-secret-value" not in output.out + output.err
