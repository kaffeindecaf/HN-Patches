"""Read-only stability diagnostics and guided Steam setup for the desktop menu."""

import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from diagnostics_export import build_diagnostic_bundle, export_diagnostic_bundle
from patch_install import inspect_options, prepare_safe, remove_safe
from stability import collect, format_report


_TONE_COLORS = {
    "ready": "#ffca86",
    "ok": "#98d8a0",
    "upgrade": "#ffd27d",
    "warning": "#ffb074",
    "error": "#ff8f8f",
}


def describe_setup_state(existing_options: str) -> dict:
    """Compute headless-safe UI state for the Steam startup patch tab."""
    info = inspect_options(existing_options)
    kind = info["kind"]
    can_prepare = bool(info["can_prepare"])
    can_remove = bool(info["can_remove"])
    can_upgrade = bool(info["can_upgrade"])
    preserved = info["preserved_args"]

    if kind == "empty":
        tone = "ready"
        prepare_label = "Copy install option"
        remove_label = "Show removal steps"
    elif kind == "exact":
        tone = "ok"
        prepare_label = "Copy install option"
        remove_label = "Show removal steps"
    elif kind == "wrapped_user_args":
        tone = "ok"
        prepare_label = "Copy wrapped option"
        remove_label = "Copy restored args"
    elif kind == "legacy_wrapper":
        tone = "upgrade"
        prepare_label = "Copy upgraded option"
        remove_label = "Copy restored args" if preserved else "Show removal steps"
    elif kind == "custom_safe_args":
        tone = "warning"
        prepare_label = "Wrap & copy option"
        remove_label = "Show removal steps"
    else:
        tone = "error"
        prepare_label = "Copy install option"
        remove_label = "Show removal steps"

    warning_lines = [f"Warning: {item}" for item in info["warnings"]]
    if preserved:
        warning_lines.append(f"Preserved args: {preserved}")

    return {
        "state": info["state"],
        "kind": kind,
        "tone": tone,
        "message": info["message"],
        "warnings_text": "\n".join(warning_lines),
        "prepare_enabled": can_prepare,
        "remove_enabled": can_remove,
        "upgrade_available": can_upgrade,
        "prepare_label": prepare_label,
        "remove_label": remove_label,
        "preserved_args": preserved,
    }


def format_copy_feedback(action: str, copied: bool, *, restored_args: str = "") -> str:
    """Build clear user feedback for prepare, upgrade, and remove clipboard actions."""
    if action == "prepare":
        if copied:
            return (
                "Copied. Paste into Hello Neighbor's Launch Options in Steam, then launch through Steam. "
                "Keep this window open until you paste (Windows clears clipboard when closed)."
            )
        return (
            "Prepared below, but the clipboard is unavailable. Select the Prepared output box, "
            "press Ctrl+C, and paste into Hello Neighbor's Launch Options in Steam."
        )
    if action == "upgrade":
        if copied:
            return "Upgraded wrapper copied. Replace the Launch Options line in Steam, then relaunch."
        return "Upgraded wrapper shown below. Press Ctrl+C in Prepared output and replace the line in Steam."
    if restored_args:
        if copied:
            return "Copied your original arguments without the wrapper. Paste them into Steam Launch Options and relaunch."
        return "Original arguments shown below. Press Ctrl+C in Prepared output and paste into Steam Launch Options."
    return "In Steam, clear the matching Launch Options field and relaunch Hello Neighbor."


def format_diagnostics_error() -> str:
    """Return a safe fallback message without leaking paths or tracebacks."""
    return (
        "Could not complete the diagnostics scan. Check folder permissions and retry. "
        "No files, environment variables, or firewall rules were modified."
    )


def _safe_clipboard_copy(widget, text: str) -> bool:
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
        widget.update_idletasks()
        return True
    except tk.TclError:
        return False


