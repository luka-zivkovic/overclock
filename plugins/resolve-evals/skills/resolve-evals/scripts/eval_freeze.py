#!/usr/bin/env python3
"""SHA-256 freeze lock for eval, grader, rubric, and dataset files.

Prevents silent or accidental edits to evaluation files while resolving failing
evals. Every locked file must be a regular, single-link, non-symlink file inside
the authorized project root.

Subcommands:

  lock   --root DIR --lock FILE --paths PATH [PATH ...]
         Snapshot SHA-256 digests of the listed files or directories into FILE.
         Refuses to overwrite an existing lock file unless --force is passed.

  verify --root DIR --lock FILE
         Check every locked file and watched directory against the recorded
         snapshot. Exit 0 when clean, exit 2 when any frozen path drifted,
         was deleted, was added inside a locked directory, or remains unlocked.

  unlock --root DIR --lock FILE --paths PATH [PATH ...] --reason TEXT
         Record an explicit, user-approved unlock for named locked paths with
         a non-empty reason. Does not modify the target files.

  relock --root DIR --lock FILE --paths PATH [PATH ...]
         Re-snapshot current SHA-256 digests for previously unlocked paths and
         mark them locked again, preserving the unlock audit entry.

  status --root DIR --lock FILE
         Report current lock state, approved unlocks, and any pending drift.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import NoReturn

SCHEMA = "resolve-evals-freeze/v1"
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"}
MAX_FILES = 5000
MAX_FILE_BYTES = 50 * 1024 * 1024


def fail(message: str, code: int = 1) -> NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def authorized_root(raw: str) -> tuple[Path, Path]:
    """Return (resolved_root, lexical_root) for the authorized project root."""
    candidate = Path(os.path.expanduser(raw))
    if candidate.is_symlink():
        fail(f"project root cannot be a symlink: {raw}")
    lexical = Path(os.path.abspath(str(candidate)))
    resolved = candidate.resolve(strict=True)
    if not resolved.is_dir():
        fail(f"project root is not a directory: {raw}")
    return resolved, lexical


def ensure_no_symlink_components(root: Path, rel: Path, *, allow_missing_leaf: bool = False) -> Path:
    """Resolve rel beneath root while rejecting any symlink component or escape."""
    if rel.is_absolute():
        fail(f"path must be relative to project root or inside it: {rel}")
    parts = rel.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        fail(f"unsafe relative path: {rel}")
    current = root
    for index, part in enumerate(parts):
        current = current / part
        is_last = index == len(parts) - 1
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if is_last and allow_missing_leaf:
                return current
            fail(f"path does not exist: {rel.as_posix()}")
        if stat.S_ISLNK(info.st_mode):
            fail(f"refusing symlinked path component: {current.relative_to(root).as_posix()}")
        if not is_last and not stat.S_ISDIR(info.st_mode):
            fail(f"non-directory parent component: {current.relative_to(root).as_posix()}")
    return current


def normalize_under_root(
    root: Path,
    raw: str,
    *,
    lexical_root: Path | None = None,
    allow_missing_leaf: bool = False,
) -> tuple[str, Path]:
    """Normalize a user-supplied path (relative or absolute) to a confined root-relative path."""
    candidate = Path(os.path.expanduser(raw))
    if candidate.is_absolute():
        # Accept absolute paths spelled against either resolved root or lexical root
        # (e.g., /var/folders vs /private/var/folders on macOS) without following symlinks inside root.
        abs_text = os.path.normpath(str(candidate))
        rel: Path | None = None
        for base in [root, *([lexical_root] if lexical_root is not None and lexical_root != root else [])]:
            base_text = str(base)
            if abs_text == base_text:
                fail("path cannot be the project root itself")
            prefix = base_text.rstrip(os.sep) + os.sep
            if abs_text.startswith(prefix):
                rel = Path(abs_text[len(prefix):])
                break
        if rel is None:
            fail(f"path escapes project root: {raw}")
    else:
        rel_text = os.path.normpath(raw)
        if rel_text in {".", ""}:
            fail("path cannot be the project root itself")
        rel = Path(rel_text)
    full = ensure_no_symlink_components(root, rel, allow_missing_leaf=allow_missing_leaf)
    return rel.as_posix(), full


def sha256_regular_file(root: Path, rel_str: str) -> tuple[str, int]:
    """Hash one regular, single-link, non-symlink file beneath root."""
    full = ensure_no_symlink_components(root, Path(rel_str))
    info = os.lstat(full)
    if stat.S_ISLNK(info.st_mode):
        fail(f"refusing symlink: {rel_str}")
    if not stat.S_ISREG(info.st_mode):
        fail(f"refusing non-regular file: {rel_str}")
    if info.st_nlink > 1:
        fail(f"refusing hard-linked file: {rel_str}")
    if info.st_size > MAX_FILE_BYTES:
        fail(f"file exceeds {MAX_FILE_BYTES} byte limit: {rel_str}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(full, flags)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            fail(f"file changed while opening: {rel_str}")
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink > 1:
            fail(f"refusing unsafe file: {rel_str}")
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                fail(f"file grew past {MAX_FILE_BYTES} byte limit while reading: {rel_str}")
        return digest.hexdigest(), total
    finally:
        os.close(fd)


def expand_directory(root: Path, rel_dir: str, lock_rel: str | None) -> list[str]:
    """Collect regular files inside rel_dir without following symlinks."""
    full_dir = ensure_no_symlink_components(root, Path(rel_dir))
    info = os.lstat(full_dir)
    if not stat.S_ISDIR(info.st_mode):
        fail(f"expected directory: {rel_dir}")
    collected: list[str] = []
    for dirpath, dirnames, filenames in os.walk(full_dir, followlinks=False):
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            if name in SKIP_DIRS:
                continue
            child = Path(dirpath) / name
            if child.is_symlink():
                fail(f"refusing symlink inside locked directory: {child.relative_to(root).as_posix()}")
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            child = Path(dirpath) / name
            rel_child = child.relative_to(root).as_posix()
            if lock_rel is not None and rel_child == lock_rel:
                continue
            cinfo = os.lstat(child)
            if stat.S_ISLNK(cinfo.st_mode):
                fail(f"refusing symlink inside locked directory: {rel_child}")
            if not stat.S_ISREG(cinfo.st_mode):
                fail(f"refusing non-regular file inside locked directory: {rel_child}")
            collected.append(rel_child)
            if len(collected) > MAX_FILES:
                fail(f"locked path exceeds {MAX_FILES} files limit")
    return sorted(collected)


def atomic_write_json(root: Path, lock_rel: str, payload: dict) -> None:
    lock_path = ensure_no_symlink_components(root, Path(lock_rel), allow_missing_leaf=True)
    parent = lock_path.parent
    if not parent.is_dir():
        fail(f"lock parent directory does not exist: {parent.relative_to(root).as_posix()}")
    if lock_path.exists():
        info = os.lstat(lock_path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            fail(f"refusing unsafe existing lock path: {lock_rel}")
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp_name = f".{lock_path.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    tmp_path = parent / tmp_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o600)
    try:
        view = memoryview(data)
        written = 0
        while written < len(data):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except Exception:
        os.close(fd)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp_path, lock_path)


def read_lock(root: Path, lock_rel: str) -> dict:
    full = ensure_no_symlink_components(root, Path(lock_rel))
    info = os.lstat(full)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        fail(f"refusing unsafe lock file: {lock_rel}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(full, flags)
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks).decode("utf-8")
    finally:
        os.close(fd)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(f"malformed lock file {lock_rel}: {exc}")
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        fail(f"unsupported lock schema in {lock_rel}")
    if not isinstance(data.get("files"), dict) or not isinstance(data.get("directories"), list):
        fail(f"corrupted lock structure in {lock_rel}")
    return data


def collect_target_files(
    root: Path, lexical_root: Path, raw_paths: list[str], lock_rel: str
) -> tuple[list[str], list[str]]:
    files: set[str] = set()
    dirs: set[str] = set()
    for raw in raw_paths:
        rel_str, full = normalize_under_root(root, raw, lexical_root=lexical_root)
        if rel_str == lock_rel:
            fail("lock file itself cannot be in --paths")
        info = os.lstat(full)
        if stat.S_ISDIR(info.st_mode):
            dirs.add(rel_str)
            for child in expand_directory(root, rel_str, lock_rel):
                files.add(child)
        elif stat.S_ISREG(info.st_mode):
            files.add(rel_str)
        else:
            fail(f"refusing unsupported path type: {rel_str}")
        if len(files) > MAX_FILES:
            fail(f"locked file count exceeds {MAX_FILES} limit")
    if not files and not dirs:
        fail("no eval files found in --paths")
    return sorted(files), sorted(dirs)


def inspect_state(root: Path, data: dict, lock_rel: str) -> dict:
    """Compare live filesystem against lock snapshot."""
    locked_files: dict[str, dict] = data["files"]
    directories: list[str] = data["directories"]
    unlocked: dict[str, dict] = data.get("unlocked", {})

    modified: list[dict] = []
    missing: list[str] = []
    unsafe: list[dict] = []
    added: list[str] = []
    still_unlocked: list[dict] = []

    for rel_str, entry in sorted(locked_files.items()):
        if rel_str in unlocked:
            still_unlocked.append({"path": rel_str, **unlocked[rel_str]})
            continue
        full = root / Path(rel_str)
        try:
            # Verify no symlink component anywhere along rel_str.
            ensure_no_symlink_components(root, Path(rel_str))
            digest, size = sha256_regular_file(root, rel_str)
        except SystemExit:
            if not full.exists() and not full.is_symlink():
                missing.append(rel_str)
            else:
                unsafe.append({"path": rel_str, "reason": "symlink, non-regular, or unreadable"})
            continue
        if digest != entry["sha256"]:
            modified.append(
                {
                    "path": rel_str,
                    "expected_sha256": entry["sha256"],
                    "actual_sha256": digest,
                    "expected_bytes": entry["bytes"],
                    "actual_bytes": size,
                }
            )

    for rel_dir in directories:
        full_dir = root / Path(rel_dir)
        if not full_dir.exists() and not full_dir.is_symlink():
            missing.append(rel_dir)
            continue
        try:
            current_files = expand_directory(root, rel_dir, lock_rel)
        except SystemExit:
            unsafe.append({"path": rel_dir, "reason": "directory contains symlink or unsafe entry"})
            continue
        for child in current_files:
            if child not in locked_files and child not in unlocked:
                added.append(child)

    clean = not (modified or missing or unsafe or added or still_unlocked)
    return {
        "ok": clean,
        "locked_count": len(locked_files),
        "directories": directories,
        "modified": modified,
        "missing": sorted(set(missing)),
        "added": sorted(set(added)),
        "unsafe": unsafe,
        "still_unlocked": still_unlocked,
        "unlock_history": data.get("unlock_history", []),
    }


def cmd_lock(args: argparse.Namespace) -> int:
    root, lexical_root = authorized_root(args.root)
    lock_rel, lock_full = normalize_under_root(
        root, args.lock, lexical_root=lexical_root, allow_missing_leaf=True
    )
    if lock_full.exists() and not args.force:
        fail(f"lock file already exists ({lock_rel}); pass --force to replace it")
    file_rels, dir_rels = collect_target_files(root, lexical_root, args.paths, lock_rel)
    records: dict[str, dict] = {}
    for rel_str in file_rels:
        digest, size = sha256_regular_file(root, rel_str)
        records[rel_str] = {"sha256": digest, "bytes": size}
    payload = {
        "schema": SCHEMA,
        "created_at": now_iso(),
        "directories": dir_rels,
        "files": records,
        "unlocked": {},
        "unlock_history": [],
    }
    atomic_write_json(root, lock_rel, payload)
    print(
        json.dumps(
            {
                "ok": True,
                "action": "lock",
                "lock": lock_rel,
                "locked_files": len(records),
                "directories": dir_rels,
            },
            indent=2,
        )
    )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    root, lexical_root = authorized_root(args.root)
    lock_rel, _ = normalize_under_root(root, args.lock, lexical_root=lexical_root)
    data = read_lock(root, lock_rel)
    report = inspect_state(root, data, lock_rel)
    report["action"] = "verify"
    report["lock"] = lock_rel
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 2


def cmd_status(args: argparse.Namespace) -> int:
    root, lexical_root = authorized_root(args.root)
    lock_rel, _ = normalize_under_root(root, args.lock, lexical_root=lexical_root)
    data = read_lock(root, lock_rel)
    report = inspect_state(root, data, lock_rel)
    report["action"] = "status"
    report["lock"] = lock_rel
    print(json.dumps(report, indent=2))
    return 0


def resolve_locked_selection(
    root: Path, lexical_root: Path, data: dict, raw_paths: list[str]
) -> list[str]:
    selected: set[str] = set()
    locked_files = data["files"]
    locked_dirs = set(data["directories"])
    for raw in raw_paths:
        rel_str, _ = normalize_under_root(
            root, raw, lexical_root=lexical_root, allow_missing_leaf=True
        )
        if rel_str in locked_files:
            selected.add(rel_str)
        elif rel_str in locked_dirs:
            prefix = rel_str + "/"
            matches = [path for path in locked_files if path.startswith(prefix)]
            if not matches:
                fail(f"locked directory has no tracked files: {rel_str}")
            selected.update(matches)
        else:
            fail(f"path is not in the freeze lock: {rel_str}")
    return sorted(selected)


def cmd_unlock(args: argparse.Namespace) -> int:
    reason = args.reason.strip()
    if len(reason) < 8:
        fail("--reason must briefly state the user-approved justification (at least 8 characters)")
    root, lexical_root = authorized_root(args.root)
    lock_rel, _ = normalize_under_root(root, args.lock, lexical_root=lexical_root)
    data = read_lock(root, lock_rel)
    targets = resolve_locked_selection(root, lexical_root, data, args.paths)
    unlocked = data.setdefault("unlocked", {})
    history = data.setdefault("unlock_history", [])
    timestamp = now_iso()
    for rel_str in targets:
        prior = data["files"][rel_str]["sha256"]
        entry = {
            "unlocked_at": timestamp,
            "reason": reason,
            "prior_sha256": prior,
        }
        unlocked[rel_str] = entry
        history.append({"path": rel_str, **entry, "relocked_at": None, "new_sha256": None})
    atomic_write_json(root, lock_rel, data)
    print(
        json.dumps(
            {
                "ok": True,
                "action": "unlock",
                "lock": lock_rel,
                "unlocked_paths": targets,
                "reason": reason,
            },
            indent=2,
        )
    )
    return 0


def cmd_relock(args: argparse.Namespace) -> int:
    root, lexical_root = authorized_root(args.root)
    lock_rel, _ = normalize_under_root(root, args.lock, lexical_root=lexical_root)
    data = read_lock(root, lock_rel)
    unlocked = data.get("unlocked", {})
    if args.paths:
        targets = resolve_locked_selection(root, lexical_root, data, args.paths)
    else:
        targets = sorted(unlocked)
    if not targets:
        fail("no unlocked paths to relock")
    history = data.setdefault("unlock_history", [])
    timestamp = now_iso()
    updated: list[dict] = []
    for rel_str in targets:
        if rel_str not in unlocked:
            fail(f"path is not currently unlocked: {rel_str}")
        digest, size = sha256_regular_file(root, rel_str)
        prior = data["files"][rel_str]["sha256"]
        data["files"][rel_str] = {"sha256": digest, "bytes": size}
        del unlocked[rel_str]
        for item in reversed(history):
            if item.get("path") == rel_str and item.get("relocked_at") is None:
                item["relocked_at"] = timestamp
                item["new_sha256"] = digest
                break
        updated.append(
            {
                "path": rel_str,
                "prior_sha256": prior,
                "new_sha256": digest,
                "changed": prior != digest,
            }
        )
    atomic_write_json(root, lock_rel, data)
    print(
        json.dumps(
            {
                "ok": True,
                "action": "relock",
                "lock": lock_rel,
                "relocked": updated,
            },
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Freeze and verify eval files with SHA-256 digests.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_lock = sub.add_parser("lock", help="Freeze eval files or directories.")
    p_lock.add_argument("--root", required=True, help="Authorized project root directory.")
    p_lock.add_argument("--lock", required=True, help="Lock JSON path inside --root.")
    p_lock.add_argument("--paths", nargs="+", required=True, help="Eval files or directories to freeze.")
    p_lock.add_argument("--force", action="store_true", help="Overwrite an existing lock file.")
    p_lock.set_defaults(func=cmd_lock)

    p_verify = sub.add_parser("verify", help="Verify frozen eval paths are unchanged (exit 2 on drift).")
    p_verify.add_argument("--root", required=True)
    p_verify.add_argument("--lock", required=True)
    p_verify.set_defaults(func=cmd_verify)

    p_status = sub.add_parser("status", help="Inspect freeze lock state without failing on drift.")
    p_status.add_argument("--root", required=True)
    p_status.add_argument("--lock", required=True)
    p_status.set_defaults(func=cmd_status)

    p_unlock = sub.add_parser("unlock", help="Unlock specific eval path(s) after explicit user approval.")
    p_unlock.add_argument("--root", required=True)
    p_unlock.add_argument("--lock", required=True)
    p_unlock.add_argument("--paths", nargs="+", required=True)
    p_unlock.add_argument("--reason", required=True, help="Recorded user-approved reason for the eval edit.")
    p_unlock.set_defaults(func=cmd_unlock)

    p_relock = sub.add_parser("relock", help="Re-snapshot unlocked eval path(s) after approved edits.")
    p_relock.add_argument("--root", required=True)
    p_relock.add_argument("--lock", required=True)
    p_relock.add_argument("--paths", nargs="*", default=[], help="Specific paths to relock (default: all unlocked).")
    p_relock.set_defaults(func=cmd_relock)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
