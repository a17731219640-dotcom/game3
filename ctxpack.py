#!/usr/bin/env python3
"""ctxpack — bundle a codebase directory into a single Markdown file for LLMs.

Python 3 standard library only. No install needed:

    python3 ctxpack.py <dir> --output bundle.md

Walks <dir> recursively, respects .gitignore (unless --no-gitignore),
skips binary files and files over --max-size, and writes one Markdown
file with a file tree, the full contents of every text file, and a
rough token estimate (characters / 4).
"""

import argparse
import fnmatch
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.1.0"

DEFAULT_MAX_SIZE = 100 * 1024  # 100 KiB per file

# Extensions mapped to Markdown fence language hints.
LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "tsx", ".jsx": "jsx", ".json": "json", ".md": "markdown",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".ini": "ini",
    ".cfg": "ini", ".html": "html", ".css": "css", ".sh": "bash",
    ".rb": "ruby", ".go": "go", ".rs": "rust", ".java": "java",
    ".c": "c", ".cpp": "cpp", ".h": "c", ".cs": "csharp",
    ".lua": "lua", ".gd": "gdscript", ".tscn": "",
    ".godot": "ini", ".txt": "", ".xml": "xml", ".sql": "sql",
    ".swift": "swift", ".kt": "kotlin", ".php": "php", ".r": "r",
    ".pl": "perl", ".hs": "haskell", ".ex": "elixir", ".erl": "erlang",
}

# Directories never walked, whatever the flags say.
ALWAYS_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules"}


def parse_size(value):
    """Parse a byte size like '1024', '100k', '2m' into an int."""
    text = str(value).strip().lower()
    mult = 1
    if text.endswith("k"):
        mult, text = 1024, text[:-1]
    elif text.endswith("m"):
        mult, text = 1024 * 1024, text[:-1]
    elif text.endswith("b"):
        text = text[:-1]
    try:
        return int(text) * mult
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid size {value!r} (use e.g. 1024, 100k, 2m)")


def split_globs(values):
    """Flatten repeatable/comma-separated --include/--exclude values."""
    out = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


class Gitignore:
    """Minimal .gitignore matcher: comments, blank lines, negation (!),
    directory-only patterns (trailing /), anchored patterns (containing /),
    and ** / * / ? globs via fnmatch. Patterns apply relative to the
    directory holding the .gitignore file."""

    def __init__(self):
        # (base_dir_rel_posix, pattern, negated, dir_only)
        self.rules = []

    def add_file(self, gitignore_path, base_rel):
        try:
            text = gitignore_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        for raw in text.splitlines():
            line = raw.rstrip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            if negated:
                line = line[1:]
            dir_only = line.endswith("/")
            if dir_only:
                line = line.rstrip("/")
            if not line:
                continue
            anchored = "/" in line
            line = line.lstrip("/")
            self.rules.append((base_rel, line, negated, dir_only, anchored))

    def _match_one(self, base_rel, pattern, dir_only, anchored,
                   rel_posix, is_dir):
        if dir_only and not is_dir:
            return False
        if base_rel:
            if not (rel_posix == base_rel or
                    rel_posix.startswith(base_rel + "/")):
                return False
            rel = rel_posix[len(base_rel) + 1:]
        else:
            rel = rel_posix
        if anchored:
            return fnmatch.fnmatchcase(rel, pattern)
        # Unanchored: match the pattern against any trailing run of
        # path segments (so "build" matches "a/build" and "*.log" matches
        # "a/b/c.log").
        parts = rel.split("/")
        for start in range(len(parts)):
            if fnmatch.fnmatchcase("/".join(parts[start:]), pattern):
                return True
        return False

    def is_ignored(self, rel_posix, is_dir):
        ignored = False
        for base_rel, pattern, negated, dir_only, anchored in self.rules:
            if self._match_one(base_rel, pattern, dir_only, anchored,
                              rel_posix, is_dir):
                ignored = not negated
        return ignored


def load_gitignores(root):
    """Collect .gitignore files under root (root first, then nested)."""
    gi = Gitignore()
    root_file = root / ".gitignore"
    if root_file.is_file():
        gi.add_file(root_file, "")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in ALWAYS_SKIP_DIRS)
        if ".gitignore" in filenames and Path(dirpath) != root:
            rel = Path(dirpath).relative_to(root).as_posix()
            gi.add_file(Path(dirpath) / ".gitignore", rel)
    return gi


def glob_match(patterns, rel_posix):
    """True if any pattern matches the relative path, its basename, or
    any trailing portion of the path (so '*.log' and 'sub/*' both work
    at any depth)."""
    parts = rel_posix.split("/")
    candidates = [rel_posix, parts[-1]]
    candidates += ["/".join(parts[i:]) for i in range(1, len(parts))]
    return any(fnmatch.fnmatchcase(c, p)
               for p in patterns for c in candidates)


