"""가짜 작업 폴더를 임시로 만들어 정리와 되돌리기를 확인한다: python -m unittest"""
import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import jari
import jari_gui


def put(p, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*") if jari.STATE not in p.parts}


class JariTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "home"
        self.root = self.home / "workspace"
        for r in jari.ROLES:
            put(self.root / r / "README.md", r)

    def plan(self):
        ws = jari.Workspace(self.root, self.home).scan()
        return ws, jari.Planner(ws, jari.load_sessions(ws)).run()

    def titles(self, p):
        return {i["title"]: i["level"] for i in p.items}

    def apply(self, ws, items):
        run = jari.Runner(ws)
        with contextlib.redirect_stdout(io.StringIO()):
            return [run.apply(i) for i in items]

    def undo(self, ws):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            jari.cmd_undo(ws, None)
        return out.getvalue()

    def app(self, d):
        put(d / "package.json", '{"name":"a"}')
        put(d / "src/main.js", "console.log(1)")

    def test_duplicate_folder_trashed_and_restored(self):
        self.app(self.root / "dev/app")
        self.app(self.root / "tmp/app-copy")
        before = snapshot(self.root)
        ws, p = self.plan()
        self.assertEqual(self.titles(p), {"중복 폴더 치우기: tmp/app-copy": "safe"})
        self.assertEqual(self.apply(ws, p.items), [True])
        self.assertFalse((self.root / "tmp/app-copy").exists())
        self.assertTrue((self.root / "dev/app/src/main.js").exists())
        self.undo(ws)
        self.assertEqual(snapshot(self.root), before)

    def test_same_size_different_content_is_not_duplicate(self):
        self.app(self.root / "dev/app")
        self.app(self.root / "tmp/app")
        put(self.root / "tmp/app/src/main.js", "console.log(2)")
        self.assertEqual(self.plan()[1].items, [])

    def test_changed_after_plan_is_not_trashed(self):
        self.app(self.root / "dev/app")
        self.app(self.root / "tmp/app")
        ws, p = self.plan()
        put(self.root / "tmp/app/new.txt", "중요")
        self.assertEqual(self.apply(ws, p.items), [False])
        self.assertTrue((self.root / "tmp/app/new.txt").exists())

    def test_equal_rank_duplicates_only_reported(self):
        self.app(self.root / "dev/one")
        self.app(self.root / "dev/two")
        _, p = self.plan()
        self.assertEqual(p.items, [])
        self.assertTrue(p.notices)

    def test_never_trashes_both_copies(self):
        for d in ("tmp/a", "tmp/b", "downloads/a"):
            self.app(self.root / d)
        ws, p = self.plan()
        self.apply(ws, p.items)
        left = [d for d in ("tmp/a", "tmp/b", "downloads/a") if (self.root / d).exists()]
        self.assertGreaterEqual(len(left), 1)

    def test_unpushed_git_copy_is_kept(self):
        self.app(self.root / "dev/app")
        self.app(self.root / "tmp/app")
        g = ["git", "-C", str(self.root / "tmp/app"), "-c", "user.name=t", "-c", "user.email=t@t"]
        for a in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
            subprocess.run(g + a, check=True, capture_output=True)
        _, p = self.plan()
        self.assertEqual(p.items, [])
        self.assertIn("git", p.notices[0])

    def test_git_config_that_can_run_commands_is_not_trusted(self):
        repo = self.root / "tmp/app"
        self.app(repo)
        mark = self.home / "ran"
        g = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        for a in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"],
                  ["config", "filter.x.clean", f"touch '{mark.as_posix()}'; cat"]):
            subprocess.run(g + a, check=True, capture_output=True)
        put(repo / ".gitattributes", "* filter=x")
        put(repo / "package.json", '{"name":"b"}')
        self.assertIn("명령", jari.git_risk(repo))
        self.assertFalse(mark.exists())
        subprocess.run(g + ["status"], check=True, capture_output=True)
        self.assertTrue(mark.exists())      # 막지 않으면 정말 실행되는 설정인지 확인

    def test_tools_are_not_taken_from_current_folder(self):
        put(self.root / "jari-fake-tool.exe")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.assertIsNone(jari.find_tool("jari-fake-tool"))
        self.assertTrue(jari.find_tool("git"))

    def test_whole_drive_home_and_system_are_refused_as_root(self):
        home = Path.home().resolve()
        for p in (Path(home.anchor), home.parent, home):
            self.assertTrue(jari.unsafe_root(p), p)
        self.assertTrue(jari.unsafe_root(Path(os.environ["SystemRoot"]) / "System32" if os.name == "nt" else Path("/etc")))
        self.assertEqual(jari.unsafe_root(home / "workspace"), "")

    def test_synced_folder_is_read_only(self):
        self.app(self.root / "dev/app")
        put(self.root / "laptop/projects/.stfolder/x")
        self.app(self.root / "laptop/projects/app")
        (self.root / "laptop/projects/empty").mkdir()
        _, p = self.plan()
        self.assertEqual(p.items, [])

    def test_move_carries_history_and_map_then_undo(self):
        trip = self.root / "tokyo"
        put(trip / "plan.md", "일정")
        put(self.root / "CLAUDE.md", "| 폴더 | 내용 | 상태 |\r\n|---|---|---|\r\n| `tokyo` | 여행 | 오늘 |\r\n")
        slug = lambda p: re.sub(r"[^A-Za-z0-9]", "-", str(p))
        hist = self.home / ".claude/projects"
        for d in (trip, self.root / "tokyo-2"):
            f = hist / slug(d) / "s.jsonl"
            put(f, json.dumps({"type": "user", "cwd": str(d), "message": {"content": "도쿄 숙소"}}))
            os.utime(f, (time.time() - 9999,) * 2)
        before = snapshot(self.home)
        ws, p = self.plan()
        self.assertEqual(self.titles(p), {"옮기기: tokyo → chat/tokyo": "ask"})
        self.assertEqual(self.apply(ws, p.items), [True])
        self.assertTrue((self.root / "chat/tokyo/plan.md").exists())
        self.assertTrue((hist / slug(self.root / "chat/tokyo")).exists())
        self.assertTrue((hist / slug(self.root / "tokyo-2")).exists())
        self.assertIn("`chat\\tokyo`", (self.root / "CLAUDE.md").read_text(encoding="utf-8"))
        self.undo(ws)
        self.assertEqual(snapshot(self.home), before)

    def test_move_refused_while_claude_is_running_there(self):
        put(self.root / "tokyo/plan.md")
        d = self.root / "tokyo"
        put(self.home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(d)) / "s.jsonl",
            json.dumps({"type": "user", "cwd": str(d), "message": {"content": "hi"}}))
        ws, p = self.plan()
        self.assertEqual(self.apply(ws, p.items), [False])
        self.assertTrue((d / "plan.md").exists())
        self.assertFalse((self.root / "chat/tokyo").exists())

    def test_flatten_with_same_name_inside(self):
        self.app(self.root / "dev/game/game")
        put(self.root / "dev/game/game/game/level.txt", "1")
        before = snapshot(self.root)
        ws, p = self.plan()
        self.assertEqual([i["op"] for i in p.items], ["flatten"])
        self.assertEqual(self.apply(ws, p.items), [True])
        self.assertTrue((self.root / "dev/game/package.json").exists())
        self.assertTrue((self.root / "dev/game/game/level.txt").exists())
        self.undo(ws)
        self.assertEqual(snapshot(self.root), before)

    def test_loose_copies_empty_folders_and_strays(self):
        put(self.root / "chat/trip/a.md", "같은 글")
        put(self.root / "chat/trip/a (1).md", "같은 글")
        (self.root / "chat/trip/빈것/안쪽").mkdir(parents=True)
        self.app(self.home / "myapp")
        _, p = self.plan()
        t = self.titles(p)
        self.assertEqual(t.pop("중복 파일 치우기: chat/trip/a (1).md"), "safe")
        self.assertEqual(t.pop("빈 폴더 치우기: chat/trip/빈것"), "safe")
        self.assertEqual([k.endswith("→ dev/myapp") for k in t], [True])

    def test_move_warns_about_hardcoded_path(self):
        put(self.root / "memo/a.md")
        put(self.root / "system/x/run.ps1", f"cd '{self.root / 'memo'}'")
        _, p = self.plan()
        self.assertTrue(any("system/x/run.ps1" in w for i in p.items for w in i["why"]))

    def test_undo_does_not_overwrite_new_file(self):
        self.app(self.root / "dev/app")
        self.app(self.root / "tmp/app")
        ws, p = self.plan()
        self.apply(ws, p.items)
        put(self.root / "tmp/app/fresh.txt", "새것")
        self.assertIn("그대로 둠", self.undo(ws))
        self.assertEqual((self.root / "tmp/app/fresh.txt").read_text(encoding="utf-8"), "새것")

    def test_gui_tree_puts_parents_first_and_nests_synced_folders(self):
        put(self.root / "dev/app/main.py")
        put(self.root / "laptop/projects/.stfolder/x")
        put(self.root / "laptop/projects/dev/game/main.py")
        ws = jari.Workspace(self.root, self.home).scan()
        rows = jari_gui.tree_rows(self.root, jari.map_groups(ws, []))
        parent = {iid: up for up, iid, _, _ in rows}
        self.assertEqual(len(parent), len(rows))
        seen = {""}
        for up, iid, _, _ in rows:
            self.assertIn(up, seen)
            seen.add(iid)
        base = self.root / "laptop/projects"
        self.assertEqual(parent[str(self.root / "dev/app")], "group:dev")
        self.assertEqual(parent[str(base / "dev/game")], str(base / "dev"))
        self.assertEqual(parent[str(base / "dev")], str(base))

    def test_gui_never_runs_programs_on_double_click(self):
        for name in ("a.exe", "a.lnk", "a.scr", "a.msi", "a"):
            self.assertEqual(jari_gui.file_action(Path(name)), "reveal")
        for name in ("a.bat", "a.py", "a.ps1", "a.vbs", "a.js"):
            self.assertEqual(jari_gui.file_action(Path(name)), "text")
        with self.assertRaises(ValueError):
            jari_gui.terminal_command(self.root, "x; calc")

    def test_ai_answer_is_validated(self):
        put(self.root / "memo/a.md")
        self.app(self.root / "dev/app")
        ws, p = self.plan()
        bad = ["../evil", "C:/x", "dev/app", "nope/x", "dev/.git/x", "memo/x"]
        jari.merge_ai(p, {"moves": [{"src": "dev/app", "dst": d, "reason": "r"} for d in bad], "notes": []})
        self.assertEqual(self.titles(p), {"옮기기: memo → chat/memo": "ask"})
        jari.merge_ai(p, {"moves": [{"src": "memo", "dst": "dev/app/docs/memo", "reason": "앱 메모"}], "notes": []})
        self.assertEqual(self.titles(p), {"옮기기: memo → dev/app/docs/memo": "ask"})


if __name__ == "__main__":
    unittest.main()
