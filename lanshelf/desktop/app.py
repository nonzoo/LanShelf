from __future__ import annotations

import argparse
import ctypes
import queue
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import qrcode
from PIL import Image, ImageTk

from lanshelf.auth import generate_pin

from . import context_menu
from .controller import ServerController, ServerError
from .firewall import add_rule, rule_exists
from .instance import acquire, focus_existing, release
from .resources import resource_root
from .settings import DesktopSettings
from .share_ipc import ShareListener, send_share
from .tray import Tray


class DesktopApp:
    def __init__(self, root: tk.Tk, settings: DesktopSettings) -> None:
        self.root = root
        self.settings = settings
        self.controller: ServerController | None = None
        self._qr_image: ImageTk.PhotoImage | None = None
        self._actions: queue.Queue[tuple[str, object | None]] = queue.Queue()
        self._closed = False
        self.tray = Tray(
            {
                "show": lambda: self._post("show"),
                "copy_url": lambda: self._post("copy_url"),
                "show_qr": lambda: self._post("show_qr"),
                "stop": lambda: self._post("stop"),
                "quit": lambda: self._post("quit"),
            }
        )

        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.request_exit)
        self.root.after(100, self._drain_actions)
        self.tray.start()

        self._share_listener: ShareListener | None = ShareListener(
            self._queue_share
        )
        try:
            self._share_listener.start()
        except OSError:
            self._share_listener = None

    # ---------- UI ----------

    def _set_window_icon(self) -> None:
        icon = resource_root() / "assets" / "lanshelf.ico"
        if icon.is_file():
            try:
                self.root.iconbitmap(default=str(icon))
            except tk.TclError:
                pass

    def _build(self) -> None:
        self.root.title("LanShelf")
        self._set_window_icon()
        self.root.geometry("560x760")
        self.root.minsize(480, 680)

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="LanShelf", font=("Segoe UI", 20, "bold")).pack(
            anchor="w"
        )
        ttk.Label(frame, text="Share a folder with your phone over Wi-Fi.").pack(
            anchor="w", pady=(0, 12)
        )

        folder_row = ttk.Frame(frame)
        folder_row.pack(fill="x")
        self.folder_var = tk.StringVar(value=self.settings.root)
        ttk.Entry(folder_row, textvariable=self.folder_var).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(folder_row, text="Browse…", command=self.choose_folder).pack(
            side="left", padx=(8, 0)
        )

        self.start_button = ttk.Button(
            frame, text="Start server", command=self.toggle_server
        )
        self.start_button.pack(fill="x", pady=12)

        self.status_var = tk.StringVar(value="Stopped")
        ttk.Label(frame, textvariable=self.status_var, wraplength=500).pack(
            anchor="w"
        )

        url_row = ttk.Frame(frame)
        url_row.pack(fill="x", pady=(12, 0))
        ttk.Label(url_row, text="URL:").pack(side="left")
        self.url_var = tk.StringVar(value="—")
        ttk.Entry(url_row, textvariable=self.url_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=8
        )
        ttk.Button(url_row, text="Copy", command=self.copy_url).pack(side="left")

        pin_row = ttk.Frame(frame)
        pin_row.pack(fill="x", pady=(8, 0))
        ttk.Label(pin_row, text="PIN:").pack(side="left")
        self.pin_var = tk.StringVar(value="——————")
        ttk.Label(
            pin_row, textvariable=self.pin_var, font=("Consolas", 16, "bold")
        ).pack(side="left", padx=(0, 8))
        ttk.Button(pin_row, text="Copy", command=self.copy_pin).pack(side="left")
        ttk.Button(pin_row, text="Regenerate", command=self.regenerate_pin).pack(
            side="left", padx=(8, 0)
        )

        # Reserve the footer and help text before packing the expanding QR
        # area, otherwise a large QR image pushes them below the window.
        footer = ttk.Frame(frame)
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Quit", command=self.request_exit).pack(side="right")
        ttk.Button(footer, text="Settings…", command=self.open_settings).pack(
            side="right", padx=(0, 8)
        )
        ttk.Button(footer, text="Logs…", command=self.open_logs).pack(
            side="right", padx=(0, 8)
        )
        ttk.Button(footer, text="Firewall…", command=self.check_firewall).pack(
            side="right", padx=(0, 8)
        )

        help_text = (
            "1. Connect your phone to the same Wi-Fi.\n"
            "2. Scan the QR code, or open the URL above.\n"
            "3. Enter the PIN if the phone asks for it."
        )
        ttk.Label(frame, text=help_text, justify="left").pack(
            side="bottom", anchor="w", pady=(0, 8)
        )

        qr_frame = ttk.LabelFrame(frame, text="Scan to connect", padding=8)
        qr_frame.pack(fill="both", expand=True, pady=12)
        self.qr_label = ttk.Label(
            qr_frame, text="Start the server to show a QR code", anchor="center"
        )
        self.qr_label.pack(fill="both", expand=True)
        ttk.Button(qr_frame, text="Refresh QR code", command=self.refresh_qr).pack(
            pady=(8, 0)
        )

    # ---------- server ----------

    def toggle_server(self) -> None:
        if self.controller and self.controller.running:
            self.stop_server()
        else:
            self.start_server()

    def start_server(self) -> None:
        raw = self.folder_var.get().strip()
        if not raw:
            messagebox.showwarning("LanShelf", "Choose a folder to share first.")
            return
        folder = Path(raw).expanduser()
        if not folder.is_dir():
            messagebox.showerror("LanShelf", f"Folder not found:\n{folder}")
            return

        controller = ServerController(
            folder,
            port=self.settings.port,
            max_transfers=self.settings.max_transfers,
            uploads_enabled=self.settings.uploads_enabled,
        )
        try:
            url = controller.start()
        except ServerError as exc:
            messagebox.showerror("LanShelf", f"Could not start the server:\n{exc}")
            return

        self.controller = controller
        self.settings.root = str(folder)
        self.settings.port = controller.port
        self.settings.save()
        self.folder_var.set(str(folder))
        self.url_var.set(url)
        self.pin_var.set(controller.pin)
        self.start_button.configure(text="Stop server")
        self.status_var.set(f"Running on {url}")
        self.refresh_qr()

    def stop_server(self) -> None:
        if self.controller is not None:
            self.controller.stop()
            self.controller = None
        self.start_button.configure(text="Start server")
        self.status_var.set("Stopped")
        self.url_var.set("—")
        self.pin_var.set("——————")
        self._qr_image = None
        self.qr_label.configure(image="", text="Start the server to show a QR code")

    # ---------- actions ----------

    def choose_folder(self) -> None:
        if self.controller and self.controller.running:
            if not messagebox.askyesno(
                "LanShelf", "Stop the server and choose a different folder?"
            ):
                return
            self.stop_server()
        chosen = filedialog.askdirectory(
            initialdir=self.folder_var.get() or str(Path.home())
        )
        if chosen:
            self.folder_var.set(chosen)

    def offer_share(self, path: Path) -> None:
        folder = path.expanduser()
        if not folder.is_dir():
            messagebox.showerror(
                "LanShelf", f"Folder not found:\n{folder}"
            )
            return

        controller = self.controller
        if controller is not None and controller.running:
            if controller.root == folder:
                self._show_window()
                return
            if not messagebox.askyesno(
                "LanShelf",
                f"Switch the shared folder to:\n{folder}?",
            ):
                self._show_window()
                return
            self.stop_server()

        self.folder_var.set(str(folder))
        self.start_server()
        self._show_window()

    def copy_url(self) -> None:
        if self.controller and self.controller.running:
            self._copy(self.controller.url())

    def copy_pin(self) -> None:
        pin = self.pin_var.get()
        if pin and set(pin) != {"—"}:
            self._copy(pin)

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("Copied to clipboard")

    def regenerate_pin(self) -> None:
        if not self.controller or not self.controller.running:
            return
        if not messagebox.askyesno(
            "LanShelf",
            "Generate a new PIN? Phones already connected will be signed out.",
        ):
            return
        pin = generate_pin()
        self.controller.set_pin(pin)
        self.pin_var.set(pin)
        self.refresh_qr()
        self.status_var.set("PIN changed; previous sessions signed out")

    def refresh_qr(self) -> None:
        if not self.controller or not self.controller.running:
            return
        try:
            url = self.controller.pair_url()
            image = qrcode.make(url).resize((200, 200), Image.Resampling.NEAREST)
            self._qr_image = ImageTk.PhotoImage(image)
        except Exception as exc:  # A broken QR must not kill the window.
            messagebox.showerror("LanShelf", f"Could not create the QR code:\n{exc}")
            return
        self.qr_label.configure(image=self._qr_image, text="")

    # ---------- extras ----------

    def check_firewall(self) -> None:
        if rule_exists():
            messagebox.showinfo("LanShelf", "A LanShelf firewall rule already exists.")
            return
        if not messagebox.askyesno(
            "LanShelf",
            "Allow LanShelf through the Windows firewall on private networks?",
        ):
            return
        if add_rule():
            messagebox.showinfo(
                "LanShelf",
                "Firewall rule added. If Windows asked for permission, choose Allow.",
            )
        else:
            messagebox.showwarning("LanShelf", "The firewall rule was not added.")

    def open_settings(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("LanShelf settings")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        port_var = tk.StringVar(value=str(self.settings.port))
        transfers_var = tk.StringVar(value=str(self.settings.max_transfers))
        uploads_var = tk.BooleanVar(value=self.settings.uploads_enabled)

        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Port").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Spinbox(body, from_=1024, to=65535, textvariable=port_var, width=8).grid(
            row=0, column=1, sticky="w"
        )
        ttk.Label(body, text="Max transfers").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(
            body, from_=1, to=20, textvariable=transfers_var, width=8
        ).grid(row=1, column=1, sticky="w")
        ttk.Checkbutton(body, text="Allow uploads", variable=uploads_var).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=4
        )

        def apply() -> None:
            try:
                port = int(port_var.get())
                transfers = int(transfers_var.get())
            except ValueError:
                messagebox.showerror(
                    "LanShelf", "Port and transfers must be numbers.", parent=dialog
                )
                return
            if not 1024 <= port <= 65535 or not 1 <= transfers <= 20:
                messagebox.showerror(
                    "LanShelf",
                    "Port must be 1024-65535 and transfers 1-20.",
                    parent=dialog,
                )
                return
            self.settings.port = port
            self.settings.max_transfers = transfers
            self.settings.uploads_enabled = uploads_var.get()
            self.settings.save()
            if self.controller and self.controller.running:
                messagebox.showinfo(
                    "LanShelf",
                    "Settings saved. Restart the server to apply them.",
                    parent=dialog,
                )
            dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(
            side="left", padx=4
        )
        ttk.Button(buttons, text="Save", command=apply).pack(side="left")

    def open_logs(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("LanShelf log")
        dialog.transient(self.root)
        dialog.geometry("640x380")

        buttons = ttk.Frame(dialog, padding=(12, 0, 12, 12))
        buttons.pack(side="bottom", fill="x")

        body = ttk.Frame(dialog, padding=(12, 12, 12, 8))
        body.pack(fill="both", expand=True)
        text = tk.Text(body, wrap="none", height=14, state="disabled")
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        def refresh() -> None:
            entries = self.controller.logs() if self.controller else []
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("end", "\n".join(entries) if entries else "No log entries yet.")
            text.see("end")
            text.configure(state="disabled")

        def clear() -> None:
            if self.controller is not None:
                self.controller.clear_logs()
            refresh()

        def tick() -> None:
            if not dialog.winfo_exists():
                return
            refresh()
            dialog.after(1000, tick)

        ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side="right")
        ttk.Button(buttons, text="Refresh", command=refresh).pack(
            side="right", padx=(0, 8)
        )
        ttk.Button(buttons, text="Clear", command=clear).pack(
            side="right", padx=(0, 8)
        )

        refresh()
        dialog.after(1000, tick)

    # ---------- lifecycle ----------

    def _post(self, action: str, payload: object | None = None) -> None:
        self._actions.put((action, payload))

    def _drain_actions(self) -> None:
        try:
            while not self._closed:
                action, payload = self._actions.get_nowait()
                self._handle_action(action, payload)
        except queue.Empty:
            pass
        if not self._closed:
            self.root.after(100, self._drain_actions)

    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _queue_share(self, path: Path) -> None:
        self._post("share", path)

    def _handle_action(
        self, action: str, payload: object | None = None
    ) -> None:
        if action == "show":
            self._show_window()
        elif action == "copy_url":
            self.copy_url()
        elif action == "show_qr":
            self._show_window()
            self.refresh_qr()
        elif action == "share":
            if isinstance(payload, Path):
                self.offer_share(payload)
        elif action == "stop":
            self.stop_server()
        elif action == "quit":
            self.request_exit()

    def request_exit(self) -> None:
        if self._closed:
            return
        if not messagebox.askyesno(
            "Exit LanShelf", "Are you sure you want to exit LanShelf?"
        ):
            return
        self._closed = True
        self.tray.stop()
        if self._share_listener is not None:
            self._share_listener.stop()
            self._share_listener = None
        self.stop_server()
        self.root.destroy()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="LanShelf",
        description="Share a folder with your phone over Wi-Fi.",
    )
    parser.add_argument(
        "--share",
        metavar="DIR",
        help=(
            "folder to share; if LanShelf is already running, "
            "switch to it"
        ),
    )
    menu = parser.add_mutually_exclusive_group()
    menu.add_argument(
        "--install-menu",
        action="store_true",
        help="add 'Share with LanShelf' to Explorer's folder menu",
    )
    menu.add_argument(
        "--remove-menu",
        action="store_true",
        help="remove the Explorer folder menu entries",
    )
    parser.add_argument(
        "--with-drive-menu",
        action="store_true",
        help="with --install-menu, also add the drive-root menu",
    )
    return parser.parse_args(argv)


