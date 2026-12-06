# ctxpack

Bundle a codebase directory into a single Markdown file you can paste into
an LLM: a file tree, the full contents of every text file, and a rough token
estimate (characters / 4). Python 3, standard library only — no install, no
pip, no dependencies.

## Run

```bash
python3 ctxpack.py <directory> --output bundle.md
```

With no `--output`, the bundle goes to stdout.

## Examples

Bundle a project and save it:

```bash
python3 ctxpack.py ~/my-project --output my-project.md
```

Only Python and Markdown files, and skip anything over 50 KiB:

```bash
python3 ctxpack.py ~/my-project --include '*.py,*.md' --max-size 50k -o bundle.md
```

Bundle everything, including files listed in `.gitignore`, and exclude tests:

```bash
python3 ctxpack.py ~/my-project --no-gitignore --exclude 'test_*.py,tests/*' -o bundle.md
```

## Options

| Flag | What it does |
| --- | --- |
| `target` | Directory to bundle (positional, required) |
| `--output`, `-o FILE` | Write the bundle to FILE instead of stdout |
| `--include GLOB` | Only include files matching the glob (repeatable, comma-separated) |
| `--exclude GLOB` | Exclude files matching the glob (repeatable, comma-separated) |
| `--max-size BYTES` | Skip files larger than this — `1024`, `100k`, `2m` (default `100k`) |
| `--no-gitignore` | Ignore `.gitignore` files (they are respected by default) |
| `--help` | Show usage |

## Behavior

- `.git`, `__pycache__`, `.venv`, `venv`, and `node_modules` are always skipped.
- `.gitignore` files are respected (root and nested), including `!` negations and directory-only patterns.
- Binary files (null byte, or not valid UTF-8) are skipped, not mangled.
- Files over `--max-size` are listed under "Skipped files" with the reason.
- Globs match the path relative to the target directory, its basename,
  or any trailing portion of the path (so `--exclude '*.log'` and
  `--exclude 'sub/*'` both work at any depth).
