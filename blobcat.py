"""Optional Azure SDK backend. The blobcat shell entry point validates the arguments."""

import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

try:
    from azure.core.exceptions import AzureError
    from azure.identity import AzureCliCredential
    from azure.storage.blob import ContainerClient
except ImportError:
    # Reserved for dependency detection, before any Azure requests or output.
    sys.exit(78)


def batches(blobs, jobs):
    """Bound outstanding downloads and process large blobs individually."""
    batch = []
    for blob in blobs:
        if blob.size >= 102400:
            if batch:
                yield batch
                batch = []
            yield [blob]
        else:
            batch.append(blob)
            if len(batch) == jobs:
                yield batch
                batch = []
    if batch:
        yield batch


def fetch(container, name, cache, scratch):
    # Avoid mapping distinct blob names to the same local file.
    path = None
    if cache and all(part not in ("", ".", "..") for part in name.split("/")):
        path = cache / name
        if path.is_file():
            return path
        path.parent.mkdir(parents=True, exist_ok=True)

    # Publish complete downloads atomically, even for concurrent invocations.
    tmp = NamedTemporaryFile(dir=path.parent if path else scratch, delete=False)
    partial = Path(tmp.name)
    try:
        with tmp:
            container.download_blob(name).readinto(tmp)
        if path:
            partial.replace(path)
            return path
        return partial
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def stream(container, prefix, limit, jobs, cache):
    listing = container.list_blobs(name_starts_with=prefix, results_per_page=min(limit or 5000, 5000))
    count = 0
    out = sys.stdout.buffer
    with TemporaryDirectory() as scratch, ThreadPoolExecutor(max_workers=jobs) as workers:
        for batch in batches(islice(listing, limit), jobs):
            pending = [workers.submit(fetch, container, blob.name, cache, scratch) for blob in batch]
            for blob, future in zip(batch, pending):
                path = future.result()
                label = blob.name.rsplit("/", 1)[-1].encode() + b":"
                with path.open("rb") as src:
                    for line in src:
                        out.write(label)
                        out.write(line)
                        if not line.endswith(b"\n"):
                            out.write(b"\n")
                if path.parent == Path(scratch):
                    path.unlink()
                count += 1
            out.flush()
    if count:
        print(f"Streamed {count} files (python)", file=sys.stderr)
    else:
        print(f"No files found in path: {prefix}", file=sys.stderr)


def main(account, container, prefix, limit, jobs, no_cache, cache_dir):
    cache = None if no_cache == "true" else Path(cache_dir) / "blobs" / account / container
    url = f"https://{account}.blob.core.windows.net"
    with AzureCliCredential() as credential, ContainerClient(url, container, credential=credential) as client:
        stream(client, prefix, int(limit) if limit else None, int(jobs), cache)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except BrokenPipeError:
        # A downstream reader such as head finished early.
        sys.stdout = None
        sys.exit(128 + signal.SIGPIPE)
    except (AzureError, OSError, ValueError) as exc:
        sys.exit(f"blobcat: {exc}")