def open_stability_tools(parent, *, trace_provider=None):
    """Open the Stability tools dialog (diagnostics, read-only network check, bundle export, Steam setup)."""
    dialog = tk.Toplevel(parent)
    dialog.title("Kaffeins Patches | Stability")
    dialog.geometry("760x640")
    dialog.minsize(630, 520)
    dialog.transient(parent)
    dialog.configure(bg="#2e2225")

    closing = False
    busy_diagnostics = False
    busy_export = False
    last_report: dict | None = None
    results: queue.SimpleQueue = queue.SimpleQueue()
    poll_handle = None

    panel = ttk.Frame(dialog, padding=18)
    panel.pack(fill="both", expand=True)
    ttk.Label(
        panel,
        text="Stability tools",
        font=("Georgia", 21, "bold"),
        foreground="#ffca86",
    ).pack(anchor="w")
    ttk.Label(
        panel,
        text="Read-only diagnostics and guided Steam setup. Never alters Steam files, global env vars, or firewall rules.",
        wraplength=700,
        justify="left",
    ).pack(anchor="w", pady=(2, 0))

    notebook = ttk.Notebook(panel)
    notebook.pack(fill="both", expand=True, pady=(10, 0))

    # --- Diagnostics tab ---
    diagnostics = ttk.Frame(notebook, padding=12)
    notebook.add(diagnostics, text="Diagnostics")
    report = tk.Text(
        diagnostics,
        wrap="word",
        height=14,
        padx=10,
        pady=10,
        bg="#21191b",
        fg="#f6e5cb",
        insertbackground="#f6e5cb",
        selectbackground="#82504a",
        font=("Segoe UI", 10),
        state="disabled",
        takefocus=True,
    )
    scroll = ttk.Scrollbar(diagnostics, command=report.yview)
    report.configure(yscrollcommand=scroll.set)
    diagnostics.columnconfigure(0, weight=1)
    diagnostics.rowconfigure(0, weight=1)
    report.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")

    diag_status = tk.StringVar(value="Preparing read-only diagnostics...")
    check_network_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(
        diagnostics,
        text="Include read-only network & firewall check (Windows Defender Firewall, Steam process, loopback)",
        variable=check_network_var,
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 4))

    diag_actions = ttk.Frame(diagnostics)
    diag_actions.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 4))
    refresh_button = ttk.Button(diag_actions, text="Refresh diagnostics")
    refresh_button.pack(side="left", padx=(0, 7))
    copy_report_button = ttk.Button(diag_actions, text="Copy report")
    copy_report_button.pack(side="left", padx=(0, 7))
    export_button = ttk.Button(diag_actions, text="Export bundle...")
    export_button.pack(side="left")

    ttk.Label(diagnostics, textvariable=diag_status, wraplength=660, justify="left").grid(
        row=3, column=0, columnspan=2, sticky="w", pady=(4, 0)
    )

    # --- Steam startup patch tab ---
    setup = ttk.Frame(notebook, padding=12)
    notebook.add(setup, text="Steam startup patch")
    ttk.Label(setup, text="Intel startup compatibility", font=("Segoe UI", 13, "bold")).pack(anchor="w")
    ttk.Label(
        setup,
        wraplength=640,
        justify="left",
        text=(
            "In Steam Library, right-click Hello Neighbor and open Properties, then General. "
            "Paste the current Launch Options below, or leave blank if Steam's field is empty."
        ),
    ).pack(anchor="w", pady=(6, 8))

    current = tk.StringVar()
    current_entry = ttk.Entry(setup, textvariable=current)
    current_entry.pack(fill="x")

    message = tk.StringVar()
    message_label = tk.Label(
        setup,
        textvariable=message,
        wraplength=640,
        justify="left",
        anchor="w",
        bg="#2e2225",
        fg=_TONE_COLORS["ready"],
        font=("Segoe UI", 10),
    )
    message_label.pack(fill="x", anchor="w", pady=(8, 4))

    warnings_var = tk.StringVar()
    warnings_label = tk.Label(
        setup,
        textvariable=warnings_var,
        wraplength=640,
        justify="left",
        anchor="w",
        bg="#2e2225",
        fg=_TONE_COLORS["warning"],
        font=("Segoe UI", 9),
    )
    warnings_label.pack(fill="x", anchor="w", pady=(0, 10))

    actions = ttk.Frame(setup)
    actions.pack(fill="x")
    copy_button = ttk.Button(actions, text="Copy install option", style="Primary.TButton")
    copy_button.pack(side="left", padx=(0, 7))
    undo_button = ttk.Button(actions, text="Show removal steps")
    undo_button.pack(side="left")

    ttk.Label(setup, text="Prepared output (manual Ctrl+C fallback):").pack(anchor="w", pady=(14, 4))
    prepared_output = tk.StringVar()
    output_entry = ttk.Entry(setup, textvariable=prepared_output, state="readonly")
    output_entry.pack(fill="x")

    def _set_report_text(content: str) -> None:
        if closing or not dialog.winfo_exists():
            return
        report.configure(state="normal")
        report.delete("1.0", "end")
        report.insert("1.0", content)
        report.configure(state="disabled")

    def _update_diag_buttons() -> None:
        if closing or not dialog.winfo_exists():
            return
        refresh_button.state(["disabled"] if busy_diagnostics else ["!disabled"])
        export_button.state(["disabled"] if (busy_export or busy_diagnostics) else ["!disabled"])
        copy_report_button.state(["disabled"] if last_report is None else ["!disabled"])

    def _safe_trace_snapshot():
        if trace_provider is None:
            return None
        try:
            return trace_provider()
        except Exception:
            return None

    def refresh_diagnostics() -> None:
        nonlocal busy_diagnostics
        if busy_diagnostics or closing:
            return
        busy_diagnostics = True
        include_network = bool(check_network_var.get())
        diag_status.set(
            "Running read-only diagnostics and firewall check..."
            if include_network
            else "Running read-only diagnostics..."
        )
        _update_diag_buttons()

        def worker():
            try:
                collected = collect(check_network=include_network)
                text = format_report(collected)
                results.put(("diagnostics_ok", (collected, text)))
            except Exception:
                results.put(("diagnostics_err", format_diagnostics_error()))

        threading.Thread(target=worker, daemon=True).start()

    def copy_report() -> None:
        if last_report is None or closing:
            return
        text = report.get("1.0", "end-1c")
        if _safe_clipboard_copy(dialog, text):
            diag_status.set("Safe diagnostic report copied to clipboard.")
        else:
            diag_status.set("Clipboard unavailable. Click inside the report box, select all (Ctrl+A), and press Ctrl+C.")

    def export_bundle() -> None:
        nonlocal busy_export
        if busy_export or busy_diagnostics or closing:
            return
        output_path = filedialog.asksaveasfilename(
            parent=dialog,
            title="Export privacy-scrubbed diagnostic bundle",
            defaultextension=".json",
            initialfile="kaffeins-diagnostics.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not output_path:
            return
        busy_export = True
        diag_status.set("Exporting privacy-scrubbed diagnostic bundle...")
        _update_diag_buttons()

        # Capture all Tk-owned values on the main thread before spawning worker.
        include_network = bool(check_network_var.get())
        need_refresh = last_report is None or (
            include_network and not last_report.get("network_readiness", {}).get("queried", False)
        )
        report_snapshot = None if need_refresh else last_report
        options_snapshot = current.get()
        traces_snapshot = _safe_trace_snapshot()

        def worker():
            try:
                bundle = build_diagnostic_bundle(
                    report_snapshot,
                    trace_events=traces_snapshot,
                    launch_options_status=options_snapshot if options_snapshot != "" else None,
                    check_network=include_network,
                )
                export_diagnostic_bundle(output_path, bundle)
                results.put(("export_ok", "Privacy-scrubbed diagnostic bundle exported."))
            except Exception:
                results.put(("export_err", "Could not export diagnostic bundle. Choose a writable location and retry."))

        threading.Thread(target=worker, daemon=True).start()

    def update_setup(*_) -> None:
        if closing or not dialog.winfo_exists():
            return
        ui_state = describe_setup_state(current.get())
        copy_button.configure(text=ui_state["prepare_label"])
        undo_button.configure(text=ui_state["remove_label"])
        copy_button.state(["!disabled"] if ui_state["prepare_enabled"] else ["disabled"])
        undo_button.state(["!disabled"] if ui_state["remove_enabled"] else ["disabled"])
        message.set(ui_state["message"])
        message_label.configure(fg=_TONE_COLORS.get(ui_state["tone"], _TONE_COLORS["ready"]))
        warnings_var.set(ui_state["warnings_text"])

    def copy_install() -> None:
        existing = current.get()
        ui_state = describe_setup_state(existing)
        try:
            option = prepare_safe(existing)
        except ValueError as error:
            message.set(str(error))
            message_label.configure(fg=_TONE_COLORS["error"])
            return
        prepared_output.set(option)
        copied = _safe_clipboard_copy(dialog, option)
        action = "upgrade" if ui_state["upgrade_available"] else "prepare"
        message.set(format_copy_feedback(action, copied))
        message_label.configure(fg=_TONE_COLORS["ok"] if copied else _TONE_COLORS["warning"])

    def show_removal() -> None:
        try:
            restored = remove_safe(current.get())
        except ValueError as error:
            message.set(str(error))
            message_label.configure(fg=_TONE_COLORS["error"])
            return
        prepared_output.set(restored)
        copied = _safe_clipboard_copy(dialog, restored) if restored else False
        message.set(format_copy_feedback("remove", copied, restored_args=restored))
        message_label.configure(fg=_TONE_COLORS["ok"] if (copied or not restored) else _TONE_COLORS["warning"])

    def _poll() -> None:
        nonlocal busy_diagnostics, busy_export, last_report, poll_handle
        if closing or not dialog.winfo_exists():
            return
        while True:
            try:
                kind, payload = results.get_nowait()
            except queue.Empty:
                break
            if kind == "diagnostics_ok":
                last_report, text = payload
                busy_diagnostics = False
                _set_report_text(text)
                diag_status.set("Diagnostics up to date. Paths, crash IDs, and custom env values are omitted.")
                _update_diag_buttons()
            elif kind == "diagnostics_err":
                busy_diagnostics = False
                _set_report_text(payload)
                diag_status.set("Diagnostics scan failed.")
                _update_diag_buttons()
            elif kind == "export_ok":
                busy_export = False
                diag_status.set(payload)
                _update_diag_buttons()
            elif kind == "export_err":
                busy_export = False
                diag_status.set(payload)
                _update_diag_buttons()
        poll_handle = dialog.after(80, _poll)

    def _on_destroy(event) -> None:
        nonlocal closing, poll_handle
        if event.widget is not dialog:
            return
        closing = True
        if poll_handle is not None:
            try:
                dialog.after_cancel(poll_handle)
            except tk.TclError:
                pass
            poll_handle = None

    refresh_button.configure(command=refresh_diagnostics)
    copy_report_button.configure(command=copy_report)
    export_button.configure(command=export_bundle)
    copy_button.configure(command=copy_install)
    undo_button.configure(command=show_removal)
    current.trace_add("write", update_setup)
    dialog.bind("<Destroy>", _on_destroy, add="+")

    update_setup()
    poll_handle = dialog.after(80, _poll)
    refresh_diagnostics()
    return dialog
