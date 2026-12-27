"""Prepare, inspect, upgrade, and undo Hello Neighbor's process-scoped Steam startup workaround."""

import argparse
import re


CAPABILITY_VARIABLE = "OPENSSL_ia32cap"
CAPABILITY_VALUE = ":~0x20000000"
_WRAPPER_BODY = (
    f'(if not defined {CAPABILITY_VARIABLE} set {CAPABILITY_VARIABLE}={CAPABILITY_VALUE}) & %command%'
)
LAUNCH_OPTIONS = f'cmd.exe /d /v:off /s /c "{_WRAPPER_BODY}"'

BLOCKED_MESSAGE = (
    "This field contains custom launch options. Keep them as written. "
    "This helper needs an empty field or the exact option it generates."
)
STEAM_FIELD = "Steam Library > Hello Neighbor > Properties > General > Launch Options"

_CANONICAL_PREFIX_RE = re.compile(
    r'^\s*cmd\.exe\s+/d\s+/v:off\s+/s\s+/c\s+"'
    r'\(\s*if\s+not\s+defined\s+OPENSSL_ia32cap\s+set\s+OPENSSL_ia32cap=:~0x20000000\s*\)'
    r'\s*&\s*%command%(?P<rest>.*)"\s*$',
    re.IGNORECASE,
)

_LEGACY_PREFIX_PATTERNS = (
    # Missing /v:off or /d /s flags
    re.compile(
        r'^\s*cmd(?:\.exe)?(?:\s+/[a-z:]+)*\s+/c\s+"'
        r'\(\s*if\s+not\s+defined\s+OPENSSL_ia32cap\s+set\s+OPENSSL_ia32cap=:~0x20000000\s*\)'
        r'\s*&\s*%command%(?P<rest>.*)"\s*$',
        re.IGNORECASE,
    ),
    # Unconditional set OPENSSL_ia32cap=:~0x20000000 & %command%
    re.compile(
        r'^\s*cmd(?:\.exe)?(?:\s+/[a-z:]+)*\s+/c\s+"'
        r'set\s+OPENSSL_ia32cap=:~0x20000000\s*&\s*%command%(?P<rest>.*)"\s*$',
        re.IGNORECASE,
    ),
    # Unquoted variant with set and %command%
    re.compile(
        r'^\s*set\s+OPENSSL_ia32cap=:~0x20000000\s*&\s*%command%(?P<rest>.*)\s*$',
        re.IGNORECASE,
    ),
)

_OPENSSL_MENTION_RE = re.compile(r"openssl_ia32cap", re.IGNORECASE)
_OPENSSL_ASSIGN_RE = re.compile(r"openssl_ia32cap\s*=\s*([^\s&|\"^<>()]+)", re.IGNORECASE)
_COMMAND_TOKEN_RE = re.compile(r"%command%", re.IGNORECASE)
_WRAPPER_FRAGMENT_RE = re.compile(
    r"if\s+not\s+defined\s+openssl_ia32cap|cmd(?:\.exe)?\s+[^\"']*/c\b",
    re.IGNORECASE,
)


