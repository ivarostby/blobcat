"""Offline end-to-end checks with a fake Azure CLI and SDK."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


CLI = """#!/bin/bash
echo "$*" >> "$FIXTURE/cli.log"
case "$3" in
    list)
        echo 'WARNING: Next Marker:' >&2
        cat "$FIXTURE/list" ;;
    download)
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --name) name=$2 ;;
                --file) file=$2 ;;
            esac
            shift
        done
        cp "$FIXTURE/$name" "$file" ;;
    *) exit 1 ;;
esac
"""

SDK = """
import os
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext

root = Path(os.environ['FIXTURE'])
class ContainerClient(nullcontext):
    def __init__(self, url, container, credential):
        super().__init__(self)
        assert url == 'https://acct.blob.core.windows.net'
        assert container == 'lake'

    def list_blobs(self, name_starts_with, results_per_page):
        assert name_starts_with == 'logs/'
        (root / 'page').write_text(str(results_per_page))
        for row in (root / 'list').read_text().splitlines():
            name, size = row.split('\\t')
            yield SimpleNamespace(name=name, size=int(size))

    def download_blob(self, name):
        return SimpleNamespace(readinto=lambda f: f.write((root / name).read_bytes()))
"""


class Backends(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        tool = self.root / "installed"
        tool.mkdir()
        for filename in ("blobcat", "blobcat.py"):
            shutil.copy(Path(__file__).with_name(filename), tool)
        (self.root / "blobcat").symlink_to("installed/blobcat")
        self.write("az", CLI, executable=True)
        # Exclude globally installed packages and the real Azure SDK.
        self.write("python3", f'#!/bin/bash\nexec "{sys.executable}" -S "$@"\n', executable=True)
        self.write("sdk/azure/core/exceptions.py", "class AzureError(Exception): pass")
        self.write("sdk/azure/identity.py", "from contextlib import nullcontext as AzureCliCredential")
        self.write("sdk/azure/storage/blob.py", SDK)
        self.files = {"logs/Tom's & $name": b"one\ntwo", "logs/b": b"x" * 90000,
                      "logs/c": b"z" * 102400 + b"\n", "logs/d": b"four\n"}
        self.expected = b""
        listing = ""
        for name, data in self.files.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            listing += f"{name}\t{len(data)}\n"
            for line in data.splitlines():
                self.expected += path.name.encode() + b":" + line + b"\n"
        self.write("list", listing)

    def write(self, name, text, executable=False):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if executable:
            path.chmod(0o755)

    def invoke(self, *options, sdk=True, backend="auto", success=True):
        env = dict(os.environ, FIXTURE=str(self.root), BLOBCAT_CACHE_DIR=str(self.cache),
                   PATH=f"{self.root}:{os.environ['PATH']}", BLOBCAT_BACKEND=backend,
                   PYTHONPATH=str(self.root / "sdk") if sdk else "")
        result = subprocess.run(["blobcat", "-a", "acct", "-c", "lake", "-p", "logs/", *options],
                                env=env, cwd=self.root, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_prefer_python_and_share_cache(self):
        self.assertEqual(self.invoke().stdout, self.expected)
        self.assertFalse((self.root / "cli.log").exists())
        shutil.rmtree(self.root / "logs")
        self.assertEqual(self.invoke("--backend", "bash").stdout, self.expected)
        self.assertNotIn("download", (self.root / "cli.log").read_text())

    def test_missing_sdk_falls_back_unless_explicit(self):
        self.assertEqual(self.invoke(sdk=False).stdout, self.expected)
        self.assertIn("--num-results *", (self.root / "cli.log").read_text())
        result = self.invoke("--backend", "python", sdk=False, success=False)
        self.assertIn(b"azure-storage-blob", result.stderr)
        shutil.rmtree(self.root / "logs")
        self.assertEqual(self.invoke().stdout, self.expected)

    def test_limit_and_backend_override(self):
        first = self.expected.split(b"b:")[0]
        for backend in ("python", "bash"):
            result = self.invoke("--backend", backend, "-n", "1", "--no-cache", backend="bash")
            self.assertEqual(result.stdout, first)
        self.assertEqual((self.root / "page").read_text(), "1")
        self.assertIn("--num-results 1", (self.root / "cli.log").read_text())
        self.assertFalse(self.cache.exists())

    def test_no_runtime_fallback_or_partial_cache(self):
        (self.root / "logs/b").unlink()
        result = self.invoke("-j", "1", success=False)
        self.assertEqual(result.stdout, self.expected.split(b"b:")[0])
        self.assertFalse((self.root / "cli.log").exists())
        self.assertFalse((self.cache / "blobs/acct/lake/logs/b").exists())

    def test_standalone_shell_script(self):
        (self.root / "installed/blobcat.py").unlink()
        self.assertEqual(self.invoke("--no-cache", "-j", "1").stdout, self.expected)

    def test_cache_clean_preserves_other_files(self):
        self.write("cache/unrelated", "keep")
        self.invoke("--cache-clean")
        self.assertTrue((self.cache / "unrelated").exists())

    def test_invalid_options(self):
        for options in (("--backend", "unknown"), ("-n", "-1"), ("-j", "0"), ("--backend",)):
            self.invoke(*options, success=False)
        self.assertFalse((self.root / "cli.log").exists())


if __name__ == "__main__":
    unittest.main()
