#!/usr/bin/env python3
"""Split main.py, all zf_v6/**/*.py and confirmation/**/*.py into parts/*.txt.

Each chunk holds at most MAX_LINES lines. Content is never altered: the
concatenation of a source file's chunks is byte-identical to the original,
as read from SOURCE_REF in git. Chunk names encode the source path, e.g.
main.py -> main_part01.txt, zf_v6/pda.py -> zf_v6_pda_part01.txt,
confirmation/agents/supervisor.py -> confirmation_agents_supervisor_part01.txt.

parts/INDEX.txt lists the raw GitHub URL of every chunk (branch ref, since
the chunk files only exist from the commit that adds them).

Usage:
    python3 parts/split_parts.py
Env overrides:
    PARTS_SOURCE_REF  git ref to read sources from
                      (default: origin/claude/wizardly-keller-kal05c)
    PARTS_BRANCH      branch name used in raw URLs
                      (default: arena/e37a44ff-live-data-for-gemini-mcp)
"""
import os
import subprocess
import sys
from pathlib import Path

MAX_LINES = 150
REPO = "sedijohn135-glitch/live-data-for-gemini-mcp"
SOURCE_REF = os.environ.get("PARTS_SOURCE_REF", "origin/claude/wizardly-keller-kal05c")
BRANCH = os.environ.get("PARTS_BRANCH", "arena/e37a44ff-live-data-for-gemini-mcp")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "parts"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/parts"


def git_show(ref: str, path: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"{ref}:{path}"], cwd=ROOT, check=True,
        stdout=subprocess.PIPE,
    ).stdout


def source_files(ref: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref], cwd=ROOT, check=True,
        stdout=subprocess.PIPE, text=True,
    ).stdout.splitlines()
    return sorted(
        p for p in out
        if p == "main.py" or p.startswith("zf_v6/") and p.endswith(".py")
        or p.startswith("confirmation/") and p.endswith(".py")
    )


def chunk_name(rel_path: str, index: int) -> str:
    stem = rel_path[: -len(".py")].replace("/", "_")
    return f"{stem}_part{index:02d}.txt"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*_part*.txt"):
        old.unlink()

    urls: list[str] = []
    total_chunks = 0
    for rel in source_files(SOURCE_REF):
        data = git_show(SOURCE_REF, rel)
        lines = data.splitlines(keepends=True)
        chunks = [lines[i:i + MAX_LINES] for i in range(0, len(lines), MAX_LINES)] or [[]]
        rebuilt = b""
        for n, chunk in enumerate(chunks, 1):
            assert len(chunk) <= MAX_LINES, (rel, n, len(chunk))
            blob = b"".join(chunk)
            rebuilt += blob
            name = chunk_name(rel, n)
            (OUT / name).write_bytes(blob)
            urls.append(f"{RAW_BASE}/{name}")
            total_chunks += 1
        assert rebuilt == data, f"content mismatch for {rel}"
        print(f"{rel}: {len(lines)} lines -> {len(chunks)} chunks")

    (OUT / "INDEX.txt").write_text("\n".join(urls) + "\n", encoding="utf-8")
    print(f"TOTAL: {total_chunks} chunks, INDEX.txt with {len(urls)} raw links")
    return 0


if __name__ == "__main__":
    sys.exit(main())