def _check_user_args(args: str) -> tuple[str | None, list[str]]:
    """Validate custom user args for safe cmd.exe /d /v:off /s /c wrapping.

    Returns (blocking_kind, warnings). blocking_kind is None when safe to wrap.
    """
    warnings: list[str] = []
    if any(ch in args for ch in ("\r", "\n", "\0")):
        return "unsafe_user_args", ["Launch options contain newlines or null characters."]

    command_count = len(_COMMAND_TOKEN_RE.findall(args))
    if command_count:
        return "existing_command_wrapper", [
            "Launch options already contain %command%; automatic double-wrapping is disabled to avoid quoting conflicts."
        ]

    if _OPENSSL_MENTION_RE.search(args):
        assign_match = _OPENSSL_ASSIGN_RE.search(args)
        if assign_match:
            assigned = assign_match.group(1)
            if assigned in ("~0x20000000", "0x20000000"):
                return "missing_colon_openssl", [
                    f"Existing {CAPABILITY_VARIABLE} value is missing the leading colon (expected {CAPABILITY_VALUE})."
                ]
        return "conflicting_openssl", [
            f"Launch options already reference {CAPABILITY_VARIABLE}; keep or reconcile the existing setting manually."
        ]

    if "%" in args:
        return "unsafe_user_args", [
            "Launch options contain '%' which cmd.exe expands even inside double quotes."
        ]

    in_quote = False
    i = 0
    length = len(args)
    while i < length:
        ch = args[i]
        if ch == "\\":
            bs_start = i
            while i < length and args[i] == "\\":
                i += 1
            bs_count = i - bs_start
            if i < length and args[i] == '"' and bs_count % 2 == 1:
                return "unsafe_user_args", [
                    "Launch options contain an escaped quote or trailing backslash before a closing quote "
                    '(cmd.exe and CommandLineToArgvW parse \\" differently).'
                ]
            continue
        if ch == '"':
            if not in_quote:
                if i > 0 and not args[i - 1].isspace() and args[i - 1] != "=":
                    return "unsafe_user_args", [
                        "Launch options contain a mid-token opening quote (use quotes around the full argument or right after '=')."
                    ]
                in_quote = True
            else:
                if i + 1 < length and not args[i + 1].isspace():
                    return "unsafe_user_args", [
                        "Launch options contain a mid-token closing quote that can merge adjacent arguments in cmd.exe."
                    ]
                in_quote = False
            i += 1
            continue
        if not in_quote and ch in "&|<>^()":
            return "unsafe_user_args", [
                f"Launch options contain unquoted cmd.exe operator character '{ch}'; wrap manually or keep options as written."
            ]
        i += 1

    if in_quote:
        return "unsafe_user_args", ["Launch options contain an unbalanced double quote."]

    if args.rstrip().endswith("\\"):
        warnings.append(
            "Launch options end with an unquoted trailing backslash; verify arguments after launching through Steam."
        )

    return None, warnings


def _format_wrapped(user_args: str) -> str:
    cleaned = user_args.strip()
    if not cleaned:
        return LAUNCH_OPTIONS
    return f'cmd.exe /d /v:off /s /c "{_WRAPPER_BODY} {cleaned}"'


def status(existing_options: str) -> str:
    """Classify the exact launch-options text supplied by the user."""
    if existing_options == LAUNCH_OPTIONS:
        return "configured"
    if existing_options == "":
        return "available"
    return "blocked"


