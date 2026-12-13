"""Local operator interface for the signed skill registry; JSON on stdout."""

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, BinaryIO, cast

import typer
from typer.core import TyperGroup

from gaia.security.permission_manager import Permission, PermissionManager
from gaia.skills.manifest import (
    MAX_PACKAGE_BYTES,
    MAX_TEXT_BYTES,
    SkillError,
    check_ref,
    operator_keys,
    verify,
)
from gaia.skills.registry import DEFAULT_SKILLS_DB, SkillRegistry, resource


class SkillsGroup(TyperGroup):
    def invoke(self, ctx: object) -> object:
        try:
            return super().invoke(cast(typer.Context, ctx))
        except (SkillError, OSError, sqlite3.Error) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc


app = typer.Typer(cls=SkillsGroup, help="Manage signed local data transformations.")


@dataclass(frozen=True)
class Operator:
    db: Path
    allow: str | None
    keys: Mapping[str, bytes]


@app.callback()
def scope(
    ctx: typer.Context,
    db: Path = DEFAULT_SKILLS_DB,
    allow: Annotated[str | None, typer.Option(help="Approve this exact id@version only.")] = None,
    trust_file: Annotated[
        Path | None, typer.Option(help="Local signer-to-public-key JSON.")
    ] = None,
) -> None:
    ctx.obj = Operator(db, None if allow is None else check_ref(allow), operator_keys(trust_file))


def _registry(ctx: typer.Context, action: Permission | None = None) -> SkillRegistry:
    operator = cast(Operator, ctx.obj)
    permissions = PermissionManager()
    permissions.grant(Permission.KERNEL_READ, "skill:*", "local CLI inspection")
    if operator.allow and action is not None:
        permissions.grant(
            action, resource(operator.allow), "local CLI approval", human_approved=True
        )
    return SkillRegistry(operator.db, permissions, operator.keys)


def _bounded(stream: BinaryIO, limit: int) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise SkillError("byte limit exceeded")
    return data


def _package(path: Path) -> bytes:
    if not path.is_file():
        raise SkillError("provide a regular local package file")
    with path.open("rb") as stream:
        return _bounded(stream, MAX_PACKAGE_BYTES)


@app.command("verify")
def verify_package(ctx: typer.Context, package: Path) -> None:
    """Verify an envelope without installing it or opening the skills database."""
    signed = verify(_package(package), cast(Operator, ctx.obj).keys)
    typer.echo(json.dumps({"ref": signed.manifest.ref, "manifest_sha256": signed.digest}))


@app.command()
def install(ctx: typer.Context, package: Path) -> None:
    """Install an immutable version from a local signed envelope."""
    info = _registry(ctx, Permission.PACKAGE_INSTALL).install(_package(package))
    typer.echo(info.model_dump_json(by_alias=True))


@app.command()
def inspect(ctx: typer.Context, ref: str) -> None:
    """Re-verify and inspect an installed version and its lifecycle state."""
    typer.echo(_registry(ctx).inspect(ref).model_dump_json(by_alias=True))


@app.command()
def invoke(ctx: typer.Context, ref: str, request_id: str) -> None:
    """Count citation markers in UTF-8 text from stdin; print the durable receipt."""
    data = _bounded(typer.get_binary_stream("stdin"), MAX_TEXT_BYTES)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillError("input must be valid UTF-8") from exc
    receipt = _registry(ctx, Permission.SKILL_INVOKE).invoke(ref, request_id, text)
    typer.echo(receipt.model_dump_json())


@app.command()
def receipt(ctx: typer.Context, request_id: str) -> None:
    """Read an existing receipt, even after the corresponding version is revoked."""
    typer.echo(_registry(ctx).receipt(request_id).model_dump_json())


@app.command()
def revoke(ctx: typer.Context, ref: str) -> None:
    """Permanently disable this version. Repeating the operation is harmless."""
    when = _registry(ctx, Permission.SKILL_REVOKE).revoke(ref)
    typer.echo(json.dumps({"ref": ref, "revoked_at": when}))
