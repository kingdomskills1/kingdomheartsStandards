"""Window for appending Word documents to a selected destination document."""

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import pythoncom
import pywintypes
import win32com.client


WD_ALERTS_NONE = 0


class AppendDocumentManager:
    def __init__(self, root, destination_path):
        self.root = root
        self.destination_path = Path(destination_path)
        self.source_folder = tk.StringVar()
        self.source_files = []

        self.root.title("Append Documents")
        self.root.geometry("720x480")
        self.root.minsize(620, 420)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self._build_ui()
        self._restore_manager_focus()

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        ttk.Label(
            main,
            text="Append Documents",
            font=("Segoe UI", 17, "bold"),
        ).pack(anchor="w")

        destination_frame = ttk.LabelFrame(main, text="Destination document", padding=10)
        destination_frame.pack(fill="x", pady=(10, 12))
        ttk.Entry(
            destination_frame,
            textvariable=tk.StringVar(value=str(self.destination_path)),
            state="readonly",
        ).pack(fill="x")

        folder_frame = ttk.LabelFrame(main, text="Source folder", padding=10)
        folder_frame.pack(fill="x", pady=(0, 12))
        folder_row = ttk.Frame(folder_frame)
        folder_row.pack(fill="x")
        ttk.Entry(folder_row, textvariable=self.source_folder).pack(
            side="left", fill="x", expand=True, padx=(0, 6)
        )
        ttk.Button(folder_row, text="Choose Folder", command=self.choose_folder).pack(side="left")

        files_frame = ttk.LabelFrame(
            main,
            text="Source documents (Ctrl or Shift may be used for multiple selections)",
            padding=10,
        )
        files_frame.pack(fill="both", expand=True, pady=(0, 12))

        list_row = ttk.Frame(files_frame)
        list_row.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(list_row, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.files_list = tk.Listbox(
            list_row,
            selectmode=tk.EXTENDED,
            exportselection=False,
            yscrollcommand=scrollbar.set,
        )
        self.files_list.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.files_list.yview)

        self.status = tk.StringVar(value="Choose a source folder and select one or more documents.")
        ttk.Label(main, textvariable=self.status, foreground="#145a32", wraplength=680).pack(
            anchor="w", pady=(0, 8)
        )
        ttk.Button(main, text="Append Selected Documents", command=self.append_documents).pack(
            anchor="e"
        )

        if self.destination_path.parent.is_dir():
            self.source_folder.set(str(self.destination_path.parent))
            self.load_folder(self.destination_path.parent)

    def close(self):
        self.root.destroy()

    def choose_folder(self):
        folder = filedialog.askdirectory(
            parent=self.root,
            title="Choose source folder",
        )
        if folder:
            self.source_folder.set(folder)
            self.load_folder(Path(folder))
        self._restore_manager_focus()

    def load_folder(self, folder):
        self.files_list.delete(0, tk.END)
        self.source_files = []
        if not folder.is_dir():
            self.status.set("The selected folder does not exist.")
            return

        for path in sorted(folder.glob("*.docx"), key=lambda item: item.name.lower()):
            if path.name.startswith("~$"):
                continue
            if path.resolve() == self.destination_path.resolve():
                continue
            self.source_files.append(path)
            self.files_list.insert(tk.END, path.name)

        self.status.set(
            f"{len(self.source_files)} source document(s) available."
        )

    def append_documents(self):
        selections = self.files_list.curselection()
        if not selections:
            messagebox.showwarning(
                "No documents selected",
                "Select at least one source document.",
                parent=self.root,
            )
            self._restore_manager_focus()
            return

        source_paths = [self.source_files[index] for index in selections]
        self.status.set("Appending documents...")
        self.root.update_idletasks()

        try:
            self._append_with_word(source_paths)
        except Exception as exc:
            messagebox.showerror("Append failed", str(exc), parent=self.root)
            self.status.set("Append failed.")
        else:
            names = ", ".join(path.name for path in source_paths)
            self.status.set(f"Successfully appended: {names}")
            messagebox.showinfo(
                "Append completed",
                f"Appended {len(source_paths)} document(s) to:\n{self.destination_path}",
                parent=self.root,
            )
        finally:
            self._restore_manager_focus()

    def _append_with_word(self, source_paths):
        pythoncom.CoInitialize()
        word = None
        try:
            try:
                word = win32com.client.GetActiveObject("Word.Application")
            except pywintypes.com_error:
                word = win32com.client.Dispatch("Word.Application")
            word.Visible = True
            word.DisplayAlerts = WD_ALERTS_NONE

            destination = self._open_document(word, self.destination_path)

            for index, source in enumerate(source_paths):
                target = destination.Range(destination.Content.End - 1, destination.Content.End - 1)
                if index > 0:
                    target.InsertBefore("\r")
                target.InsertFile(str(source.resolve()))

            destination.Save()
        finally:
            pythoncom.CoUninitialize()

    def _open_document(self, word, path):
        full_path = str(path.resolve())
        for index in range(1, word.Documents.Count + 1):
            document = word.Documents(index)
            try:
                if os.path.abspath(document.FullName).lower() == os.path.abspath(full_path).lower():
                    return document
            except (AttributeError, pywintypes.com_error):
                pass
        return word.Documents.Open(full_path)

    def _restore_manager_focus(self):
        if not self.root.winfo_exists():
            return
        self.root.after_idle(self._restore_manager_focus_now)

    def _restore_manager_focus_now(self):
        if not self.root.winfo_exists():
            return
        self.root.lift()
        self.root.focus_force()