def is_probably_binary(path):
    """Null byte in the first 8 KiB, or undecodable as UTF-8 -> binary."""
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(8192)
    except OSError:
        return True
    if b"\x00" in chunk:
        return True
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def collect(root, include, exclude, max_size, use_gitignore):
    """Walk root. Returns (files, skipped) where files is a list of
    (relative Path, size) and skipped is a list of (rel, reason)."""
    gi = load_gitignores(root) if use_gitignore else None
    files, skipped = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirpath = Path(dirpath)
        rel_dir = dirpath.relative_to(root)
        # Prune directories: always-skip, gitignored, or excluded.
        kept = []
        for d in sorted(dirnames):
            rel = (rel_dir / d).as_posix() if str(rel_dir) != "." else d
            if d in ALWAYS_SKIP_DIRS:
                continue
            if gi and gi.is_ignored(rel, is_dir=True):
                skipped.append((rel + "/", "gitignored"))
                continue
            if exclude and glob_match(exclude, rel):
                skipped.append((rel + "/", "excluded"))
                continue
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            rel = (rel_dir / name).as_posix() if str(rel_dir) != "." else name
            if name == ".gitignore":
                continue
            if gi and gi.is_ignored(rel, is_dir=False):
                skipped.append((rel, "gitignored"))
                continue
            if include and not glob_match(include, rel):
                skipped.append((rel, "not included"))
                continue
            if exclude and glob_match(exclude, rel):
                skipped.append((rel, "excluded"))
                continue
            path = dirpath / name
            try:
                size = path.stat().st_size
            except OSError as exc:
                skipped.append((rel, f"unreadable ({exc})"))
                continue
            if size > max_size:
                skipped.append((rel, f"over --max-size ({size} bytes)"))
                continue
            if is_probably_binary(path):
                skipped.append((rel, "binary"))
                continue
            files.append((Path(rel), size))
    return files, skipped


def render_tree(paths):
    """Render an ASCII file tree from a list of relative Paths."""
    tree = {}
    for p in paths:
        node = tree
        for part in p.parts:
            node = node.setdefault(part, {})
    lines = []
    def walk(node, prefix):
        items = sorted(node.items(),
                       key=lambda kv: (len(kv[1]) > 0, kv[0].lower()))
        for i, (name, children) in enumerate(items):
            last = i == len(items) - 1
            branch = "└── " if last else "├── "
            lines.append(f"{prefix}{branch}{name}")
            if children:
                walk(children, prefix + ("    " if last else "│   "))
    walk(tree, "")
    return "\n".join(lines)


def build_markdown(root, files, skipped, total_chars):
    """Assemble the bundle document."""
    root = root.resolve()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    est_tokens = total_chars // 4
    lines = [
        f"# ctxpack bundle: {root.name}",
        "",
        f"- Source: `{root}`",
        f"- Generated: {now} (ctxpack {VERSION})",
        f"- Files included: {len(files)}",
        f"- Files skipped: {len(skipped)}",
        f"- Estimated tokens: ~{est_tokens:,} (rough: chars / 4)",
        "",
        "## File tree",
        "",
        "```",
        render_tree([p for p, _ in files]) or "(empty)",
        "```",
        "",
        "## Files",
        "",
    ]
    for rel, _size in files:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            lines += [f"### `{rel.as_posix()}`", "",
                      f"_unreadable: {exc}_", ""]
            continue
        lang = LANG_BY_EXT.get(rel.suffix.lower(), "")
        lines += [f"### `{rel.as_posix()}`", "",
                  f"```{lang}", text.rstrip("\n"), "```", ""]
    if skipped:
        lines += ["## Skipped files", ""]
        for rel, reason in skipped:
            lines.append(f"- `{rel}` — {reason}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ctxpack",
        description="Bundle a codebase directory into a single Markdown "
                    "file for LLMs (file tree + full text contents + "
                    "rough token estimate).")
    parser.add_argument("target", help="directory to bundle")
    parser.add_argument("--output", "-o", metavar="FILE",
                        help="write the bundle to FILE (default: stdout)")
    parser.add_argument("--include", action="append", metavar="GLOB",
                        help="only include files matching this glob "
                             "(repeatable, comma-separated)")
    parser.add_argument("--exclude", action="append", metavar="GLOB",
                        help="exclude files matching this glob "
                             "(repeatable, comma-separated)")
    parser.add_argument("--max-size", type=parse_size, default=DEFAULT_MAX_SIZE,
                        metavar="BYTES",
                        help="skip files larger than this "
                             "(e.g. 1024, 100k, 2m; default 100k)")
    parser.add_argument("--no-gitignore", action="store_true",
                        help="do not respect .gitignore files")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)

    root = Path(args.target)
    if not root.is_dir():
        print(f"ctxpack: {args.target!r} is not a directory", file=sys.stderr)
        return 2

    include = split_globs(args.include)
    exclude = split_globs(args.exclude)
    files, skipped = collect(root, include, exclude, args.max_size,
                             use_gitignore=not args.no_gitignore)

    total_chars = 0
    for rel, _ in files:
        try:
            total_chars += len((root / rel).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            pass
    doc = build_markdown(root, files, skipped, total_chars)

    if args.output:
        Path(args.output).write_text(doc, encoding="utf-8")
        print(f"ctxpack: wrote {len(files)} files "
              f"(~{total_chars // 4:,} tokens) to {args.output}",
              file=sys.stderr)
    else:
        sys.stdout.write(doc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
