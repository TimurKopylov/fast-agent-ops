import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fast_notion
import tgd
import tgfast


class FastAgentOpsTest(unittest.TestCase):
    def test_notion_id_extraction(self):
        url = "https://www.notion.so/Task-12345678-1234-1234-1234-1234567890ab"
        self.assertEqual(fast_notion.notion_id(url), "123456781234123412341234567890ab")
        self.assertEqual(fast_notion.notion_id("invalid"), "")

    def test_parse_local_dt_and_slot_props(self):
        dt_val = fast_notion.parse_local_dt("2026-12-21T15:30")
        self.assertIsNotNone(dt_val)
        props = fast_notion._slot_props("2026-12-21T15:30", 45, "Today")
        self.assertEqual(props["date:Date:is_datetime"], 1)
        self.assertEqual(props[fast_notion.PROP_WHEN], "Today")
        self.assertIn("15:30", props["date:Date:start"])
        self.assertIn("16:15", props["date:Date:end"])

    def test_load_projects_from_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "projects.json"
            cfg.write_text('{"growth":{"id":"11111111-1111-1111-1111-111111111111","label":"Growth"}}', encoding="utf-8")
            projs = fast_notion.load_projects(str(cfg))
            self.assertEqual(projs["growth"], ("11111111111111111111111111111111", "Growth"))

    def test_account_of_resolution(self):
        with mock.patch.dict(os.environ, {"TG_ACCOUNTS": "alpha,beta"}):
            self.assertEqual(tgfast.account_of("alpha"), "alpha")
            self.assertEqual(tgfast.account_of("/tmp/accounts/beta/private"), "beta")
            self.assertIsNone(tgfast.account_of("unknown"))

    def test_blocked_chat_ids_env(self):
        with mock.patch.dict(os.environ, {"TGD_BLOCKED_CHAT_IDS": "12345, -67890, bad"}):
            self.assertEqual(tgd.load_blocked_chat_ids(), {12345, 67890})

    def test_cli_help_exits_zero(self):
        root = Path(__file__).resolve().parent.parent
        for script in ("cli.py", "tgfast.py", "tgd.py"):
            proc = subprocess.run([sys.executable, str(root / script), "--help"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=f"{script} --help failed: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
