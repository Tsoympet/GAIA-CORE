"""Strict, code-free GAIA skill v1 envelope and Ed25519 verification."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_PACKAGE_BYTES = 4096
MAX_TEXT_BYTES = 16_384
ID_PATTERN = r"[a-z][a-z0-9-]{0,47}"
VERSION_PATTERN = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
REQUEST_PATTERN = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"

# Public verification material only; the bundled example signer is not an issuer service.
TRUSTED_KEYS: Mapping[str, bytes] = MappingProxyType(
    {
        "gaia-example-v1": bytes.fromhex(
            "e7207cd26b8edb4660890aecaeefb949819c3b23f3d6ad9ea49875d1de70bee3"
        )
    }
)


class SkillError(ValueError):
    """Malformed or unverifiable data; messages must not echo untrusted input."""


class SkillConflict(SkillError):
    """Immutable version, revoked version, or request id conflict."""


class SkillMissing(SkillError):
    """The requested skill or receipt does not exist."""


def check_ref(ref: str) -> str:
    if not re.fullmatch(rf"{ID_PATTERN}@{VERSION_PATTERN}", ref):
        raise SkillError("expected an exact lowercase id@major.minor.patch")
    return ref


def check_request_id(value: str) -> str:
    if not re.fullmatch(REQUEST_PATTERN, value):
        raise SkillError("invalid request id")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SkillError("duplicate JSON field")
        result[key] = value
    return result


def decode_object(raw: bytes, limit: int) -> dict[str, object]:
    if len(raw) > limit:
        raise SkillError("JSON byte limit exceeded")
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise SkillError("malformed UTF-8 JSON") from exc
    if not isinstance(obj, dict):
        raise SkillError("expected a JSON object")
    return obj


def operator_keys(path: Path | None) -> Mapping[str, bytes]:
    """Provision public keys from trusted local launch configuration, never a request."""
    if path is None:
        return TRUSTED_KEYS
    if not path.is_file():
        raise SkillError("provide a regular local trust file")
    with path.open("rb") as stream:
        entries = decode_object(stream.read(MAX_PACKAGE_BYTES + 1), MAX_PACKAGE_BYTES)
    if len(entries) > 16:
        raise SkillError("too many public keys")
    keys: dict[str, bytes] = {}
    for signer, public_hex in entries.items():
        if (
            not re.fullmatch(ID_PATTERN, signer)
            or not isinstance(public_hex, str)
            or not re.fullmatch(r"[a-f0-9]{64}", public_hex)
        ):
            raise SkillError("expected signer ids mapped to lowercase Ed25519 public key hex")
        keys[signer] = bytes.fromhex(public_hex)
    return keys


class Manifest(BaseModel):
    """All fields are required. No extension hooks, defaults, paths, or expressions."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    schema_id: Literal["gaia.skill.v1"] = Field(alias="schema")
    id: Annotated[str, Field(pattern=rf"^{ID_PATTERN}$")]
    version: Annotated[str, Field(pattern=rf"^{VERSION_PATTERN}$")]
    signer: Annotated[str, Field(pattern=rf"^{ID_PATTERN}$")]
    operation: Literal["citation.count"]
    permission: Literal["skill.invoke"]
    max_input_bytes: Annotated[int, Field(ge=1, le=MAX_TEXT_BYTES)]

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    manifest: Manifest
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


@dataclass(frozen=True)
class Verified:
    manifest: Manifest
    digest: str


def verify(raw: bytes, keys: Mapping[str, bytes] = TRUSTED_KEYS) -> Verified:
    try:
        envelope = Envelope.model_validate(decode_object(raw, MAX_PACKAGE_BYTES))
    except ValidationError as exc:
        raise SkillError("unsupported or malformed skill envelope") from exc
    manifest = envelope.manifest
    key = keys.get(manifest.signer)
    if key is None:
        raise SkillError("unknown signer")
    # All accepted strings are ASCII and the only number is a bounded integer.
    # Signing normalized *validated* values covers every permitted manifest field.
    canonical = json.dumps(
        manifest.model_dump(by_alias=True), sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    message = b"gaia.skill.v1\0" + canonical
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(bytes.fromhex(envelope.signature), message)
    except (InvalidSignature, ValueError) as exc:
        raise SkillError("invalid skill signature") from exc
    return Verified(manifest, hashlib.sha256(message).hexdigest())
