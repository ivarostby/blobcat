# blobcat

Stream Azure Blob Storage files to stdout. Grep your data lake.

<img src="logo-bobcat.jpg" width="200" />


```bash
blobcat -a mystorageaccount -c lake -p "events/2025/12/18/" | grep "error"
```

## Why?

You have thousands of files in Azure Data Lake. You need to find something. Now you can grep it.

## Install

```bash
# Clone and make executable
git clone https://github.com/ivarostby/blobcat.git
chmod +x blobcat/blobcat

# Optional: add to PATH
sudo ln -s "$PWD/blobcat/blobcat" /usr/local/bin/blobcat
```

Both backends use your Azure CLI login. Install the Azure CLI and run `az login`.

### Optional Python backend

By default, blobcat uses Python when available. The Python backend reuses one Azure SDK client across downloads. To enable it in a fresh clone, run these commands from the repository directory.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

No activation is needed. The launcher looks for `.venv/bin/python` beside the script, then uses `python3` on your PATH if there is no local interpreter. If Python, the backend file, or its packages are missing, automatic mode uses Bash and the Azure CLI. You can also copy the `blobcat` shell script on its own.

```bash
# Require the SDK and report missing dependencies
blobcat -a mystorageaccount -c lake -p events/ --backend python

# Use only the Azure CLI for this command
blobcat -a mystorageaccount -c lake -p events/ --backend bash

# Set a preference for future commands in this shell
export BLOBCAT_BACKEND=bash
```

`--backend` overrides `BLOBCAT_BACKEND`. Set either to `auto` to restore automatic selection. Authentication and download failures stop the command so a retry cannot duplicate output. The Python backend targets public Azure storage endpoints. Use Bash for other Azure clouds.

## Usage

```bash
# Stream all files in a folder
blobcat -a <account> -c <container> -p <path>

# Limit to first 10 files (recommended for large folders)
blobcat -a <account> -c <container> -p <path> -n 10

# Grep for something
blobcat -a <account> -c <container> -p <path> | grep "needle"

# Show progress even when grep has no matches
blobcat -a <account> -c <container> -p <path> --debug | grep "needle"

# Find which file contains an error
blobcat -a <account> -c <container> -p <path> | grep "ERROR"
# Output: 2025-12-18_abc123.json:{"level":"ERROR","message":"..."}

# Skip cache, always download fresh
blobcat -a <account> -c <container> -p <path> --no-cache
```

## Options

| Flag | Long | Description |
|------|------|-------------|
| `-a` | `--account` | Storage account name |
| `-c` | `--container` | Container name |
| `-p` | `--path` | Folder path |
| `-n` | `--max` | Max files to stream |
| `-j` | `--jobs` | Parallel download workers (default: 8) |
| | `--backend` | `auto` (default), `python`, or `bash` |
| `-d` | `--debug` | Show elapsed time, backend, listing and cache progress on stderr |
| | `--no-cache` | Bypass local cache |
| | `--cache-info` | Show cache statistics |
| | `--cache-clean` | Remove all cached files |
| `-h` | `--help` | Show help |

## How it works

Blobcat lists blobs matching the path prefix. It skips Azure Data Lake directory markers before counting files toward `-n`. Use a trailing slash to restrict a prefix like `events/12/` to that folder and its descendants.

The Python backend reads pages on demand. Both backends write complete lines in listing order, prefixed with the filename. A final count and the backend used go to stderr. Only file content with prefixes goes to stdout.

### Following a long search

Use `--debug` to see which backend is running and how many files it has streamed. The `cached` and `downloaded` counts describe files already streamed. Directory markers appear separately as `skipped_dirs`.

```text
[blobcat +5.0s] listing streamed=4992 cached=4000 downloaded=992 skipped_dirs=1
```

Python reports every five seconds, including while waiting for Azure or writing output. A status line may include the current blob name. Bash reports listing requests and updates the counts about every five seconds as files finish. To save the diagnostics separately, place `2>blobcat.log` before the pipe to `grep`.

## Caching

Downloaded files are cached locally in `~/.cache/blobcat/` to speed up repeated queries.

```bash
# View cache statistics
blobcat --cache-info

# Clear the cache
blobcat --cache-clean

# Use custom cache directory
export BLOBCAT_CACHE_DIR=/tmp/blobcat-cache
```

Both backends share the same cache. Files stay cached until you run `--cache-clean`. If a blob changes under the same name, use `--no-cache` to read the current version without updating the cache.

If a blob's cache path conflicts with an existing file or directory, blobcat streams that blob using a temporary file and leaves the existing cache entry alone.

## Parallel Downloads

Blobcat downloads small files (under 100 KiB) in parallel with up to 8 workers by default. Use `-j` to change the worker count.

```bash
# Use 16 parallel workers
blobcat -a <account> -c <container> -p <path> -j 16
```

Large files are downloaded sequentially to avoid memory pressure.

## Environment Variables

| Variable | Description |
|----------|-------------|
| `BLOBCAT_BACKEND` | Default backend (`auto`, `python`, or `bash`) |
| `BLOBCAT_CACHE_DIR` | Override default cache directory (`~/.cache/blobcat`) |

## Tests

Run `./test_blobcat.sh` and `python3 test_backends.py`. Both suites use local fixtures and run without Azure credentials or SDK packages.

## License

MIT
