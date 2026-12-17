from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import radar

FIXTURE = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
<opensearch:totalResults>4</opensearch:totalResults>
<entry><id>http://arxiv.org/abs/2612.00100v2</id>
<title>A Survey of Embodied AI for Robot Learning</title><summary>Embodied navigation and vision language models.</summary>
<published>2026-12-16T12:00:00Z</published><author><name>Test Author</name></author>
<category term="cs.RO"/><category term="cs.CV"/></entry>
<entry><id>http://arxiv.org/abs/2612.00101v1</id>
<title>TinyML on a Microcontroller</title><summary>On-device inference for sensors.</summary>
<published>2026-12-16T13:00:00Z</published><author><name>Another Author</name></author>
<category term="cs.AR"/></entry>
<entry><id>http://arxiv.org/abs/2612.00102v1</id>
<title>Efficient KV Cache for LLM Serving</title><summary>Fast inference infrastructure.</summary>
<published>2026-12-16T14:00:00Z</published><author><name>Third Author</name></author>
<category term="cs.AR"/></entry>
<entry><id>http://arxiv.org/abs/2612.00103v1</id>
<title>Humanoid Weapon Test</title><summary>Robot learning.</summary>
<published>2026-12-16T15:00:00Z</published><category term="cs.RO"/></entry>
</feed>
"""


class RadarTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 17, 8, 20, tzinfo=radar.SHANGHAI)
        self.local = TemporaryDirectory()
        self.addCleanup(self.local.cleanup)
        self.root = Path(self.local.name)
        self.fixture = self.root / "fixture.xml"
        self.fixture.write_bytes(FIXTURE)

    def test_fixture_archive_dedup_cross_index_and_survey(self):
        radar.iter_run(self.root, self.now, 7, self.fixture)
        state = radar.get_state(self.root)
        self.assertEqual(3, len(state["seen"]))
        self.assertNotIn("2612.00100v2", state["seen"])
        self.assertTrue(state["seen"]["2612.00100"]["survey"])
        self.assertEqual("embodied-ai", state["seen"]["2612.00100"]["primary"])
        self.assertIn("完整", radar.make_digest(state["seen"], "2026-12-17", "https://github.com/x/y"))
        main = self.root / "papers" / "embodied-ai" / "2026-12-17.md"
        cross = self.root / "papers" / "multimodal-vision" / "2026-12-17.md"
        self.assertIn("https://arxiv.org/abs/2612.00100", main.read_text())
        self.assertIn("../embodied-ai/2026-12-17.md#paper-2612.00100", cross.read_text())
        self.assertNotIn("https://arxiv.org/abs/2612.00100", cross.read_text())
        orig = main.read_bytes()
        radar.iter_run(self.root, self.now, 7, self.fixture)
        self.assertEqual(orig, main.read_bytes())
        radar.iter_run(self.root, self.now.replace(day=18), 7, self.fixture)
        self.assertIn("共新增 **0**", (self.root / "digest" / "2026-12-18.md").read_text())

    def test_bounds_catch_up_in_utc(self):
        state = {"seen": {}, "last_success_date": "2026-12-08"}
        lower, upper = radar.collect_bounds(state, self.now, 7)
        self.assertEqual(datetime(2026, 11, 30, 16, tzinfo=timezone.utc), lower)
        self.assertEqual(datetime(2026, 12, 17, 0, 20, tzinfo=timezone.utc), upper)
        self.assertIn("submittedDate:[202611301600 TO 202612170020]", radar.query_for("llm", lower, upper))

    def test_api_invalid_feed_does_not_archive(self):
        self.fixture.write_text("<broken />")
        with self.assertRaises(ValueError):
            radar.iter_run(self.root, self.now, 7, self.fixture)
        self.assertFalse((self.root / "archive-state.json").exists())

    def test_wecom_rejects_unknown_route_and_reports_success(self):
        with self.assertRaises(ValueError):
            radar.send_wecom("https://example.test/webhook", "x")
        with patch.object(radar, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"errcode":0}'
            radar.send_wecom("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=mock-test-key", "test")
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual("markdown", json.loads(req.data)["msgtype"])

    def test_cli_entry_points(self):
        runner = str(Path(radar.__file__).resolve())
        env = {k: v for k, v in os.environ.items() if k not in {"GITHUB_ACTIONS", "GITHUB_OUTPUT", "WECHAT_BOT_WEBHOOK"}}
        subprocess.run([sys.executable, runner, "archive", "--root", str(self.root), "--fixture", str(self.fixture)], env=env, check=True, capture_output=True)
        fname = next((self.root / "digest").glob("*.md"))
        run = subprocess.run([sys.executable, runner, "notify", "--root", str(self.root), "--day", fname.stem, "--dry-run"], env=env, check=True, capture_output=True, text=True)
        self.assertIn("论文日报", run.stdout)
        self.assertIn("新增 3 篇", run.stdout)

