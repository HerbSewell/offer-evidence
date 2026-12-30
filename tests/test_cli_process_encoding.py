"""Offline process-level Unicode output contract on real platform pipes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_offerevidence import DOM, FACT, T, row

ROOT = Path(__file__).resolve().parents[1]
WIDE = "Caf\u00e9 \u2013 \u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ac \u6587 \U0001f600"
URL = "https://demo.example/"
MODES = {
    "ambient": {},
    "native-no-utf8-mode": {"PYTHONUTF8": "0"},
    "legacy-strict": {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252:strict"},
    "legacy-replace": {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252:replace"},
    "modern": {"PYTHONUTF8": "1"},
    "explicit-utf8": {"PYTHONUTF8": "0", "PYTHONIOENCODING": "utf-8:strict"},
}


class ProcessOutputEncoding(unittest.TestCase):
    def run_cli(self, args, overrides):
        # No inherited API key, private data or live command.
        env = {key: os.environ[key] for key in
               ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATH",
                "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "LC_CTYPE")
               if key in os.environ}
        env.update(overrides)
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "offerevidence.py"), *args],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=15, check=False,
        )

    def test_valid_import_exa_is_lossless_utf8_through_native_pipe(self):
        obj = {"results": [{"url": URL+"a", "title": "ASCII first"},
                           {"url": URL+"z", "title": WIDE}]}
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            file = Path(tmp) / ("mock Caf\u00e9.json")
            file.write_text(json.dumps(obj), encoding="utf-8")
            for mode, override in MODES.items():
                with self.subTest(mode=mode):
                    p = self.run_cli(["import-exa", "--file", str(file),
                                      "--observed-at", T], override)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertEqual(p.stderr, b"")
                    out = [json.loads(line) for line in
                           p.stdout.decode("utf-8", "strict").splitlines()]
                    self.assertEqual([r["title"] for r in out], ["ASCII first", WIDE])
                    self.assertTrue(p.stdout.endswith(b"\n"))

    def test_audit_json_and_text_preserve_unicode_through_native_pipe(self):
        records = [row(offer="ascii"), row({**FACT,"benefit": WIDE}, offer="wide", note=WIDE)]
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            pth = Path(tmp)
            file = pth / "evidence Caf\u00e9.jsonl"
            domains = pth / "domains.json"
            file.write_text("".join(json.dumps(r)+"\n" for r in records), encoding="utf-8")
            domains.write_text(json.dumps(DOM), encoding="utf-8")
            args = ["audit", "--records", str(file), "--domains", str(domains), "--as-of", T]
            for mode, override in MODES.items():
                for format_ in ("text", "json"):
                    with self.subTest(mode=mode, format_=format_):
                        p = self.run_cli([*args,"--format",format_], override)
                        self.assertEqual(p.returncode, 0, p.stderr)
                        self.assertEqual(p.stderr, b"")
                        text = p.stdout.decode("utf-8","strict")
                        self.assertIn(WIDE,text)
                        if format_ == "json":
                            data = json.loads(text)
                            self.assertEqual(len(data),2)
                            self.assertEqual(next(r for r in data if r["offer"]=="wide")["facts"]["benefit"], WIDE)

    def test_malformed_input_is_still_sanitized_and_emits_no_partial_output(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            pth = Path(tmp)
            file = pth / "invalid.json"
            bad_audit = pth / "invalid.jsonl"
            domains = pth / "domains.json"
            file.write_bytes(b'{"results":[{"url":"https://demo.example/a","title":"ASCII first"}],"bad":"\xff"}')
            bad_audit.write_bytes(json.dumps(row()).encode("utf8") + b'\n{"fiction":"\xff"}\n')
            domains.write_text(json.dumps(DOM), encoding="utf-8")
            commands = [
                ["import-exa","--file",str(file),"--observed-at",T],
                ["audit","--records",str(bad_audit),"--domains",str(domains),"--as-of",T,"--format","json"],
                ["audit","--records",str(bad_audit),"--domains",str(domains),"--as-of",T,"--format","text"],
            ]
            for mode, override in MODES.items():
                for cmd in commands:
                    with self.subTest(mode=mode, cmd=cmd[0], format=cmd[-1]):
                        p = self.run_cli(cmd, override)
                        self.assertEqual(p.returncode, 2)
                        self.assertEqual(p.stdout, b"")
                        self.assertEqual(p.stderr.strip(), b"OfferEvidence: input unavailable or invalid")


if __name__ == "__main__":
    unittest.main()
