"""Create missing NIR sandbox signing secrets without rotating an existing key.

Run once per vault at a time, using an Azure CLI identity with secret Get/Set
permissions. Key Vault writes two separate secrets, so a retry can finish a
key-only bootstrap after an interrupted certificate write. No PEM is written to
disk or printed. This is an operator bootstrap, not application startup logic.
"""

import argparse
import re
import sys
from datetime import UTC, datetime, timedelta

from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

KEY_NAME = "nir-signing-key"
CERT_NAME = "nir-signing-cert"


def read_secret(client, name: str) -> str | None:
    """Only a missing secret permits creation; access/network errors must stop it."""
    try:
        secret = client.get_secret(name)
    except ResourceNotFoundError as exc:
        if getattr(exc.error, "code", None) == "SecretNotFound":
            return None
        raise
    now = datetime.now(UTC)
    properties = secret.properties
    if (
        properties.enabled is False
        or (properties.not_before is not None and properties.not_before > now)
        or (properties.expires_on is not None and properties.expires_on <= now)
    ):
        raise ValueError(f"{name} is disabled or outside its validity period; review it manually")
    if not secret.value:
        raise ValueError(f"{name} is empty; review it manually")
    return secret.value.replace("\\n", "\n")


def load_key(pem: str) -> rsa.RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError(f"{KEY_NAME} is not an unencrypted PEM private key") from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise ValueError(f"{KEY_NAME} must be an RSA private key of at least 2048 bits")
    return key


def validate_certificate(pem: str, key: rsa.RSAPrivateKey) -> x509.Certificate:
    try:
        cert = x509.load_pem_x509_certificate(pem.encode())
    except ValueError:
        raise ValueError(f"{CERT_NAME} is not a PEM certificate") from None
    public_key = cert.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.public_numbers() != key.public_key().public_numbers():
        raise ValueError("NIR signing key and certificate do not match; review them manually")
    if not cert.not_valid_before_utc <= datetime.now(UTC) < cert.not_valid_after_utc:
        raise ValueError("NIR signing certificate is outside its validity period; renew it manually")
    return cert


def sandbox_certificate(key: rsa.RSAPrivateKey, common_name: str, days: int) -> x509.Certificate:
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )


def ensure_signing_pair(client, *, environment: str, common_name: str, days: int = 365) -> tuple[str, x509.Certificate]:
    """Reuse a valid pair, or bootstrap sandbox secrets; never replace a secret.

    Do not run concurrent writers against the same vault: Key Vault has no atomic
    create-if-absent operation across the two secrets. An existing certificate
    without a key cannot be repaired by generating a new, unrelated key.
    """
    if environment != "sandbox":
        raise ValueError("Automatic self-signed NIR provisioning is restricted to sandbox")
    if not 1 <= days <= 365:
        raise ValueError("Certificate lifetime must be between 1 and 365 days")
    if not common_name.strip() or len(common_name.encode("utf-8")) > 64:
        raise ValueError("Certificate common name must contain 1 to 64 UTF-8 bytes")

    key_pem = read_secret(client, KEY_NAME)
    cert_pem = read_secret(client, CERT_NAME)
    if cert_pem is not None and key_pem is None:
        raise ValueError("NIR signing certificate exists without its key; restore the matching key manually")
    if key_pem is not None:
        key = load_key(key_pem)
        if cert_pem is not None:
            return "Reused existing signing pair", validate_certificate(cert_pem, key)
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)

    cert = sandbox_certificate(key, common_name, days)
    if key_pem is None:
        client.set_secret(
            KEY_NAME,
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode(),
            content_type="application/x-pem-file",
        )
    client.set_secret(
        CERT_NAME,
        cert.public_bytes(serialization.Encoding.PEM).decode(),
        content_type="application/x-pem-file",
        expires_on=cert.not_valid_after_utc,
    )
    # Check the stored pair as well, including a completed retry after a lost reply.
    stored_key = read_secret(client, KEY_NAME)
    stored_cert = read_secret(client, CERT_NAME)
    if stored_key is None or stored_cert is None:
        raise ValueError("NIR signing secrets were not both present after provisioning")
    cert = validate_certificate(stored_cert, load_key(stored_key))
    return "Created sandbox signing pair" if key_pem is None else "Created certificate for existing sandbox key", cert


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault-name", required=True)
    parser.add_argument("--environment", choices=("sandbox",), required=True)
    parser.add_argument("--common-name", default="Xhuma NIR sandbox signing")
    parser.add_argument("--days", type=int, default=365)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]", args.vault_name) or "--" in args.vault_name:
        parser.error("Invalid Azure Key Vault name")
    try:
        with (
            AzureCliCredential() as credential,
            SecretClient(vault_url=f"https://{args.vault_name}.vault.azure.net", credential=credential) as client,
        ):
            status, cert = ensure_signing_pair(
                client, environment=args.environment, common_name=args.common_name, days=args.days
            )
    except ValueError as exc:
        print(f"NIR provisioning failed: {exc}", file=sys.stderr)
        return 1
    except AzureError:
        # Azure error bodies can contain request data. Keep diagnostics secret-free.
        print(
            "NIR provisioning failed: Azure request failed; check login, vault access and secret state", file=sys.stderr
        )
        return 1
    print(f"{status}. Certificate expires {cert.not_valid_after_utc.isoformat()}.")
    print(f"Certificate SHA-256: {cert.fingerprint(hashes.SHA256()).hex()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
