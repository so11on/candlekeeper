"""Capture and route Drive Markdown notes from one synchronized inbox."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urlsplit
import uuid

import fcntl

FILENAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*[.]md")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]*")
THREAD = re.compile(r"t3-thread://[^\s()<>]+")
LIMIT = 256 * 1024


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic(path, contents):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_note(path):
    if path.is_symlink():
        raise ValueError("symbolic link")
    with path.open("rb") as handle:
        raw = handle.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("note exceeds size limit")
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("invalid frontmatter")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[a-z][a-z_]*", key) or key in fields:
            raise ValueError("invalid or duplicate field")
        fields[key] = value.strip().strip("\"'")
    kind = fields.get("type", fields.get("tipo"))
    if kind not in {"note", "entry", "entrada"} or fields.get("status") not in {"captured", "capturada"}:
        raise ValueError("expected a captured note")
    for name in ("description",):
        if not fields.get(name):
            raise ValueError(f"missing {name}")
    origin = fields.get("origin", fields.get("origem", ""))
    if not origin:
        raise ValueError("missing origin")
    updated = fields.get("updated", fields.get("atualizada", ""))
    date.fromisoformat(updated)
    project = fields.get("project", fields.get("projeto", ""))
    if project and not PROJECT.fullmatch(project):
        raise ValueError("invalid project slug")
    return {
        "description": fields["description"], "origin": origin, "updated": updated,
        "project_hint": project, "digest": hashlib.sha256(raw).hexdigest(),
    }, "\n".join(lines[end + 1:])


class Inbox:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.notes = self.root / "notes"
        if self.notes.is_symlink() or not self.notes.is_dir():
            raise ValueError("expected an inbox with a real notes/ directory")
        self.control = self.root / ".ck-state"
        if self.control.is_symlink():
            raise ValueError("invalid inbox state directory")
        self.control.mkdir(exist_ok=True, mode=0o700)
        self.registry = self.control / "registry.json"

    @contextmanager
    def locked(self):
        lock_fd = os.open(self.control / "lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.registry.is_symlink():
                raise ValueError("invalid registry path")
            state = json.loads(self.registry.read_text()) if self.registry.exists() else {"version": 1, "notes": {}}
            if state.get("version") != 1 or not isinstance(state.get("notes"), dict):
                raise ValueError("unsupported registry")
            yield state["notes"]

    def save(self, entries):
        atomic(self.registry, json.dumps({"version": 1, "notes": entries}, ensure_ascii=False, indent=2) + "\n")
        self.render(entries)

    def render(self, entries):
        def cell(value):
            return html.escape(str(value)).replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;").replace("\n", " ")
        reviewed = {"captured": 0, "suggested": 1, "routed": 2, "in_progress": 3, "closed": 4}
        header = "| ID | Summary | Source | Project | Status | Worked | Thread | Result |\n|---|---|---|---|---|---|---|---|\n"
        index = "# Note index\n\n" + header
        readme = "# Inbox\n\nSave Markdown notes in `notes/`. Generated from the Candlekeeper registry.\n\n"
        last = None
        for note_id, entry in sorted(entries.items(), key=lambda item: (reviewed[item[1]["status"]], item[0])):
            status = entry["status"]
            filename = next((name for name in entry["files"] if (self.notes / name).is_file()), entry["files"][0])
            source = f"[{cell(entry['origin'])}](notes/{quote(filename)})"
            thread = f"[T3]({entry['thread']})" if entry.get("thread") else ""
            result = cell(entry.get("result", ""))
            if entry.get("result_url"):
                result = f"[{result}]({entry['result_url']})"
            row = f"| {note_id} | {cell(entry['description'])} | {source} | {cell(entry.get('project') or entry['project_hint'])} | {status} | {cell(entry.get('worked_at', ''))} | {thread} | {result} |\n"
            index += row
            if status != last:
                readme += f"\n## {status}\n\n" + header
                last = status
            readme += row
        if not entries:
            readme += "Inbox is empty.\n"
        for name, contents in (("index.md", index), ("README.md", readme)):
            path = self.root / name
            if path.is_symlink():
                raise ValueError("invalid catalog path")
            if not path.exists() or path.read_text(encoding="utf-8") != contents:
                atomic(path, contents)

    def scan(self, entries):
        seen = {entry["digest"]: note_id for note_id, entry in entries.items()}
        paths = {name: note_id for note_id, entry in entries.items() for name in entry["files"]}
        number = max((int(note_id[2:]) for note_id in entries), default=0)
        created, invalid = [], []
        changed = False
        for path in sorted(self.notes.iterdir()):
            if not FILENAME.fullmatch(path.name):
                continue
            try:
                info, _ = read_note(path)
                if path.name in paths:
                    if entries[paths[path.name]]["digest"] != info["digest"]:
                        raise ValueError("captured source was edited")
                    continue
                if info["digest"] in seen:
                    entries[seen[info["digest"]]]["files"].append(path.name)
                else:
                    number += 1
                    note_id = f"N-{number:04d}"
                    entries[note_id] = {**info, "files": [path.name], "status": "captured", "captured_at": stamp()}
                    seen[info["digest"]] = note_id
                    created.append(note_id)
                changed = True
            except (ValueError, OSError) as exc:
                invalid.append({"file": path.name, "error": str(exc)})
        if changed or not self.registry.exists():
            self.save(entries)
        else:
            self.render(entries)
        ready = [note_id for note_id, entry in entries.items() if entry["status"] == "captured"]
        return {"created": created, "captured": ready, "invalid": invalid}

    def get(self, note_id, entries, include_body=False):
        entry = entries[note_id]
        result = {"id": note_id, **entry}
        if include_body:
            for name in entry["files"]:
                path = self.notes / name
                if not path.is_file():
                    continue
                try:
                    info, body = read_note(path)
                except (OSError, ValueError):
                    continue
                if info["digest"] == entry["digest"]:
                    return {**result, "source": str(path), "body": body}
            raise ValueError("the original note cannot be verified")
        return result

    def change(self, args, entries):
        entry = entries[args.id]
        action = args.action
        status = entry["status"]
        if action == "suggest":
            if status not in {"captured", "suggested"} or entry.get("dispatch"):
                raise ValueError("note can no longer be suggested")
            if args.project and not PROJECT.fullmatch(args.project):
                raise ValueError("invalid project slug")
            entry.update(status="suggested", project=args.project or "", suggestion=args.summary)
        elif action == "approve":
            if status not in {"suggested", "routed", "in_progress"}:
                raise ValueError("approval requires a suggested note")
            if not PROJECT.fullmatch(args.project):
                raise ValueError("invalid project slug")
            if entry.get("dispatch") and args.project != entry["project"]:
                raise ValueError("this note already has a dispatch for a different project")
            if not entry.get("dispatch"):
                entry.update(project=args.project, dispatch=f"ck-inbox-{uuid.uuid4()}")
        elif action == "route":
            if args.dispatch != entry.get("dispatch") or not THREAD.fullmatch(args.thread):
                raise ValueError("route requires the approved dispatch and a T3 link")
            if entry.get("thread") == args.thread:
                return self.get(args.id, entries)
            if status != "suggested" or entry.get("thread"):
                raise ValueError("note has already been routed")
            entry.update(status="routed", thread=args.thread, routed_at=stamp())
        elif action == "start":
            if status not in {"routed", "in_progress"}:
                raise ValueError("work can start after routing")
            entry["status"] = "in_progress"
            entry.setdefault("worked_at", stamp())
        elif action == "close":
            if not args.result.strip():
                raise ValueError("a closing result or reason is required")
            if status == "suggested" and entry.get("dispatch"):
                raise ValueError("resolve the approved dispatch before closing")
            if args.result_url:
                url = urlsplit(args.result_url)
                if not url.netloc or url.scheme not in {"https", "t3-thread"} or re.search(r"[\s()<>]", args.result_url):
                    raise ValueError("expected an HTTPS or T3 result link")
            if status == "closed":
                if args.result != entry["result"] or args.result_url != entry.get("result_url"):
                    raise ValueError("note has already closed with a different result")
                return self.get(args.id, entries)
            entry.update(status="closed", result=args.result, result_url=args.result_url, closed_at=stamp())
        self.save(entries)
        return self.get(args.id, entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="inbox directory")
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("scan", "list"):
        subs.add_parser(action)
    for action in ("get", "suggest", "approve", "route", "start", "close"):
        sub = subs.add_parser(action)
        sub.add_argument("id")
        if action == "get":
            sub.add_argument("--body", action="store_true")
        if action in ("suggest", "approve"):
            sub.add_argument("--project", required=action == "approve")
        if action == "suggest":
            sub.add_argument("--summary", required=True)
        if action == "route":
            sub.add_argument("--thread", required=True)
            sub.add_argument("--dispatch", required=True)
        if action == "close":
            sub.add_argument("--result", required=True)
            sub.add_argument("--result-url")
    args = parser.parse_args()
    try:
        inbox = Inbox(args.root)
        with inbox.locked() as entries:
            if args.action == "scan":
                result = inbox.scan(entries)
            elif args.action == "list":
                result = [inbox.get(note_id, entries) for note_id in entries]
            elif args.action == "get":
                result = inbox.get(args.id, entries, args.body)
            else:
                result = inbox.change(args, entries)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f"inbox: {exc}\n")


if __name__ == "__main__":
    main()
