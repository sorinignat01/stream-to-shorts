"""ask_claude deve restare isolata: senza questi flag ogni chiamata ricarica MCP, skill e CLAUDE.md (50-100x token).
Uso: .venv/bin/python -m unittest discover -s engine/tests   (oppure pytest engine/tests)"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


class FakeRun:
    """Finto subprocess.run: registra comando e argomenti, risponde come la CLI (json o stream-json)."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        res = {"type": "result", "is_error": False, "structured_output": {"ok": True}, "num_turns": 1,
               "usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.001, "duration_ms": 100}
        out = (json.dumps({"type": "system"}) + "\n" + json.dumps(res) + "\n") if "stream-json" in cmd else json.dumps(res)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")


def opt(cmd, name):
    """Valore dopo l'opzione `name` nel comando (None se manca)."""
    return cmd[cmd.index(name) + 1] if name in cmd else None


class AskClaudeIsolation(unittest.TestCase):
    def call(self, cfg=None, **kw):
        fake = FakeRun()
        with mock.patch.object(editor.subprocess, "run", fake):
            out = editor.ask_claude("hello", SCHEMA, cfg or {}, **kw)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(len(fake.calls), 1)
        return fake.calls[0]

    def test_isolation_flags_text(self):
        cmd, kw = self.call(step="scout")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(opt(cmd, "--setting-sources"), "")
        self.assertIn("--no-session-persistence", cmd)
        self.assertIsNotNone(opt(cmd, "--system-prompt"))
        self.assertEqual(json.loads(opt(cmd, "--mcp-config")), {"mcpServers": {}})
        self.assertEqual(os.path.realpath(kw.get("cwd") or ""), os.path.realpath(tempfile.gettempdir()))
        self.assertEqual(opt(cmd, "--tools"), "")

    def test_images_inline_no_add_dir(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "m0.jpg"
            img.write_bytes(b"\xff\xd8\xff\xd9")
            cmd, kw = self.call(step="verify", images=[str(img)])
            self.assertEqual(opt(cmd, "--input-format"), "stream-json")
            self.assertNotIn("--add-dir", cmd)
            self.assertNotIn("Read", cmd)
            msg = json.loads(kw["input"])
            kinds = [c["type"] for c in msg["message"]["content"]]
            self.assertEqual(kinds, ["image", "text"])
            self.assertIn("--strict-mcp-config", cmd)

    def test_step_model_mapping(self):
        want = {"scout": ("opus", "low"), "cam": ("sonnet", "low"), "rank": ("sonnet", "medium"),
                "verify": ("opus", "medium"), "plan": ("opus", "medium"), "director": ("opus", "high")}
        for step, (model, effort) in want.items():
            cmd, _ = self.call(step=step)
            self.assertEqual(opt(cmd, "--model"), model, step)
            self.assertEqual(opt(cmd, "--effort"), effort, step)

    def test_cfg_overrides_step(self):
        cmd, _ = self.call(cfg={"scout_claude_model": "sonnet", "scout_effort": "high"}, step="scout")
        self.assertEqual(opt(cmd, "--model"), "sonnet")
        self.assertEqual(opt(cmd, "--effort"), "high")

    def test_no_step_keeps_old_default(self):
        cmd, _ = self.call(cfg={"claude_model": "opus"})
        self.assertEqual(opt(cmd, "--model"), "opus")
        self.assertIn("--strict-mcp-config", cmd)

    def test_engine_passes_step(self):
        """engine.ask passa step= all'editor (scout/verify/director/rank usano il proprio modello)."""
        import engine
        fake = FakeRun()
        with mock.patch.object(editor.subprocess, "run", fake):
            engine.ask("hello", SCHEMA, {}, "rank")
        self.assertEqual(opt(fake.calls[0][0], "--model"), "sonnet")


if __name__ == "__main__":
    unittest.main()
