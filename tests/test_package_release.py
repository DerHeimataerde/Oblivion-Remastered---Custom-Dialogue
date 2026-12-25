import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import package_release as pr  # noqa: E402


class MarkdownToBBCodeTests(unittest.TestCase):
    def test_headings_paragraphs_and_inline_marks(self):
        out = pr.md_to_bbcode("# Title\n\nOne **bold** and *it* line\nwrapped `tools\\x.py`.\n\n## Part\n")
        self.assertEqual(out, "[size=6][b]Title[/b][/size]\n\nOne [b]bold[/b] and [i]it[/i] line wrapped "
                              "[font=Courier New]tools\\x.py[/font].\n\n[size=5][b]Part[/b][/size]\n")

    def test_lists_nest_by_indent_and_keep_their_items_text(self):
        md = ("- **A**: one\n  more\n  - inner\n- B\n\n  B's second paragraph\n\n1. first\n2. second\n"
              "   1. sub\n\nAfter.\n")
        self.assertEqual(pr.md_to_bbcode(md),
                         "[list]\n[*][b]A[/b]: one more\n[list]\n[*]inner\n[/list]\n[*]B\nB's second paragraph\n"
                         "[/list]\n[list=1]\n[*]first\n[*]second\n[list=1]\n[*]sub\n[/list]\n[/list]\n\nAfter.\n")

    def test_links_urls_and_code_blocks(self):
        md = ("See [the guide](docs/GUIDE.md) and [UE4SS](https://x.example/32).\n\n"
              "- ffmpeg: https://ffmpeg.org/\n\n```\npython -I tools\\a.py\n```\n")
        out = pr.md_to_bbcode(md)
        self.assertIn("the guide (docs\\GUIDE.md in the download) and [url=https://x.example/32]UE4SS[/url].", out)
        self.assertIn("[*]ffmpeg: [url]https://ffmpeg.org/[/url]", out)
        self.assertIn("[code]python -I tools\\a.py[/code]", out)
        with_repo = pr.md_to_bbcode("[the guide](docs/GUIDE.md)", "https://github.com/someone/Custom-Dialogue/")
        self.assertEqual(with_repo, "[url=https://github.com/someone/Custom-Dialogue/blob/main/docs/GUIDE.md]"
                                    "the guide[/url]\n")

    def test_the_readme_converts_with_nothing_left_in_markdown(self):
        out = pr.md_to_bbcode((pr.ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertNotRegex(out, r"(?m)\*\*|\]\(|^#|`", "Markdown left over")
        self.assertEqual(out.count("[list"), out.count("[/list]"))
        self.assertIn("[size=6][b]Custom Dialogue[/b][/size]", out)


class FilesTests(unittest.TestCase):
    def test_public_files_leave_out_the_notes_and_add_the_reference_voices(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "references" / "vctk").mkdir(parents=True)
            (root / "references" / "vctk" / "p225.flac").write_bytes(b"f")
            (root / "references" / "vctk" / "notes.tmp").write_bytes(b"x")
            files = pr.public_files(root, ["README.md", "STATUS.md", "tests/test_a.py", ".gitignore", "dist/x.zip"])
            self.assertEqual(files, [".gitignore", "README.md", "references/vctk/p225.flac", "tests/test_a.py"])
            self.assertEqual(pr.nexus_files(files), ["README.md", "references/vctk/p225.flac"])
        self.assertEqual(pr.public_gitignore("bin/\nreferences/**/*.wav\nreferences/**/*.flac\ncache/\n"),
                         "bin/\ncache/\n")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_the_github_copy_replaces_its_files_keeps_its_history_and_commits_as_asked(self):
        with tempfile.TemporaryDirectory() as temp:
            root, dest = Path(temp) / "tool", Path(temp) / "gh"
            (root / "tools").mkdir(parents=True)
            (root / "README.md").write_text("# T\n", encoding="utf-8")
            (root / "VERSION").write_text("1.2.3\n", encoding="utf-8")
            (root / "tools" / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / ".gitignore").write_text("bin/\nreferences/**/*.wav\n", encoding="utf-8")
            files = [".gitignore", "README.md", "VERSION", "tools/a.py"]
            first = pr.github_copy(root, files, dest)
            self.assertEqual((first["changed"], first["committed"]), (True, False))  # staged, no name given
            self.assertEqual((dest / ".gitignore").read_text(encoding="utf-8"), "bin/\n")
            second = pr.github_copy(root, files, dest, author="The Custom Dialogue authors <cd@example.invalid>")
            self.assertTrue(second["committed"])
            log = subprocess.run(["git", "log", "--format=%an|%s"], cwd=dest, capture_output=True, text=True).stdout
            self.assertEqual(log.strip(), "The Custom Dialogue authors|Custom Dialogue 1.2.3")
            (dest / "stale.txt").write_text("old", encoding="utf-8")
            pr.github_copy(root, files[:-1], dest)  # a file the tool no longer has goes
            self.assertFalse((dest / "stale.txt").exists())
            self.assertFalse((dest / "tools" / "a.py").exists())
            self.assertTrue((dest / ".git").is_dir())
            with self.assertRaises(SystemExit):
                pr.github_copy(root, files, root / "inside")

    def test_the_nexus_upload_is_a_pointer_to_the_github_release(self):
        with tempfile.TemporaryDirectory() as temp:
            text, zipped = pr.make_pointer(Path(temp), "1.2.3", "https://github.com/someone/Tool/")
            self.assertEqual(text.name, "Custom Dialogue 1.2.3 - download from GitHub.txt")
            body = text.read_text(encoding="utf-8")
            self.assertIn("https://github.com/someone/Tool/releases/latest", body)
            self.assertIn("not a mod", body)
            self.assertEqual(zipfile.ZipFile(zipped).namelist(), [text.name])
        readme = pr.md_to_bbcode((pr.ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn(f"[url]{pr.REPO_URL}/releases/latest[/url]", readme)  # the description links the download

    def test_the_zip_has_one_top_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "tools").mkdir()
            (root / "tools" / "a.py").write_text("x", encoding="utf-8")
            z = pr.make_zip(root, ["tools/a.py"], root / "out" / "t.zip")
            self.assertEqual(zipfile.ZipFile(z).namelist(), ["Custom Dialogue/tools/a.py"])


if __name__ == "__main__":
    unittest.main()