def inspect_options(existing_options: str) -> dict:
    """Analyze Steam Launch Options text for conflicts, quoting hazards, duplicates, and upgrades."""
    if not isinstance(existing_options, str):
        raise TypeError("existing_options must be a string")

    strict = status(existing_options)
    openssl_count = len(_OPENSSL_MENTION_RE.findall(existing_options))
    command_count = len(_COMMAND_TOKEN_RE.findall(existing_options))
    has_wrapper = openssl_count > 0 or bool(_WRAPPER_FRAGMENT_RE.search(existing_options))

    def make(
        state: str,
        kind: str,
        message: str,
        *,
        preserved_args: str | None = None,
        can_prepare: bool = False,
        can_remove: bool = False,
        can_upgrade: bool = False,
        warnings: list[str] | None = None,
        wrapper_count: int = 0,
    ) -> dict:
        return {
            "state": state,
            "strict_status": strict,
            "kind": kind,
            "has_wrapper": has_wrapper or wrapper_count > 0,
            "wrapper_count": wrapper_count,
            "has_command_token": command_count > 0,
            "command_token_count": command_count,
            "preserved_args": preserved_args,
            "can_prepare": can_prepare,
            "can_remove": can_remove,
            "can_upgrade": can_upgrade,
            "warnings": list(warnings or ()),
            "message": message,
        }

    if existing_options == "":
        return make(
            "available",
            "empty",
            "Launch Options field is empty and ready for the per-game startup patch.",
            can_prepare=True,
            can_remove=True,
        )

    if existing_options == LAUNCH_OPTIONS:
        return make(
            "configured",
            "exact",
            "Launch Options matches the exact current Kaffeins startup patch.",
            preserved_args="",
            can_prepare=True,
            can_remove=True,
            wrapper_count=1,
        )

    if existing_options.strip() == "":
        return make(
            "blocked",
            "whitespace_only",
            "Launch Options contains only whitespace. Clear the field in Steam before preparing.",
            warnings=["Unexpected whitespace-only Launch Options value detected."],
        )

    if any(ch in existing_options for ch in ("\r", "\n", "\0")):
        return make(
            "blocked",
            "unsafe_user_args",
            "Launch Options contains newlines or null characters and cannot be wrapped safely.",
            warnings=["Steam Launch Options should be a single line without control characters."],
            wrapper_count=1 if openssl_count else 0,
        )

    if command_count > 1:
        is_dup_wrapper = openssl_count > 1 or existing_options.count("if not defined") > 1
        return make(
            "blocked",
            "duplicate_wrapper" if is_dup_wrapper else "malformed_wrapper",
            "Duplicate %command% or wrapper entries detected. Remove duplicates manually before applying.",
            warnings=[
                f"Detected {command_count} %command% tokens and {openssl_count} {CAPABILITY_VARIABLE} references."
            ],
            wrapper_count=max(command_count, openssl_count),
        )

    if openssl_count > 2:
        # Note: canonical wrapper contains OPENSSL_ia32cap twice (if not defined X set X=...).
        return make(
            "blocked",
            "duplicate_wrapper",
            f"Multiple {CAPABILITY_VARIABLE} wrapper clauses detected. Clean up the field manually before applying.",
            warnings=[f"Detected {openssl_count} {CAPABILITY_VARIABLE} references in Launch Options."],
            wrapper_count=max(2, openssl_count // 2),
        )

    # Check exact canonical wrapper with optional trailing custom args.
    canonical_match = _CANONICAL_PREFIX_RE.match(existing_options)
    if canonical_match:
        rest = canonical_match.group("rest")
        if rest == "":
            # Differs only by case or whitespace from exact LAUNCH_OPTIONS -> offer upgrade/normalize.
            return make(
                "upgrade_available",
                "legacy_wrapper",
                "Startup patch matches the current logic with non-canonical casing or spacing.",
                preserved_args="",
                can_prepare=True,
                can_remove=True,
                can_upgrade=True,
                warnings=["Normalizing casing and spacing is recommended."],
                wrapper_count=1,
            )
        if not rest[:1].isspace():
            return make(
                "blocked",
                "malformed_wrapper",
                "Text is appended directly to %command% without a separating space.",
                warnings=["Add a space after %command% or remove the corrupted wrapper manually."],
                wrapper_count=1,
            )
        user_args = rest.strip()
        block_kind, warnings = _check_user_args(user_args)
        if block_kind is not None:
            return make(
                "blocked",
                "malformed_wrapper" if block_kind == "existing_command_wrapper" else block_kind,
                "Wrapper contains unsafe or conflicting trailing launch options. Review manually.",
                warnings=warnings,
                wrapper_count=1,
            )
        is_exact_prefix = existing_options == _format_wrapped(user_args)
        return make(
            "configured_with_args" if is_exact_prefix else "upgrade_available",
            "wrapped_user_args" if is_exact_prefix else "legacy_wrapper",
            (
                "Startup patch is active and preserves your existing launch arguments."
                if is_exact_prefix
                else "Startup patch wraps your launch arguments with non-canonical casing or spacing."
            ),
            preserved_args=user_args,
            can_prepare=True,
            can_remove=True,
            can_upgrade=not is_exact_prefix,
            warnings=warnings,
            wrapper_count=1,
        )

    # Check known legacy wrappers (missing /v:off, missing if not defined, etc.).
    for pattern in _LEGACY_PREFIX_PATTERNS:
        legacy_match = pattern.match(existing_options)
        if not legacy_match:
            continue
        rest = legacy_match.group("rest")
        if rest and not rest[:1].isspace():
            return make(
                "blocked",
                "malformed_wrapper",
                "Legacy wrapper has text appended directly to %command% without a space.",
                warnings=["Clean up the legacy wrapper manually before upgrading."],
                wrapper_count=1,
            )
        user_args = rest.strip()
        if user_args:
            block_kind, warnings = _check_user_args(user_args)
            if block_kind is not None:
                return make(
                    "blocked",
                    "malformed_wrapper" if block_kind == "existing_command_wrapper" else block_kind,
                    "Legacy wrapper contains unsafe or conflicting trailing options. Review manually.",
                    warnings=warnings,
                    wrapper_count=1,
                )
        else:
            warnings = []
        warnings.insert(0, "Detected an older startup wrapper format that can be upgraded safely.")
        return make(
            "upgrade_available",
            "legacy_wrapper",
            "Legacy startup wrapper detected. Upgrade to the hardened /d /v:off /s /c wrapper.",
            preserved_args=user_args,
            can_prepare=True,
            can_remove=True,
            can_upgrade=True,
            warnings=warnings,
            wrapper_count=1,
        )

    # Malformed/partial wrapper or conflicting OPENSSL_ia32cap setting.
    if openssl_count > 0:
        assign_match = _OPENSSL_ASSIGN_RE.search(existing_options)
        if assign_match and assign_match.group(1) in ("~0x20000000", "0x20000000"):
            return make(
                "blocked",
                "missing_colon_openssl",
                f"{CAPABILITY_VARIABLE} is missing the required leading colon (expected {CAPABILITY_VALUE}).",
                warnings=[
                    f"Found {CAPABILITY_VARIABLE}={assign_match.group(1)} without the leading ':'. "
                    "Keep the leading colon in ':~0x20000000'."
                ],
                wrapper_count=1,
            )
        if "if not defined" in existing_options.casefold() or "cmd" in existing_options.casefold():
            return make(
                "blocked",
                "malformed_wrapper",
                "Detected a partial or corrupted startup wrapper. Keep or clean up the field manually.",
                warnings=["Wrapper text does not match the canonical or known legacy format."],
                wrapper_count=1,
            )
        return make(
            "blocked",
            "conflicting_openssl",
            f"Launch Options already sets or references {CAPABILITY_VARIABLE}. Keep it intact or reconcile manually.",
            warnings=[f"Existing {CAPABILITY_VARIABLE} configuration conflicts with automatic wrapping."],
            wrapper_count=1,
        )

    if _WRAPPER_FRAGMENT_RE.search(existing_options):
        return make(
            "blocked",
            "existing_command_wrapper" if command_count else "malformed_wrapper",
            "Detected an existing cmd.exe wrapper. Keep it intact or reconcile manually.",
            warnings=["Automatic wrapping refuses to nest inside an existing cmd.exe /c command."],
            wrapper_count=1 if command_count else 0,
        )

    # Plain custom launch options (no Kaffeins wrapper yet).
    trimmed = existing_options.strip()
    block_kind, warnings = _check_user_args(trimmed)
    if block_kind is not None:
        return make(
            "blocked",
            block_kind,
            warnings[0] if warnings else BLOCKED_MESSAGE,
            warnings=warnings,
        )
    return make(
        "blocked",
        "custom_safe_args",
        "Custom launch options detected. Strict prepare refuses replacement, "
        "or use safe wrapping to preserve these arguments.",
        preserved_args=trimmed,
        can_prepare=True,
        can_remove=False,
        warnings=warnings,
    )


def summarize_options_status(existing_options: str | dict) -> dict:
    """Return privacy-safe option status metadata without echoing raw custom arguments."""
    info = inspect_options(existing_options) if isinstance(existing_options, str) else dict(existing_options)
    return {
        "state": str(info.get("state", "blocked")),
        "strict_status": str(info.get("strict_status", "blocked")),
        "kind": str(info.get("kind", "unknown")),
        "has_wrapper": bool(info.get("has_wrapper", False)),
        "wrapper_count": int(info.get("wrapper_count", 0) or 0),
        "has_command_token": bool(info.get("has_command_token", False)),
        "can_prepare": bool(info.get("can_prepare", False)),
        "can_remove": bool(info.get("can_remove", False)),
        "can_upgrade": bool(info.get("can_upgrade", False)),
        "warnings": [str(w) for w in info.get("warnings", ()) if isinstance(w, str)],
    }


def prepare(existing_options: str) -> str:
    """Return copyable launch options without changing the existing Steam field."""
    if status(existing_options) == "blocked":
        raise ValueError(BLOCKED_MESSAGE)
    return LAUNCH_OPTIONS


def remove(existing_options: str) -> str:
    """Return the original empty field after an exact-match check."""
    if status(existing_options) == "blocked":
        raise ValueError(BLOCKED_MESSAGE)
    return ""


def prepare_safe(existing_options: str) -> str:
    """Return wrapped launch options, preserving safe custom arguments and upgrading legacy wrappers."""
    info = inspect_options(existing_options)
    if not info["can_prepare"]:
        raise ValueError(info["message"])
    if info["kind"] in ("empty", "exact"):
        return LAUNCH_OPTIONS
    if info["kind"] == "wrapped_user_args":
        return existing_options
    return _format_wrapped(info["preserved_args"] or "")


def upgrade(existing_options: str) -> str:
    """Upgrade a known legacy or non-canonical wrapper while preserving safe user arguments."""
    info = inspect_options(existing_options)
    if info["kind"] in ("exact", "wrapped_user_args"):
        return existing_options
    if not info["can_upgrade"]:
        raise ValueError(info["message"])
    return _format_wrapped(info["preserved_args"] or "")


def remove_safe(existing_options: str) -> str:
    """Unwrap the startup patch while returning any preserved user launch arguments verbatim."""
    info = inspect_options(existing_options)
    if not info["can_remove"]:
        raise ValueError(info["message"])
    return info["preserved_args"] or ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("status", "prepare", "remove", "inspect", "prepare-safe", "remove-safe", "upgrade"),
    )
    args = parser.parse_args()
    print(f"Find the field in {STEAM_FIELD}.")
    existing = input("Paste the exact current text, or press Enter if it is empty: ")
    state = status(existing)
    try:
        if args.action == "prepare":
            options = prepare(existing)
            print("Copy this line into the field, then launch from Steam:")
            print(options)
            print("This command prepared text. Steam applies it on the next launch after you paste it.")
        elif args.action == "prepare-safe":
            options = prepare_safe(existing)
            print("Copy this line into the field, then launch from Steam:")
            print(options)
            print("This command prepared text. Steam applies it on the next launch after you paste it.")
        elif args.action == "upgrade":
            options = upgrade(existing)
            print("Copy this upgraded line into the field, then launch from Steam:")
            print(options)
        elif args.action == "remove":
            remove(existing)
            print("Clear the exact generated line in Steam. An empty field needs no changes.")
        elif args.action == "remove-safe":
            restored = remove_safe(existing)
            if restored:
                print("Replace the Launch Options field with these preserved arguments:")
                print(restored)
            else:
                print("Clear the Launch Options field in Steam. An empty field needs no changes.")
        elif args.action == "inspect":
            info = inspect_options(existing)
            print(f"State: {info['state']} ({info['kind']})")
            print(info["message"])
            for warning in info["warnings"]:
                print(f"Warning: {warning}")
        elif state == "configured":
            print("The supplied text is the generated workaround. Confirm the field in Steam before launching.")
        elif state == "available":
            print("The supplied field is empty and ready for preparation.")
        else:
            print(BLOCKED_MESSAGE)
    except ValueError as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
