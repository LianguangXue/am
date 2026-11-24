#!/usr/bin/env python3
"""Efficiency regression tests for pruned transcript scans, lease fallback, and brief budgets."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "bin"))
sys.path.insert(0, str(REPO_ROOT / "tests"))
from test_hardening import AM  # noqa: E402


class EfficiencyTests(unittest.TestCase):
  """Verify quota-saving and latency-cutting improvements in ``am``."""

  def _init_store(self, root: Path) -> Path:
    """Create a minimal ``.agents`` store under ``root``."""
    am = root / ".agents"
    for sub in ("tasks", "leases", "journal", "briefs", "delegate"):
      (am / sub).mkdir(parents=True, exist_ok=True)
    cfg = AM.load_config(am)
    cfg["project"] = "eff-test"
    AM.save_json(am / "config.json", cfg)
    AM.append_event(am, {
      "ts": AM.iso(AM.now()), "agent": "codex", "session": "s0",
      "type": "goal", "summary": "Ship efficient handoffs",
    })
    return am

  def _save_task(self, am: Path, task_id: str, title: str, *, status: str = "open", owner: str = "codex") -> None:
    """Persist a minimal task record directly in the store."""
    AM.save_json(am / "tasks" / f"{task_id}.json", {
      "id": task_id,
      "title": title,
      "status": status,
      "owner": owner,
      "accept": "tests pass",
      "updated": AM.iso(AM.now()),
    })

  def test_iter_transcript_paths_skips_subagents_and_sidechains(self) -> None:
    """Exclude ``subagents/`` trees and ``agent-*.jsonl`` sidechains during transcript scans."""
    with tempfile.TemporaryDirectory() as td:
      base = Path(td) / "projects"
      claude_dir = base / "-proj"
      (claude_dir / "main-session" / "subagents").mkdir(parents=True)
      main_file = claude_dir / "abc-123.jsonl"
      sub_file = claude_dir / "main-session" / "subagents" / "agent-sub1.jsonl"
      root_agent = claude_dir / "agent-sidechain.jsonl"
      main_file.write_text("{}\n", encoding="utf-8")
      sub_file.write_text("{}\n", encoding="utf-8")
      root_agent.write_text("{}\n", encoding="utf-8")

      with AM._GLOB_CACHE_LOCK:
        AM._GLOB_CACHE.clear()
      found = AM._iter_transcript_paths(base, "**/*.jsonl", ttl=0.0)
      self.assertEqual(found, [main_file])

      with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(Path(td) / "claude-cfg")}):
        proj = Path(td) / "claude-cfg" / "projects" / "-proj"
        proj.mkdir(parents=True)
        legacy_side = proj / "agent-direct.jsonl"
        legacy_side.write_text("{}\n", encoding="utf-8")
        self.assertEqual(AM.find_session_path("claude-code", "agent-direct"), str(legacy_side))

  def test_read_lease_resolves_session_path_fallback(self) -> None:
    """Fallback to ``find_session_path`` when a lease omits ``session_path``."""
    with tempfile.TemporaryDirectory() as td:
      root = Path(td) / "proj"
      root.mkdir()
      am = self._init_store(root)
      self._save_task(am, "t1", "Check lease", status="claimed", owner="codex")
      AM.save_json(am / "leases" / "t1.json", {
        "task": "t1",
        "agent": "codex",
        "session": "sess-1",
        "expires": AM.iso(AM.now() + timedelta(minutes=60)),
      })
      transcript = Path(td) / "sess-1.jsonl"
      transcript.write_text("{}\n", encoding="utf-8")
      with patch.object(AM, "find_session_path", return_value=str(transcript)) as finder:
        lease = AM.read_lease(am, "t1")
      self.assertIsNotNone(lease)
      assert lease is not None
      self.assertIsNotNone(lease["last_seen_min"])
      finder.assert_called_once_with("codex", "sess-1")

  def test_recent_sessions_stops_scope_checks_at_limit(self) -> None:
    """Sort by mtime and stop evaluating ``session_in_scope`` once ``limit`` matches are found."""
    with tempfile.TemporaryDirectory() as td:
      root = Path(td) / "proj"
      root.mkdir()
      am = self._init_store(root)
      claude_dir = Path(td) / "claude" / "projects" / "-proj"
      claude_dir.mkdir(parents=True)
      now_ts = AM.now().timestamp()
      for i in range(6):
        p = claude_dir / f"sess-{i}.jsonl"
        p.write_text(json.dumps({"cwd": str(root), "timestamp": "2026-11-21T10:00:00Z"}) + "\n", encoding="utf-8")
        os.utime(p, (now_ts - (10 - i) * 60, now_ts - (10 - i) * 60))
      old_file = claude_dir / "sess-old.jsonl"
      old_file.write_text("{}\n", encoding="utf-8")
      os.utime(old_file, (now_ts - 30 * 86400, now_ts - 30 * 86400))

      calls: list[Path] = []

      def fake_in_scope(agent: str, path: Path, store_root: Path, store_slug: str) -> bool:
        calls.append(path)
        return True

      with patch.dict(os.environ, {
        "CLAUDE_CONFIG_DIR": str(Path(td) / "claude"),
        "CODEX_HOME": str(Path(td) / "empty-codex"),
        "DSH_HOME": str(Path(td) / "empty-dsh"),
        "ANTIGRAVITY_APP_DATA_DIR": str(Path(td) / "empty-agy"),
      }), patch.object(AM, "session_in_scope", side_effect=fake_in_scope):
        with AM._GLOB_CACHE_LOCK:
          AM._GLOB_CACHE.clear()
        rows = AM.recent_sessions(am, days=7.0, limit=2)

      self.assertEqual(len(rows), 2)
      self.assertEqual([Path(r["path"]).name for r in rows], ["sess-5.jsonl", "sess-4.jsonl"])
      self.assertEqual(len(calls), 2)
      self.assertNotIn(old_file, calls)

  def test_delegate_brief_orders_newest_first_and_shows_permissions(self) -> None:
    """Include model/effort/permissions metadata with newest delegate jobs first."""
    with tempfile.TemporaryDirectory() as td:
      root = Path(td) / "proj"
      root.mkdir()
      am = self._init_store(root)
      packet = {
        "source_id": "src-1",
        "revision": 1,
        "am_task_id": "t1",
        "session_id": "s-parent",
        "next_step": "Verify edits",
        "jobs": [
          {"id": "j1", "status": "failed", "review": "pending", "model": "deepseek-flash",
           "effort": "low", "permissions": "read-only", "record_path": "/r/j1.json"},
          {"id": "j2", "status": "completed", "review": "accepted", "model": "gpt-6.1-sol",
           "effort": "medium", "permissions": "workspace-shell", "record_path": "/r/j2.json"},
        ],
      }
      AM.save_json(am / "integrations" / "delegate" / "t1" / "src-1.json", packet)
      AM.save_json(am / "integrations" / "delegate" / "t1" / "index.json", ["src-1"])
      rendered = AM.delegate_brief(am, "t1")
      self.assertIn("gpt-6.1-sol/medium, perms=workspace-shell", rendered)
      self.assertIn("deepseek-flash/low, perms=read-only", rendered)
      self.assertLess(rendered.index("j2"), rendered.index("j1"))

  def test_cmd_brief_enforces_explicit_budget_and_skips_empty_extras(self) -> None:
    """Enforce ``--budget`` over total output and avoid blank lines when no delegate packets exist."""
    with tempfile.TemporaryDirectory() as td:
      root = Path(td) / "proj"
      root.mkdir()
      am = self._init_store(root)
      cfg = AM.load_config(am)
      self._save_task(am, "t1", "Alpha task " + ("x" * 1800))
      AM.save_json(am / "integrations" / "delegate" / "t1" / "s1.json", {
        "source_id": "s1",
        "revision": 1,
        "am_task_id": "t1",
        "session_id": "s1",
        "jobs": [{"id": f"j{i}", "status": "completed", "review": "accepted",
                  "model": "gpt-6.1-sol", "effort": "medium", "permissions": "workspace-shell",
                  "record_path": f"/var/log/delegate/job-j{i}.json"} for i in range(8)],
      })
      AM.save_json(am / "integrations" / "delegate" / "t1" / "index.json", ["s1"])

      ns = argparse.Namespace(for_="codex", no_scan=True, task="t1", budget=300, save=False, session="s1")
      buf = io.StringIO()
      with patch.object(AM, "recent_sessions", return_value=[]), redirect_stdout(buf):
        AM.cmd_brief(am, cfg, ns)
      out = buf.getvalue()
      self.assertLessEqual(len(out), 1205)

      self._save_task(am, "t2", "Beta task " + ("y" * 1600))
      AM.save_json(am / "integrations" / "delegate" / "t1" / "index.json", [])
      ns_multi = argparse.Namespace(for_="codex", no_scan=True, task="", budget=None, save=False, session="s1")
      buf_multi = io.StringIO()
      with patch.object(AM, "recent_sessions", return_value=[]), redirect_stdout(buf_multi):
        AM.cmd_brief(am, cfg, ns_multi)
      self.assertNotIn("\n\n\n", buf_multi.getvalue())

      ns_multi_budget = argparse.Namespace(
        for_="codex", no_scan=True, task="", budget=300, save=True, session="s1",
      )
      buf_mb = io.StringIO()
      with patch.object(AM, "recent_sessions", return_value=[]), redirect_stdout(buf_mb):
        AM.cmd_brief(am, cfg, ns_multi_budget)
      self.assertLessEqual(len(buf_mb.getvalue()), 1205)
      self.assertTrue(list((am / "briefs").glob("*-codex.md")))

  def test_delegate_overview_surfaces_permissions_only(self) -> None:
    """Include ``permissions`` in read-only dashboard job projections."""
    with tempfile.TemporaryDirectory() as td:
      sdir = Path(td)
      (sdir / "task-index.json").write_text('["t"]', encoding="utf-8")
      (sdir / "task-t.json").write_text('{"id":"t","session_id":"p","jobs":["j"]}', encoding="utf-8")
      (sdir / "job-j.json").write_text(json.dumps({
        "id": "j", "task_id": "t", "session_id": "p", "status": "completed",
        "permissions": "workspace-shell", "task": "SECRET_TASK",
      }), encoding="utf-8")
      overview = AM._delegate_overview({"delegate_state_dir": td})
      self.assertEqual(overview["jobs"][0]["permissions"], "workspace-shell")
      self.assertNotIn("SECRET_TASK", json.dumps(overview))


if __name__ == "__main__":
  unittest.main()
