"""Run after build_installer.ps1 -PortableOnly on Windows. Uses disposable game folders."""
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class PortableRemoval(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Game & Friends ")
        self.addCleanup(temp.cleanup)
        with zipfile.ZipFile(ROOT / "dist/Kaffeins-Steam-Playtest.zip") as archive:
            archive.extractall(temp.name)
        self.game = Path(temp.name) / "HelloNeighbor"
        self.cmd = self.game / "Remove Kaffeins Patches.cmd"
        self.win = self.game / "Binaries/Win64"
        self.exe = self.win / "HelloNeighbor-Win64-Shipping.exe"
        self.exe.touch()
        self.loader = self.win / "ue4ss"
        self.mod = self.loader / "Mods/KaffeinsTitleMenu"
        self.emotes = self.game / "Content/Paks/KaffeinsEmotes_P.pak"
        self.pak = self.game / "Content/Paks/KaffeinsSteam_P.pak"
        self.save = self.game / "Saved/SaveGames/test.sav"
        self.save.parent.mkdir(parents=True)
        self.save.write_bytes(b"untouched")

    def remove(self, answers="YES\nYES\n"):
        result = subprocess.run(["cmd.exe", "/d", "/c", self.cmd.name],
                                cwd=self.game, text=True, input=answers + "\n",
                                capture_output=True, timeout=30)
        self.assertEqual(self.save.read_bytes(), b"untouched")
        self.assertTrue(self.exe.exists())
        return result.stdout + result.stderr

    def test_clean(self):
        (self.loader / "UE4SS.log").touch()
        runtime = self.mod / "bridge/runtime"
        runtime.mkdir()
        (runtime / "state.json").touch()
        self.assertIn("Bundled UE4SS removed", self.remove())
        self.assertFalse(self.loader.exists())
        self.assertFalse((self.win / "dwmapi.dll").exists())
        self.assertFalse(self.cmd.exists())
        self.assertFalse(self.pak.exists())
        self.assertFalse(self.emotes.exists())

    def test_shared(self):
        other = self.loader / "Mods/AnotherMod/enabled.txt"
        other.parent.mkdir()
        other.touch()
        self.assertIn("Kept UE4SS", self.remove())
        self.assertTrue(other.exists())
        self.assertTrue((self.win / "dwmapi.dll").exists())
        self.assertFalse(self.mod.exists())
        self.assertFalse(self.pak.exists())

    def test_modified_proxy(self):
        proxy = self.win / "dwmapi.dll"
        proxy.write_bytes(b"custom")
        self.assertIn("Kept UE4SS", self.remove())
        self.assertEqual(proxy.read_bytes(), b"custom")
        self.assertFalse(self.mod.exists())

    def test_cancel(self):
        self.assertIn("Cancelled", self.remove("NO\n"))
        self.assertTrue(self.cmd.exists() and self.mod.exists() and self.pak.exists())

    def test_wrong_directory(self):
        self.exe.unlink()
        result = subprocess.run(["cmd.exe", "/d", "/c", self.cmd.name], cwd=self.game,
                                input="YES\nYES\n\n", capture_output=True, text=True, timeout=30)
        self.assertIn("installed game folder", result.stderr)
        self.assertTrue(self.cmd.exists() and self.mod.exists() and self.pak.exists())


if __name__ == "__main__":
    unittest.main()
