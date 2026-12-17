"""Optional Azure SDK backend. The blobcat shell entry point validates the arguments."""

import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from shutil import move
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event, Thread
from time import monotonic

try:
    from azure.core.exceptions import AzureError
    from azure.identity import AzureCliCredential
    from azure.storage.blob import ContainerClient
except ImportError:
    # Reserved for dependency detection, before any Azure requests or output.
    sys.exit(78)


class Progress:
    """The main thread updates counters. A timer reports even during blocked I/O."""

    def __init__(self, enabled):
        self.enabled = enabled
        self.started = monotonic()
        self.streamed = self.cached = self.skipped = 0
        self.phase = "listing"
        self.stop = Event()

    def report(self, phase):
        if self.enabled:
            elapsed = monotonic() - self.started
            print(
                f"[blobcat +{elapsed:.1f}s] {phase} streamed={self.streamed} "
                f"cached={self.cached} downloaded={self.streamed - self.cached} "
                f"skipped_dirs={self.skipped}",
                file=sys.stderr, flush=True,
            )

    def heartbeat(self):
        while not self.stop.wait(5):
            self.report(self.phase)

    def __enter__(self):
        if self.enabled:
            self.report("backend=python listing")
            self.timer = Thread(target=self.heartbeat, daemon=True)
            self.timer.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.enabled:
            self.stop.set()
            self.timer.join()
            self.report("done" if exc_type is None else f"stopped while {self.phase}")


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
            return path, True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            # An older cache may contain a file for a directory marker.
            path = None

    # Publish complete downloads atomically, even for concurrent invocations.
    tmp = NamedTemporaryFile(dir=path.parent if path else scratch, delete=False)
    partial = Path(tmp.name)
    try:
        with tmp:
            container.download_blob(name).readinto(tmp)
        if path:
            try:
                partial.replace(path)
            except IsADirectoryError:
                # A real blob can also share a name with a virtual directory.
                return Path(move(str(partial), scratch)), False
            return path, False
        return partial, False
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def list_files(container, prefix, limit, progress):
    listing = container.list_blobs(
        name_starts_with=prefix, results_per_page=min(limit or 5000, 5000), include=["metadata"]
    )
    for number, page in enumerate(listing.by_page(), 1):
        progress.report(f"received page={number}")
        for blob in page:
            # Data Lake lists directories as zero-byte blobs, even without a trailing slash.
            if (blob.metadata or {}).get("hdi_isfolder", "").lower() == "true":
                progress.skipped += 1
                continue
            yield blob


def stream(container, prefix, limit, jobs, cache, progress):
    files = list_files(container, prefix, limit, progress)
    out = sys.stdout.buffer
    with TemporaryDirectory() as scratch, ThreadPoolExecutor(max_workers=jobs) as workers:
        for batch in batches(islice(files, limit), jobs):
            pending = [workers.submit(fetch, container, blob.name, cache, scratch) for blob in batch]
            for blob, future in zip(batch, pending):
                if progress.enabled:
                    progress.phase = f"waiting for {blob.name!r} ({blob.size} bytes)"
                path, cached = future.result()
                if progress.enabled:
                    progress.phase = f"writing {blob.name!r}"
                label = blob.name.rsplit("/", 1)[-1].encode() + b":"
                with path.open("rb") as src:
                    for line in src:
                        out.write(label)
                        out.write(line)
                        if not line.endswith(b"\n"):
                            out.write(b"\n")
                if path.parent == Path(scratch):
                    path.unlink()
                progress.streamed += 1
                progress.cached += cached
                if progress.streamed == 1:
                    progress.report("progress")
            progress.phase = "flushing stdout"
            out.flush()
            progress.phase = "listing"
    if progress.streamed:
        print(f"Streamed {progress.streamed} files (python)", file=sys.stderr)
    else:
        print(f"No files found in path: {prefix}", file=sys.stderr)


def main(account, container, prefix, limit, jobs, no_cache, cache_dir, debug="false"):
    cache = None if no_cache == "true" else Path(cache_dir) / "blobs" / account / container
    url = f"https://{account}.blob.core.windows.net"
    with AzureCliCredential() as credential, ContainerClient(url, container, credential=credential) as client:
        with Progress(debug == "true") as progress:
            stream(client, prefix, int(limit) if limit else None, int(jobs), cache, progress)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except BrokenPipeError:
        # A downstream reader such as head finished early.
        sys.stdout = None
        sys.exit(128 + signal.SIGPIPE)
    except (AzureError, OSError, ValueError) as exc:
        sys.exit(f"blobcat: {exc}")
