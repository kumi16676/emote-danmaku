"""TASK-C6: Tauri v2 desktop config + Docker server image checks (offline)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class TestTauriDesktop(unittest.TestCase):
    def setUp(self):
        self.tauri = ROOT / "desktop" / "src-tauri"

    def test_tauri_config_v2(self):
        cfg = json.loads((self.tauri / "tauri.conf.json").read_text("utf-8"))
        self.assertEqual(cfg["identifier"], "com.emotedanmaku.desktop")
        self.assertIn("frontendDist", cfg["build"])
        self.assertIn("beforeBuildCommand", cfg["build"])
        self.assertTrue((self.tauri / "Cargo.toml").is_file())
        cargo = (self.tauri / "Cargo.toml").read_text("utf-8")
        self.assertIn("tauri", cargo)
        self.assertIn("tray-icon", cargo)
        caps = json.loads((self.tauri / "capabilities" / "default.json")
                          .read_text("utf-8"))
        self.assertIn("core:default", caps["permissions"])

    def test_icons_exist(self):
        cfg = json.loads((self.tauri / "tauri.conf.json").read_text("utf-8"))
        for rel in cfg["bundle"]["icon"]:
            p = self.tauri / rel
            self.assertTrue(p.is_file(), rel)
            self.assertGreater(p.stat().st_size, 0)

    def test_rust_shell_manages_sidecar_and_tray(self):
        src = (self.tauri / "src" / "lib.rs").read_text("utf-8")
        self.assertIn("spawn_backend", src)
        self.assertIn("emote-backend", src)
        self.assertIn("stop_backend", src)
        self.assertIn("TrayIconBuilder", src)
        self.assertIn("CloseRequested", src)
        self.assertIn("child.kill()", src)
        self.assertIn("fn main", (self.tauri / "src" / "main.rs")
                      .read_text("utf-8"))
        self.assertTrue((ROOT / "desktop" / "sidecar" /
                         "build_sidecar.py").is_file())


class TestDockerAndServerEntry(unittest.TestCase):
    def test_dockerfile_and_compose(self):
        dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
        self.assertIn("FROM node:20-alpine AS frontend", dockerfile)
        self.assertIn("npm run build", dockerfile)
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("ffmpeg", dockerfile)
        self.assertIn("EXPOSE 8000", dockerfile)
        self.assertIn("VOLUME [\"/workspace\"]", dockerfile)
        compose = (ROOT / "docker-compose.yml").read_text("utf-8")
        self.assertIn("EMOTE_APP_TOKEN", compose)
        self.assertIn("0.0.0.0", compose)
        self.assertIn("/workspace", compose)
        ignore = (ROOT / ".dockerignore").read_text("utf-8")
        for secret in ("cookies*.json", "config.local.json", ".git"):
            self.assertIn(secret, ignore)

    def test_backend_cli_help_and_token_guard(self):
        proc = subprocess.run(
            [sys.executable, "-m", "backend", "--help"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--workspace", proc.stdout)
        self.assertIn("--token", proc.stdout)

        proc = subprocess.run(
            [sys.executable, "-m", "backend", "--host", "0.0.0.0",
             "--port", "1"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("EMOTE_APP_TOKEN", proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
