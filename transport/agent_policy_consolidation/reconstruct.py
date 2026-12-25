#!/usr/bin/env python3
"""Reconstruct the two full files from the gzip+base64 transport chunks.

Reads only the transport files listed in manifest.json that sits next to this
script (transport/agent_policy_consolidation/). Uses no network and no
secrets. Writes only to the two allowed destination paths declared in the
manifest, under --dest-root (default: the repository root, i.e. the parent of
the transport/ directory).

Usage:
    python3 transport/agent_policy_consolidation/reconstruct.py
    python3 transport/agent_policy_consolidation/reconstruct.py --dest-root /tmp/out
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import sys
from pathlib import Path

ALLOWED_DESTINATIONS = frozenset(
    {
        "zf_v6/unified_authority.py",
        "test_agent_policy_consolidation.py",
    }
)
TRANSPORT_DIR_REL = "transport/agent_policy_consolidation"
TRANSPORT_DIR = Path(__file__).resolve().parent
REPO_ROOT = TRANSPORT_DIR.parents[1]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_manifest() -> dict:
    manifest_path = TRANSPORT_DIR / "manifest.json"
    with manifest_path.open("r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    if manifest.get("transport_version") != 1:
        raise ValueError("unsupported transport_version")
    if manifest.get("transport_dir") != TRANSPORT_DIR_REL:
        raise ValueError("unexpected transport_dir in manifest")
    if not manifest.get("payloads"):
        raise ValueError("manifest lists no payloads")
    return manifest


def read_chunk(chunk: dict) -> str:
    rel = chunk["path"]
    prefix = TRANSPORT_DIR_REL + "/"
    name = rel[len(prefix):] if rel.startswith(prefix) else ""
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError(f"chunk path escapes transport dir: {rel!r}")
    raw = (TRANSPORT_DIR / name).read_bytes()
    if len(raw) != chunk["chars"]:
        raise ValueError(
            f"{name}: expected {chunk['chars']} chars, got {len(raw)}"
        )
    digest = sha256_hex(raw)
    if digest != chunk["sha256"]:
        raise ValueError(f"{name}: chunk sha256 mismatch")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{name}: chunk is not ASCII text") from exc


def reconstruct_payload(payload: dict) -> bytes:
    dest = payload["destination"]
    if dest not in ALLOWED_DESTINATIONS:
        raise ValueError(f"destination not allowed: {dest!r}")
    chunks = payload.get("chunks") or []
    if not chunks:
        raise ValueError(f"{dest}: no chunks listed")
    joined = "".join(read_chunk(chunk) for chunk in chunks)
    if len(joined) != payload["payload_chars"]:
        raise ValueError(f"{dest}: joined payload length mismatch")
    try:
        compressed = base64.b64decode(joined, validate=True)
    except Exception as exc:  # binascii.Error and friends
        raise ValueError(f"{dest}: invalid base64 payload") from exc
    try:
        data = gzip.decompress(compressed)
    except OSError as exc:
        raise ValueError(f"{dest}: invalid gzip payload") from exc
    if len(data) != payload["original_bytes"]:
        raise ValueError(f"{dest}: original byte size mismatch")
    if sha256_hex(data) != payload["original_sha256"]:
        raise ValueError(f"{dest}: original sha256 mismatch")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconstruct files from the agent policy consolidation transport."
    )
    parser.add_argument(
        "--dest-root",
        type=Path,
        default=REPO_ROOT,
        help=(
            "directory under which the two allowed destination files are written "
            "(default: repository root, the parent of transport/)"
        ),
    )
    args = parser.parse_args(argv)
    dest_root = args.dest_root.resolve()

    try:
        return run(dest_root)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"reconstruct failed: {exc}", file=sys.stderr)
        return 1


def run(dest_root: Path) -> int:
    manifest = load_manifest()
    reconstructed: list[tuple[str, bytes, str]] = []
    for payload in manifest["payloads"]:
        data = reconstruct_payload(payload)
        reconstructed.append(
            (payload["destination"], data, payload["original_sha256"])
        )

    for dest, data, expected_sha256 in reconstructed:
        target = (dest_root / dest).resolve()
        if target != dest_root / dest or dest not in ALLOWED_DESTINATIONS:
            raise ValueError(f"refusing to write outside allowed destinations: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written_sha256 = sha256_hex(target.read_bytes())
        if written_sha256 != expected_sha256:
            raise ValueError(f"{dest}: written file sha256 mismatch")
        print(f"OK {dest} bytes={len(data)} sha256={written_sha256}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