def resolve_share_folder(raw: str) -> Path:
    if not raw.strip():
        raise ValueError("No folder was supplied.")
    try:
        folder = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"Folder not found: {raw}") from exc
    if not folder.is_dir():
        raise ValueError(f"Not a folder: {folder}")
    return folder


def _show_error(message: str) -> None:
    if sys.stderr is not None and not getattr(sys, "frozen", False):
        try:
            print(f"error: {message}", file=sys.stderr)
            return
        except OSError:
            pass
    ctypes.windll.user32.MessageBoxW(None, message, "LanShelf", 0x10)


def _report(message: str) -> None:
    if sys.stderr is None:
        return
    try:
        print(f"error: {message}", file=sys.stderr)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.install_menu:
        try:
            context_menu.install(
                include_drives=args.with_drive_menu
            )
        except OSError as exc:
            _report(f"could not add the Explorer menu: {exc}")
            return 1
        return 0

    if args.remove_menu:
        try:
            context_menu.uninstall()
        except OSError as exc:
            _report(f"could not remove the Explorer menu: {exc}")
            return 1
        return 0

    folder: Path | None = None
    if args.share is not None:
        try:
            folder = resolve_share_folder(args.share)
        except ValueError as exc:
            _show_error(str(exc))
            return 2

    handle = acquire()
    if handle is None:
        if folder is not None:
            try:
                accepted = send_share(folder)
            except ValueError as exc:
                _show_error(str(exc))
                return 2
            if accepted:
                return 0
            focus_existing()
            _show_error(
                "LanShelf is already running but did not accept "
                "the folder.\nClose LanShelf from the tray and "
                "try again."
            )
            return 1
        focus_existing()
        return 0

    try:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        settings = DesktopSettings.load()
        root = tk.Tk()
        app = DesktopApp(root, settings)
        if folder is not None:
            root.after(
                0, lambda target=folder: app.offer_share(target)
            )
        root.mainloop()
        return 0
    finally:
        release(handle)