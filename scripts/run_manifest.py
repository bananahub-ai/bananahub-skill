"""Local run manifests for BananaHub generation and edit calls."""

from __future__ import annotations

import hashlib
import json
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

try:
    from generation_spec import spec_hash
except ImportError:  # pragma: no cover
    from scripts.generation_spec import spec_hash


MANIFEST_SCHEMA_VERSION = 1


def _sha256_path(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def asset_record(path, role=None, width=None, height=None, mime=None, redact_path=False):
    """Describe one local input or output without embedding its contents."""
    asset_path = Path(path)
    record = {
        "path": "[redacted]" if redact_path else str(asset_path),
        "sha256": _sha256_path(asset_path),
        "bytes": asset_path.stat().st_size,
        "mime": mime or mimetypes.guess_type(asset_path.name)[0] or "application/octet-stream",
    }
    if role:
        record["role"] = role
    if width is not None and height is not None:
        record["dimensions"] = {"width": int(width), "height": int(height)}
    return record


def redact_spec(spec):
    """Return a privacy-aware copy of a GenerationSpec for local persistence."""
    serialized = json.loads(json.dumps(spec, ensure_ascii=False))
    if serialized.get("privacy_class") not in {"confidential", "biometric"}:
        return serialized

    serialized["prompt"] = "[redacted]"
    constraints = serialized.get("constraints")
    if isinstance(constraints, dict):
        for key in ("exact_text", "must_keep", "must_avoid", "allowed_delta"):
            if constraints.get(key):
                constraints[key] = "[redacted]"
        if constraints.get("approved_baseline"):
            constraints["approved_baseline"] = "[redacted]"
    for reference in serialized.get("references") or []:
        if isinstance(reference, dict) and reference.get("path"):
            reference["path"] = "[redacted]"
    return serialized


def build_manifest(
    *,
    spec,
    status,
    route,
    request,
    delivery=None,
    input_assets,
    output_assets,
    started_at,
    duration_ms,
    retry=None,
    response_metadata=None,
    postprocess=None,
    evaluation=None,
    warnings=None,
):
    """Build a JSON-serializable manifest for one completed provider call."""
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run_id": str(uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "started_at": started_at,
        "duration_ms": int(duration_ms),
        "status": status,
        "generation_spec_hash": spec_hash(spec),
        "generation_spec": redact_spec(spec),
        "route": route,
        "request": request,
        "delivery": delivery or {},
        "inputs": input_assets,
        "outputs": output_assets,
        "retry": retry or {},
        "response_metadata": response_metadata or {},
        "postprocess": postprocess or [],
        "evaluation": evaluation or {},
        "warnings": list(warnings or []),
    }


def default_manifest_path(output_path):
    output_path = Path(output_path)
    return output_path.with_name(output_path.name + ".bananahub.json")


def write_manifest(manifest, output_path=None, manifest_path=None):
    """Write a manifest atomically enough for local single-process use."""
    target = Path(manifest_path) if manifest_path else default_manifest_path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + f".{uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
    return target
