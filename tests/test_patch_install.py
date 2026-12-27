"""Tests for the reversible Steam launch-options helper."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from patch_install import (
    CAPABILITY_VALUE,
    CAPABILITY_VARIABLE,
    LAUNCH_OPTIONS,
    inspect_options,
    prepare,
    prepare_safe,
    remove,
    remove_safe,
    status,
    summarize_options_status,
    upgrade,
)


class PatchInstallTests(unittest.TestCase):
    def test_exact_preparation_and_removal(self):
        self.assertEqual(status(""), "available")
        self.assertEqual(prepare(""), LAUNCH_OPTIONS)
        self.assertEqual(status(LAUNCH_OPTIONS), "configured")
        self.assertEqual(prepare(LAUNCH_OPTIONS), LAUNCH_OPTIONS)
        self.assertEqual(remove(LAUNCH_OPTIONS), "")
        self.assertEqual(remove(""), "")

    def test_custom_values_block_changes(self):
        for existing in ("-windowed", " ", LAUNCH_OPTIONS + " -windowed"):
            with self.subTest(existing=existing):
                self.assertEqual(status(existing), "blocked")
                with self.assertRaises(ValueError):
                    prepare(existing)
                with self.assertRaises(ValueError):
                    remove(existing)

    def test_safe_wrap_idempotency_and_undo_preserve_user_args(self):
        for args in (
            "-windowed",
            "-windowed -ResX=1280 -ResY=720",
            r'-savedir="C:\My Saves"',
            r'-savedir="C:\My Saves\\"',
            '-tag="a&b" -label="(x86)"',
            "-bang=hi!there!",
        ):
            with self.subTest(args=args):
                wrapped = prepare_safe(args)
                self.assertIn(args, wrapped)
                self.assertEqual(prepare_safe(wrapped), wrapped)
                info = inspect_options(wrapped)
                self.assertEqual(info["state"], "configured_with_args")
                self.assertEqual(info["preserved_args"], args)
                self.assertEqual(remove_safe(wrapped), args)
                # Strict status stays conservative for non-exact LAUNCH_OPTIONS.
                self.assertEqual(status(wrapped), "blocked")

    def test_trailing_unquoted_backslash_warns_and_preserves(self):
        args = r"-dir=C:\Foo\\"
        info = inspect_options(args)
        self.assertEqual(info["kind"], "custom_safe_args")
        self.assertTrue(info["can_prepare"])
        self.assertTrue(any("backslash" in w.casefold() for w in info["warnings"]))
        wrapped = prepare_safe(args)
        self.assertEqual(remove_safe(wrapped), args)

    def test_conflict_and_quoting_hazard_detection(self):
        cases = {
            "whitespace": ("   ", "whitespace_only"),
            "escaped_quote_trailing_bs": (r'-dir="C:\My Dir\" -windowed', "unsafe_user_args"),
            "unbalanced_quote": ('-title="hello', "unsafe_user_args"),
            "unquoted_ampersand": ("-windowed & calc", "unsafe_user_args"),
            "unquoted_pipe": ("-windowed | more", "unsafe_user_args"),
            "unquoted_caret": ("-windowed ^ -log", "unsafe_user_args"),
            "unquoted_paren": ("-name=(x86)", "unsafe_user_args"),
            "percent_expansion": ('-dir="%TEMP%"', "unsafe_user_args"),
            "newline": ("-windowed\n-log", "unsafe_user_args"),
            "duplicate_wrapper": (f"{LAUNCH_OPTIONS} {LAUNCH_OPTIONS}", "duplicate_wrapper"),
            "duplicate_openssl_clause": (
                'cmd.exe /d /v:off /s /c "(if not defined OPENSSL_ia32cap set OPENSSL_ia32cap=:~0x20000000) & '
                '(if not defined OPENSSL_ia32cap set OPENSSL_ia32cap=:~0x20000000) & %command%"',
                "duplicate_wrapper",
            ),
            "appended_after_wrapper": (LAUNCH_OPTIONS + " -windowed", "malformed_wrapper"),
            "glued_after_command": (
                LAUNCH_OPTIONS[:-1] + '-windowed"',
                "malformed_wrapper",
            ),
            "existing_command_wrapper": ('"C:\\tool\\wrap.exe" %command% -windowed', "existing_command_wrapper"),
            "missing_colon": ("OPENSSL_ia32cap=~0x20000000", "missing_colon_openssl"),
            "conflicting_openssl": ("OPENSSL_ia32cap=:~0x10000000", "conflicting_openssl"),
            "mid_token_quotes": ('-a" "-b', "unsafe_user_args"),
            "wrapped_mid_token_quotes": (LAUNCH_OPTIONS[:-1] + ' -a" "-b"', "unsafe_user_args"),
        }
        for label, (value, expected_kind) in cases.items():
            with self.subTest(case=label):
                info = inspect_options(value)
                self.assertEqual(info["kind"], expected_kind)
                self.assertFalse(info["can_prepare"])
                self.assertFalse(info["can_remove"])
                with self.assertRaises(ValueError):
                    prepare_safe(value)
                with self.assertRaises(ValueError):
                    remove_safe(value)

    def test_legacy_wrapper_upgrade_and_removal(self):
        legacy_cases = [
            (
                'cmd.exe /c "set OPENSSL_ia32cap=:~0x20000000 & %command%"',
                LAUNCH_OPTIONS,
                "",
            ),
            (
                'cmd.exe /c "(if not defined OPENSSL_ia32cap set OPENSSL_ia32cap=:~0x20000000) & %command% -windowed"',
                prepare_safe("-windowed"),
                "-windowed",
            ),
            (
                'cmd /d /v:on /s /c "(if not defined OPENSSL_ia32cap set OPENSSL_ia32cap=:~0x20000000) & %command%"',
                LAUNCH_OPTIONS,
                "",
            ),
            (
                'set OPENSSL_ia32cap=:~0x20000000 & %command% -log',
                prepare_safe("-log"),
                "-log",
            ),
        ]
        for legacy, expected_upgraded, expected_removed in legacy_cases:
            with self.subTest(legacy=legacy):
                info = inspect_options(legacy)
                self.assertEqual(info["state"], "upgrade_available")
                self.assertEqual(info["kind"], "legacy_wrapper")
                self.assertTrue(info["can_upgrade"])
                self.assertEqual(upgrade(legacy), expected_upgraded)
                self.assertEqual(prepare_safe(legacy), expected_upgraded)
                self.assertEqual(remove_safe(legacy), expected_removed)

    def test_summarize_options_status_omits_raw_user_args(self):
        summary = summarize_options_status("-windowed -token=SECRET_VALUE")
        self.assertNotIn("preserved_args", summary)
        self.assertNotIn("SECRET_VALUE", json.dumps(summary))

    @unittest.skipUnless(os.name == "nt", "Windows cmd.exe integration test")
    def test_launch_command_preserves_arguments_and_scopes_environment(self):
        with tempfile.TemporaryDirectory(prefix="hn (x86) launch ") as directory:
            child = Path(directory) / "child script.py"
            child.write_text(
                'import json, os, sys\n'
                'print(json.dumps([os.environ["OPENSSL_ia32cap"], sys.argv[1:]]))\n'
                'sys.exit(19)\n',
                encoding="utf-8",
            )
            arguments = ["Hello Neighbor", "-windowed", "-bang=hi!"]
            argv = subprocess.list2cmdline([str(child), *arguments])
            command = LAUNCH_OPTIONS.replace("%command%", f'"{sys.executable}" {argv}')
            original = os.environ.get(CAPABILITY_VARIABLE)
            for value in (None, ":~0x10000000"):
                with self.subTest(inherited=value):
                    env = os.environ.copy()
                    if value is None:
                        env.pop(CAPABILITY_VARIABLE.upper(), None)
                    else:
                        env[CAPABILITY_VARIABLE.upper()] = value
                    completed = subprocess.run(
                        command, env=env, capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(completed.returncode, 19, completed.stderr)
                    self.assertEqual(json.loads(completed.stdout), [value or CAPABILITY_VALUE, arguments])
            self.assertEqual(os.environ.get(CAPABILITY_VARIABLE), original)

    @unittest.skipUnless(os.name == "nt", "Windows cmd.exe integration test")
    def test_prepare_safe_wrapped_custom_args_execute_accurately(self):
        with tempfile.TemporaryDirectory(prefix="hn wrap (x86) ") as directory:
            child = Path(directory) / "echo args.py"
            child.write_text(
                'import json, os, sys\n'
                'print(json.dumps([os.environ["OPENSSL_ia32cap"], sys.argv[1:]]))\n',
                encoding="utf-8",
            )
            wrapped = prepare_safe(r'-windowed -savedir="C:\My Saves" -tag="a&b" -bang=hi!there!')
            command = wrapped.replace("%command%", f'"{sys.executable}" "{child}"')
            env = {k: v for k, v in os.environ.items() if k.casefold() != CAPABILITY_VARIABLE.casefold()}
            completed = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(
                json.loads(completed.stdout),
                [CAPABILITY_VALUE, ["-windowed", r"-savedir=C:\My Saves", "-tag=a&b", "-bang=hi!there!"]],
            )
