"""
Word Copy & Paste Manager
Windows desktop utility for copying complete Word documents or selected content
while preserving Word formatting through Microsoft Word COM automation.

Requirements:
    Windows
    Microsoft Word (desktop)
    Python 3.10+
    pywin32  (install with: py -m pip install pywin32)

Run:
    py word_copy_paste_manager.py
"""

import os
import re
import time
import uuid
import zipfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from xml.dom import minidom
import pythoncom
import pywintypes
import win32com.client


WD_COLLAPSE_END = 0
WD_COLLAPSE_START = 1
WD_ALERTS_NONE = 0
RPC_E_CALL_REJECTED = -2147418111


def _filename_sort_key(path):
    return [
        int(part) if part.isdigit() else part.casefold()
        for part in re.split(r"(\d+)", os.path.basename(path))
    ]


class WordCopyPasteManager:
    def __init__(self, root):
        self.root = root
        self.root.title("Word Copy & Paste Manager")
        self.root.geometry("690x530")
        self.root.minsize(630, 490)

        self.source_path = tk.StringVar()
        self.source_paths = []
        self._source_documents_to_close = []
        self.destination_path = tk.StringVar()
        self.insert_position = tk.StringVar(value="end")
        self.status = tk.StringVar(value="Ready. Open the source and destination documents in Microsoft Word.")

        self._build_ui()

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="Word Copy & Paste Manager",
                  font=("Segoe UI", 17, "bold")).pack(anchor="w")
        ttk.Label(
            main,
            text="Transfer complete documents or selected Word content using Microsoft Word's own formatting engine.",
            wraplength=640
        ).pack(anchor="w", pady=(4, 14))

        files = ttk.LabelFrame(main, text="Document paths (used for whole-document copying)", padding=10)
        files.pack(fill="x", pady=(0, 12))

        self._source_file_row(files)
        self._file_row(files, "Destination:", self.destination_path, self._browse_destination)

        placement = ttk.LabelFrame(main, text="Where to insert copied content", padding=10)
        placement.pack(fill="x", pady=(0, 12))
        ttk.Radiobutton(placement, text="At the end of the destination document",
                        variable=self.insert_position, value="end").pack(anchor="w")
        ttk.Radiobutton(placement, text="At the current cursor in the destination document (if already open)",
                        variable=self.insert_position, value="cursor").pack(anchor="w")

        whole = ttk.LabelFrame(main, text="1. Copy an entire document", padding=10)
        whole.pack(fill="x", pady=(0, 12))
        ttk.Label(
            whole,
            text="Select one or more Word documents, or choose a folder. Documents are inserted in filename order, "
                 "including their paragraphs, headings, lists, tables and pictures."
        ).pack(anchor="w")
        ttk.Button(whole, text="Copy Entire Document(s)", command=self.copy_entire_document).pack(
            anchor="w", pady=(8, 0)
        )

        selected = ttk.LabelFrame(main, text="2. Copy selected content", padding=10)
        selected.pack(fill="x", pady=(0, 12))
        ttk.Label(
            selected,
            text="In Word, select the text/paragraphs (including the list items), then click this button. "
                 "The selection is copied with its Word formatting."
        ).pack(anchor="w")
        ttk.Button(selected, text="Copy Current Word Selection to Destination",
                   command=self.copy_selection).pack(anchor="w", pady=(8, 0))

        notes = (
            "Important:\n"
            "• Keep Microsoft Word open while using this program.\n"
            "• For selected content, select it in the source document in Word before clicking the button.\n"
            "• The destination document is saved after a successful transfer.\n"
            "• Whole-document copies preserve numbered-list restart points in .docx and .docm files.\n"
            "• Multiple source documents are inserted in filename order; folder selection includes Word files "
            "directly inside that folder.\n"
            "• The program does not overwrite the source document."
        )
        ttk.Label(main, text=notes, justify="left", foreground="#444",
                  wraplength=640).pack(anchor="w", pady=(0, 10))

        status_frame = ttk.Frame(main)
        status_frame.pack(fill="x", side="bottom")
        ttk.Separator(status_frame).pack(fill="x", pady=(4, 8))
        ttk.Label(status_frame, textvariable=self.status, wraplength=640,
                  foreground="#145a32").pack(anchor="w")

    def _file_row(self, parent, label, variable, command):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=label, width=18).pack(side="left")
        ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="Browse…", command=command).pack(side="left")

    def _source_file_row(self, parent):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="Source document(s):", width=18).pack(side="left")
        ttk.Entry(row, textvariable=self.source_path).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="Choose Files…", command=self._browse_source).pack(side="left")
        ttk.Button(row, text="Choose Folder…", command=self._browse_source_folder).pack(
            side="left", padx=(4, 0)
        )

    def _browse_source(self):
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="Select source Word document(s)",
            filetypes=[("Word documents", "*.docx;*.doc;*.docm"), ("All files", "*.*")]
        )
        if paths:
            extensions = {".doc", ".docm", ".docx"}
            unsupported = [path for path in paths if os.path.splitext(path)[1].lower() not in extensions]
            if unsupported:
                messagebox.showerror(
                    "Unsupported source file",
                    "Choose only .doc, .docx, or .docm files.",
                    parent=self.root,
                )
            else:
                self.source_paths = sorted(paths, key=_filename_sort_key)
            self.source_path.set("; ".join(self.source_paths))
        self._restore_manager_focus()

    def _browse_source_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="Select folder of Word documents")
        if folder:
            extensions = {".doc", ".docm", ".docx"}
            try:
                self.source_paths = sorted(
                    (
                        os.path.join(folder, name)
                        for name in os.listdir(folder)
                        if os.path.splitext(name)[1].lower() in extensions
                        and not name.startswith("~$")
                        and os.path.isfile(os.path.join(folder, name))
                    ),
                    key=_filename_sort_key,
                )
            except OSError as exc:
                self.source_paths = []
                self.source_path.set("")
                messagebox.showerror(
                    "Could not read folder",
                    f"The selected folder could not be read.\n\nDetails: {exc}",
                    parent=self.root,
                )
            else:
                if not self.source_paths:
                    self.source_path.set("")
                    messagebox.showwarning(
                        "No Word documents",
                        "The selected folder does not contain any .doc, .docx, or .docm files.",
                        parent=self.root,
                    )
                else:
                    self.source_path.set(f"{folder} ({len(self.source_paths)} Word document(s))")
        self._restore_manager_focus()

    def _browse_destination(self):
        path = filedialog.askopenfilename(
            parent=self.root,
            title="Select destination Word document",
            filetypes=[("Word documents", "*.docx;*.doc;*.docm"), ("All files", "*.*")]
        )
        if path:
            self.destination_path.set(path)
        self._restore_manager_focus()

    def _restore_manager_focus(self):
        if not self.root.winfo_exists():
            return
        self.root.after_idle(self._restore_manager_focus_now)

    def _restore_manager_focus_now(self):
        if not self.root.winfo_exists():
            return
        self.root.lift()
        self.root.focus_force()

    def _get_word(self):
        pythoncom.CoInitialize()
        try:
            word = self._word_call(lambda: win32com.client.GetActiveObject("Word.Application"))
        except pywintypes.com_error as exc:
            if exc.hresult == RPC_E_CALL_REJECTED:
                raise
            word = self._word_call(lambda: win32com.client.Dispatch("Word.Application"))
        self._word_call(lambda: setattr(word, "Visible", True))
        self._word_call(lambda: setattr(word, "DisplayAlerts", WD_ALERTS_NONE))
        return word

    def _word_call(self, operation):
        for attempt in range(30):
            try:
                return operation()
            except pywintypes.com_error as exc:
                if exc.hresult != RPC_E_CALL_REJECTED or attempt == 29:
                    raise
                pythoncom.PumpWaitingMessages()
                time.sleep(min(0.2 * (attempt + 1), 1.0))

    def _open_doc(self, word, path, opened_documents=None):
        full = os.path.abspath(path)
        document_count = self._word_call(lambda: word.Documents.Count)
        for index in range(1, document_count + 1):
            doc = self._word_call(lambda: word.Documents(index))
            try:
                if os.path.abspath(self._word_call(lambda: doc.FullName)).lower() == full.lower():
                    return doc
            except pywintypes.com_error as exc:
                if exc.hresult == RPC_E_CALL_REJECTED:
                    raise
            except (AttributeError, OSError):
                pass
        document = self._word_call(lambda: word.Documents.Open(full))
        if opened_documents is not None:
            opened_documents.append(document)
        return document

    def _close_opened_source_documents(self):
        documents = self._source_documents_to_close
        self._source_documents_to_close = []
        failures = []
        for index, document in enumerate(documents, start=1):
            try:
                self._word_call(lambda: document.Close(False))
            except Exception as exc:
                failures.append(f"source document {index}: {exc}")
        if failures:
            raise RuntimeError(
                "Could not close all source documents opened by the manager:\n"
                + "\n".join(failures)
            )

    def _destination_range(self, doc):
        if (self.insert_position.get() == "cursor"
                and doc == self._word_call(lambda: self._word.ActiveDocument)):
            return self._word_call(lambda: self._word.Selection.Range)
        rng = self._word_call(lambda: doc.Content)
        self._word_call(lambda: rng.Collapse(WD_COLLAPSE_END))
        return rng

    def _separate_text_insertion(self, doc, target):
        start = self._word_call(lambda: target.Start)
        end = self._word_call(lambda: target.End)
        insertion_point = self._word_call(lambda: doc.Range(start, start))
        paragraph = self._word_call(lambda: insertion_point.Paragraphs(1))
        paragraph_text = self._word_call(lambda: paragraph.Range.Text)
        if not paragraph_text.rstrip("\r\x07").strip():
            return target

        self._word_call(lambda: insertion_point.InsertBefore("\r"))
        return self._word_call(lambda: doc.Range(start + 1, end + 1))

    def _preserve_inserted_fonts(self, source_doc, destination_doc, insertion_start):
        source_count = self._word_call(lambda: source_doc.Paragraphs.Count)
        destination_count = self._word_call(lambda: destination_doc.Paragraphs.Count)

        def paragraph_text(paragraph):
            return self._word_call(lambda: paragraph.Range.Text).rstrip("\r\x07").strip()

        destination_content = self._word_call(lambda: destination_doc.Content)
        destination_end = self._word_call(lambda: destination_content.End)
        inserted_range = self._word_call(
            lambda: destination_doc.Range(insertion_start, destination_end)
        )
        inserted_paragraphs = self._word_call(lambda: inserted_range.Paragraphs)
        inserted_count = self._word_call(lambda: inserted_paragraphs.Count)

        if source_count and inserted_count >= source_count:
            source_first = self._word_call(lambda: source_doc.Paragraphs(1))
            source_last = self._word_call(lambda: source_doc.Paragraphs(source_count))
            destination_first = self._word_call(lambda: inserted_paragraphs(1))
            destination_last = self._word_call(lambda: inserted_paragraphs(source_count))
            is_aligned = (
                self._word_call(lambda: destination_first.Range.Start) == insertion_start
                and paragraph_text(source_first) == paragraph_text(destination_first)
                and paragraph_text(source_last) == paragraph_text(destination_last)
            )
            if is_aligned:
                source_fonts = [
                    self._word_call(lambda: source_doc.Paragraphs(index).Range.Font.Name)
                    for index in range(1, source_count + 1)
                ]

                def set_font_range(first_index, last_index, font_name):
                    start = self._word_call(
                        lambda: inserted_paragraphs(first_index).Range.Start
                    )
                    end = self._word_call(
                        lambda: inserted_paragraphs(last_index).Range.End
                    )
                    self._word_call(
                        lambda: setattr(destination_doc.Range(start, end).Font,
                                        "Name", font_name)
                    )

                font_start = None
                previous_font = None
                for offset, source_font in enumerate(source_fonts, start=1):
                    if isinstance(source_font, str) and source_font:
                        if font_start is None:
                            font_start, previous_font = offset, source_font
                        elif source_font != previous_font:
                            set_font_range(font_start, offset - 1, previous_font)
                            font_start, previous_font = offset, source_font
                    elif font_start is not None:
                        set_font_range(font_start, offset - 1, previous_font)
                        font_start = previous_font = None

                if font_start is not None:
                    set_font_range(font_start, source_count, previous_font)
                return

        def word_text_length(text):
            return len(text.encode("utf-16-le", errors="surrogatepass")) // 2

        def split_paragraphs(text, start):
            paragraphs = []
            position = start
            text_index = 0
            while text_index < len(text):
                paragraph_end = text.find("\r", text_index)
                if paragraph_end == -1:
                    raw_text = text[text_index:]
                    end = position + word_text_length(raw_text)
                    paragraphs.append((raw_text.strip(), position, end))
                    break

                next_index = paragraph_end + 1
                if next_index < len(text) and text[next_index] == "\x07":
                    next_index += 1
                raw_text = text[text_index:next_index]
                end = position + word_text_length(raw_text)
                paragraphs.append((raw_text.rstrip("\r\x07").strip(), position, end))
                position = end
                text_index = next_index
            return paragraphs

        source_content = self._word_call(lambda: source_doc.Content)
        source_text = self._word_call(lambda: source_content.Text)
        source_start = self._word_call(lambda: source_content.Start)
        source_paragraphs = split_paragraphs(source_text, source_start)
        if len(source_paragraphs) != source_count:
            source_paragraphs = []
            for index in range(1, source_count + 1):
                paragraph = self._word_call(lambda: source_doc.Paragraphs(index))
                text = self._word_call(lambda: paragraph.Range.Text).rstrip("\r\x07").strip()
                source_paragraphs.append((text, 0, 0))

        source_fonts = [
            self._word_call(lambda: source_doc.Paragraphs(index).Range.Font.Name)
            for index in range(1, source_count + 1)
        ]
        source_texts = [text for text, _, _ in source_paragraphs]

        content_range = self._word_call(lambda: destination_doc.Content)
        content_text = self._word_call(lambda: content_range.Text)
        content_start = self._word_call(lambda: content_range.Start)
        bulk_destination = split_paragraphs(content_text, content_start)

        fast_destination = len(bulk_destination) == destination_count
        if fast_destination:
            candidates = [
                index for index in range(destination_count - source_count + 1)
                if [text for text, _, _ in bulk_destination[index:index + source_count]] == source_texts
            ]
            fast_destination = bool(candidates)

        if fast_destination:
            first_destination_paragraph = min(
                candidates,
                key=lambda index: abs(bulk_destination[index][1] - insertion_start)
            )
            actual_start = self._word_call(
                lambda: destination_doc.Paragraphs(first_destination_paragraph + 1).Range.Start
            )
            fast_destination = actual_start == bulk_destination[first_destination_paragraph][1]

        if fast_destination:
            font_start = None
            font_end = None
            previous_font = None
            for offset, source_font in enumerate(source_fonts):
                if isinstance(source_font, str) and source_font:
                    start, end = bulk_destination[first_destination_paragraph + offset][1:]
                    if font_start is None:
                        font_start, font_end, previous_font = start, end, source_font
                    elif source_font == previous_font:
                        font_end = end
                    else:
                        self._word_call(
                            lambda: setattr(destination_doc.Range(font_start, font_end).Font,
                                            "Name", previous_font)
                        )
                        font_start, font_end, previous_font = start, end, source_font
                elif font_start is not None:
                    self._word_call(
                        lambda: setattr(destination_doc.Range(font_start, font_end).Font,
                                        "Name", previous_font)
                    )
                    font_start = font_end = previous_font = None

            if font_start is not None:
                self._word_call(
                    lambda: setattr(destination_doc.Range(font_start, font_end).Font,
                                    "Name", previous_font)
                )
            return

        destination_paragraphs = []
        for index in range(1, destination_count + 1):
            paragraph = self._word_call(lambda: destination_doc.Paragraphs(index))
            text = self._word_call(lambda: paragraph.Range.Text).rstrip("\r\x07").strip()
            start = self._word_call(lambda: paragraph.Range.Start)
            destination_paragraphs.append((text, start))

        candidates = [
            index for index in range(destination_count - source_count + 1)
            if [text for text, _ in destination_paragraphs[index:index + source_count]] == source_texts
        ]
        if not candidates:
            raise RuntimeError("Could not locate the inserted source paragraphs to preserve their fonts.")

        first_destination_paragraph = min(
            candidates,
            key=lambda index: abs(destination_paragraphs[index][1] - insertion_start)
        )
        for offset, source_font in enumerate(source_fonts):
            if isinstance(source_font, str) and source_font:
                paragraph = destination_doc.Paragraphs(first_destination_paragraph + offset + 1)
                self._word_call(lambda: setattr(paragraph.Range.Font, "Name", source_font))

    def _repair_inserted_list_numbering(self, source_path, destination_path, marker):
        word_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

        def direct_children(node, local_name):
            return [
                child for child in node.childNodes
                if child.nodeType == child.ELEMENT_NODE
                and child.namespaceURI == word_ns
                and child.localName == local_name
            ]

        def attribute_value(node, local_name):
            attribute = node.getAttributeNodeNS(word_ns, local_name)
            return attribute.value if attribute is not None else None

        def set_attribute_value(node, local_name, value):
            attribute = node.getAttributeNodeNS(word_ns, local_name)
            if attribute is None:
                raise RuntimeError(f"Missing WordprocessingML attribute: {local_name}")
            node.setAttributeNS(word_ns, attribute.name, str(value))

        def paragraph_text(paragraph):
            return "".join(
                text_node.firstChild.data if text_node.firstChild else ""
                for text_node in paragraph.getElementsByTagNameNS(word_ns, "t")
            ).strip()

        def paragraph_num_id(paragraph):
            paragraph_properties = direct_children(paragraph, "pPr")
            if not paragraph_properties:
                return None
            num_properties = direct_children(paragraph_properties[0], "numPr")
            if not num_properties:
                return None
            num_ids = direct_children(num_properties[0], "numId")
            return attribute_value(num_ids[0], "val") if num_ids else None

        def abstract_num_id(num_definition):
            references = num_definition.getElementsByTagNameNS(word_ns, "abstractNumId")
            return attribute_value(references[0], "val") if references else None

        if not zipfile.is_zipfile(source_path) or not zipfile.is_zipfile(destination_path):
            raise RuntimeError("Numbering repair requires Open XML Word documents (.docx or .docm).")

        temporary_path = destination_path + "." + uuid.uuid4().hex + ".tmp"
        try:
            with zipfile.ZipFile(source_path, "r") as source_package:
                source_document = minidom.parseString(source_package.read("word/document.xml"))
                source_numbering_data = (
                    source_package.read("word/numbering.xml")
                    if "word/numbering.xml" in source_package.namelist()
                    else None
                )

            with zipfile.ZipFile(destination_path, "r") as destination_package:
                destination_document = minidom.parseString(destination_package.read("word/document.xml"))
                destination_numbering_data = (
                    destination_package.read("word/numbering.xml")
                    if "word/numbering.xml" in destination_package.namelist()
                    else None
                )

            source_paragraphs = list(source_document.getElementsByTagNameNS(word_ns, "p"))
            destination_paragraphs = list(destination_document.getElementsByTagNameNS(word_ns, "p"))
            source_list_items = [
                (index, paragraph, paragraph_num_id(paragraph))
                for index, paragraph in enumerate(source_paragraphs)
                if paragraph_num_id(paragraph) not in (None, "0")
            ]

            marker_text_nodes = [
                text_node
                for text_node in destination_document.getElementsByTagNameNS(word_ns, "t")
                if text_node.firstChild and marker in text_node.firstChild.data
            ]
            if len(marker_text_nodes) != 1:
                raise RuntimeError("Could not uniquely locate the temporary insertion marker.")

            marker_paragraph = marker_text_nodes[0]
            while (marker_paragraph is not None
                   and not (marker_paragraph.namespaceURI == word_ns
                            and marker_paragraph.localName == "p")):
                marker_paragraph = marker_paragraph.parentNode
            if marker_paragraph is None:
                raise RuntimeError("The insertion marker is not inside a Word paragraph.")

            marker_index = next(
                (index for index, paragraph in enumerate(destination_paragraphs)
                 if paragraph is marker_paragraph),
                None
            )
            if marker_index is None:
                raise RuntimeError("Could not locate the insertion marker paragraph.")

            source_num_ids = sorted(
                {num_id for _, _, num_id in source_list_items},
                key=int
            )
            if source_num_ids:
                if source_numbering_data is None or destination_numbering_data is None:
                    raise RuntimeError("A document with numbered paragraphs is missing its numbering definitions.")

                source_numbering = minidom.parseString(source_numbering_data)
                destination_numbering = minidom.parseString(destination_numbering_data)
                source_num_definitions = {
                    attribute_value(item, "numId"): item
                    for item in source_numbering.getElementsByTagNameNS(word_ns, "num")
                }
                source_abstract_definitions = {
                    attribute_value(item, "abstractNumId"): item
                    for item in source_numbering.getElementsByTagNameNS(word_ns, "abstractNum")
                }

                for index, source_paragraph, source_num_id in source_list_items:
                    destination_index = marker_index + index
                    if destination_index >= len(destination_paragraphs):
                        raise RuntimeError("Could not locate all copied numbered paragraphs.")
                    target = destination_paragraphs[destination_index]
                    if paragraph_text(source_paragraph) != paragraph_text(target):
                        raise RuntimeError("Copied paragraph text did not align for numbering repair.")
                    if paragraph_num_id(target) is None:
                        raise RuntimeError("A copied list paragraph has no numbering reference.")
                    if source_num_id not in source_num_definitions:
                        raise RuntimeError(f"Source numbering definition {source_num_id} is missing.")

                source_abstract_ids = sorted(
                    {
                        abstract_num_id(source_num_definitions[num_id])
                        for num_id in source_num_ids
                    },
                    key=int
                )
                if any(abstract_id not in source_abstract_definitions
                       for abstract_id in source_abstract_ids):
                    raise RuntimeError("A source abstract numbering definition is missing.")

                destination_num_definitions = list(
                    destination_numbering.getElementsByTagNameNS(word_ns, "num")
                )
                destination_abstract_definitions = list(
                    destination_numbering.getElementsByTagNameNS(word_ns, "abstractNum")
                )
                next_num_id = max(
                    (int(attribute_value(item, "numId")) for item in destination_num_definitions),
                    default=0
                ) + 1
                next_abstract_id = max(
                    (int(attribute_value(item, "abstractNumId"))
                     for item in destination_abstract_definitions),
                    default=-1
                ) + 1
                new_num_ids = {
                    old_id: str(next_num_id + offset)
                    for offset, old_id in enumerate(source_num_ids)
                }
                new_abstract_ids = {
                    old_id: str(next_abstract_id + offset)
                    for offset, old_id in enumerate(source_abstract_ids)
                }

                for index, _, source_num_id in source_list_items:
                    target = destination_paragraphs[marker_index + index]
                    num_id_element = direct_children(
                        direct_children(direct_children(target, "pPr")[0], "numPr")[0],
                        "numId"
                    )[0]
                    set_attribute_value(num_id_element, "val", new_num_ids[source_num_id])

                numbering_root = destination_numbering.documentElement
                existing_num_elements = destination_numbering.getElementsByTagNameNS(word_ns, "num")
                first_num = existing_num_elements[0] if existing_num_elements else None
                for old_id in source_abstract_ids:
                    definition = source_abstract_definitions[old_id].cloneNode(True)
                    set_attribute_value(definition, "abstractNumId", new_abstract_ids[old_id])
                    imported = destination_numbering.importNode(definition, True)
                    if first_num is not None:
                        numbering_root.insertBefore(imported, first_num)
                    else:
                        numbering_root.appendChild(imported)

                num_id_mac = destination_numbering.getElementsByTagNameNS(word_ns, "numIdMac")
                insert_before = num_id_mac[0] if num_id_mac else None
                for old_id in source_num_ids:
                    definition = source_num_definitions[old_id].cloneNode(True)
                    set_attribute_value(definition, "numId", new_num_ids[old_id])
                    abstract_ref = definition.getElementsByTagNameNS(word_ns, "abstractNumId")
                    if not abstract_ref:
                        raise RuntimeError(f"Source numbering definition {old_id} has no abstract reference.")
                    original_abstract_id = abstract_num_id(source_num_definitions[old_id])
                    set_attribute_value(abstract_ref[0], "val", new_abstract_ids[original_abstract_id])
                    imported = destination_numbering.importNode(definition, True)
                    if insert_before is not None:
                        numbering_root.insertBefore(imported, insert_before)
                    else:
                        numbering_root.appendChild(imported)

                destination_numbering_data = destination_numbering.toxml(encoding="UTF-8")

            marker_text_nodes[0].firstChild.data = marker_text_nodes[0].firstChild.data.replace(marker, "", 1)
            destination_document_data = destination_document.toxml(encoding="UTF-8")

            with zipfile.ZipFile(destination_path, "r") as original_package:
                with zipfile.ZipFile(temporary_path, "w") as repaired_package:
                    repaired_package.comment = original_package.comment
                    for item in original_package.infolist():
                        if item.filename == "word/document.xml":
                            content = destination_document_data
                        elif item.filename == "word/numbering.xml" and source_num_ids:
                            content = destination_numbering_data
                        else:
                            content = original_package.read(item.filename)
                        repaired_package.writestr(item, content)

            with zipfile.ZipFile(temporary_path, "r") as repaired_package:
                invalid_member = repaired_package.testzip()
                if invalid_member:
                    raise RuntimeError(f"Repaired Word document failed ZIP validation: {invalid_member}")
                repaired_document = minidom.parseString(repaired_package.read("word/document.xml"))
                if marker in repaired_package.read("word/document.xml").decode("utf-8"):
                    raise RuntimeError("The temporary insertion marker was not removed.")
                repaired_paragraphs = list(repaired_document.getElementsByTagNameNS(word_ns, "p"))
                for index, _, source_num_id in source_list_items:
                    target = repaired_paragraphs[marker_index + index]
                    if paragraph_num_id(target) != new_num_ids[source_num_id]:
                        raise RuntimeError("A repaired list reference failed validation.")

            os.replace(temporary_path, destination_path)
            return len(source_list_items)
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

    def _remove_temporary_marker(self, document, marker):
        search_range = self._word_call(lambda: document.Content.Duplicate)
        find = self._word_call(lambda: search_range.Find)
        self._word_call(lambda: setattr(find, "Text", marker))
        self._word_call(lambda: setattr(find, "Forward", True))
        self._word_call(lambda: setattr(find, "Wrap", 0))
        if self._word_call(lambda: find.Execute()):
            self._word_call(lambda: setattr(search_range, "Text", ""))
            self._word_call(document.Save)

    def copy_entire_document(self):
        sources = list(self.source_paths)
        if not sources and self.source_path.get().strip():
            sources = [self.source_path.get().strip()]
        dst = self.destination_path.get().strip()
        if not sources or any(not os.path.isfile(path) for path in sources):
            messagebox.showerror("Source required", "Choose one or more existing source Word documents.")
            return
        extensions = {".doc", ".docm", ".docx"}
        if any(os.path.splitext(path)[1].lower() not in extensions for path in sources):
            messagebox.showerror("Unsupported source file", "Choose only .doc, .docx, or .docm files.")
            return
        if not dst or not os.path.isfile(dst):
            messagebox.showerror("Destination required", "Choose an existing destination Word document.")
            return
        destination_key = os.path.normcase(os.path.abspath(dst))
        if any(os.path.normcase(os.path.abspath(path)) == destination_key for path in sources):
            messagebox.showerror(
                "Same document",
                "The destination document cannot also be included among the source documents."
            )
            return

        try:
            legacy_documents = []
            for index, src in enumerate(sources, start=1):
                self.status.set(f"Appending document {index} of {len(sources)}: {os.path.basename(src)}")
                try:
                    open_xml_documents = self._append_document(src, dst)
                except Exception as exc:
                    progress = (
                        f" after {index - 1} document(s) were already appended and saved"
                        if index > 1 else ""
                    )
                    raise RuntimeError(
                        f"Could not append {os.path.basename(src)}{progress}. Details: {exc}"
                    ) from exc
                if not open_xml_documents:
                    legacy_documents.append(os.path.basename(src))

            self._close_opened_source_documents()
            self.status.set(
                f"Success: {len(sources)} document(s) inserted in filename order with original fonts and saved."
            )
            messagebox.showinfo(
                "Completed",
                f"{len(sources)} source document(s) were inserted in filename order with their original "
                "fonts and formatting.\n\n"
                "Numbered lists restart like the source document. Review page breaks and section layout, "
                "especially if the documents use different page setups."
            )
            if legacy_documents:
                messagebox.showwarning(
                    "Numbering may differ",
                    f"These source documents used a legacy Word format: {', '.join(legacy_documents)}.\n\n"
                    "Automatic list-numbering repair is available "
                    "for .docx and .docm files; save both documents in one of those formats for reliable numbering."
                )
        except Exception as exc:
            self._show_error(exc)
        finally:
            try:
                self._close_opened_source_documents()
            except Exception as exc:
                self._show_error(exc)
            self._restore_manager_focus()

    def _append_document(self, src, dst):
        self._word = self._get_word()
        source_doc = self._open_doc(
            self._word,
            src,
            opened_documents=self._source_documents_to_close,
        )
        destination_doc = self._open_doc(self._word, dst)

        target = self._destination_range(destination_doc)
        target = self._separate_text_insertion(destination_doc, target)
        insertion_start = self._word_call(lambda: target.Start)
        self._word_call(lambda: target.InsertFile(os.path.abspath(src)))
        self._preserve_inserted_fonts(source_doc, destination_doc, insertion_start)
        open_xml_documents = (
            os.path.splitext(src)[1].lower() in (".docx", ".docm")
            and os.path.splitext(dst)[1].lower() in (".docx", ".docm")
        )
        marker = None
        if open_xml_documents:
            marker = "WCPNUMFIX" + uuid.uuid4().hex
            marker_range = self._word_call(
                lambda: destination_doc.Range(insertion_start, insertion_start)
            )
            self._word_call(lambda: setattr(marker_range, "Text", marker))
        self._word_call(destination_doc.Save)
        if marker:
            self._word_call(lambda: destination_doc.Close(False))
            try:
                self._repair_inserted_list_numbering(src, dst, marker)
            except Exception as repair_error:
                destination_doc = self._open_doc(self._word, dst)
                try:
                    self._remove_temporary_marker(destination_doc, marker)
                except Exception as cleanup_error:
                    raise RuntimeError(
                        f"{repair_error}; also failed to remove the temporary marker: {cleanup_error}"
                    ) from repair_error
                raise
            self._open_doc(self._word, dst)
        return open_xml_documents

    def copy_selection(self):
        dst = self.destination_path.get().strip()
        if not dst or not os.path.isfile(dst):
            messagebox.showerror("Destination required", "Choose an existing destination Word document.")
            return

        try:
            self._word = self._get_word()
            source_doc = self._word.ActiveDocument
            source_range = self._word.Selection.Range.Duplicate

            if source_range.Start == source_range.End:
                messagebox.showwarning(
                    "Nothing selected",
                    "Select the required text or paragraphs in the source document in Word, then try again."
                )
                return

            destination_doc = self._open_doc(self._word, dst)

            if self.insert_position.get() == "cursor":
                # When destination is already active, use its cursor. If opening it
                # changed the active document, fall back to the end to avoid inserting
                # into an unrelated selection.
                if os.path.abspath(destination_doc.FullName).lower() == os.path.abspath(dst).lower():
                    target = destination_doc.Application.Selection.Range
                else:
                    target = destination_doc.Content
                    target.Collapse(WD_COLLAPSE_END)
            else:
                target = destination_doc.Content
                target.Collapse(WD_COLLAPSE_END)

            target = self._separate_text_insertion(destination_doc, target)

            # Prefer Word's original-formatting paste to keep paragraph and character
            # formatting, including the original font and style, from the source range.
            try:
                source_range.Copy()
                target.PasteAndFormat(16)  # wdFormatOriginalFormatting
            except Exception:
                # Fallback to direct range formatting if Word cannot use the paste
                # special route for the current selection.
                target.FormattedText = source_range.FormattedText
            destination_doc.Save()
            self.status.set("Success: selected Word content preserved with its original formatting.")
            messagebox.showinfo(
                "Completed",
                "The selected content was inserted while preserving the original Word font and paragraph formatting."
            )
        except Exception as exc:
            self._show_error(exc)
        finally:
            self._restore_manager_focus()

    def _show_error(self, exc):
        self.status.set("Operation failed. See the error message.")
        if isinstance(exc, pywintypes.com_error) and exc.hresult == RPC_E_CALL_REJECTED:
            messagebox.showerror(
                "Word is busy",
                "Microsoft Word kept rejecting automation calls after the program retried them.\n\n"
                "Wait for Word to finish processing, close any open Word dialog, then try again."
            )
            return
        messagebox.showerror(
            "Word operation failed",
            "Microsoft Word could not complete the operation.\n\n"
            f"Details: {exc}\n\n"
            "Make sure the documents are not protected, Word is responsive, and the destination file is writable."
        )


class AppendDocumentManager(WordCopyPasteManager):
    def __init__(self, root):
        self.source_folder = tk.StringVar()
        self.source_files = []
        super().__init__(root)
        self.root.title("Append Images")
        self.root.geometry("1100x760")
        self.root.minsize(850, 600)

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="Append Images",
                  font=("Segoe UI", 17, "bold")).pack(anchor="w")
        ttk.Label(
            main,
            text="Choose a folder, select one or more images, and append them in filename order to the destination document.",
            wraplength=570,
        ).pack(anchor="w", pady=(4, 12))

        folder_row = ttk.Frame(main)
        folder_row.pack(fill="x", pady=(0, 10))
        ttk.Label(folder_row, text="Source folder:").pack(side="left")
        ttk.Entry(folder_row, textvariable=self.source_folder).pack(
            side="left", fill="x", expand=True, padx=6
        )
        ttk.Button(folder_row, text="Choose Folder", command=self._browse_source_folder).pack(side="left")

        ttk.Label(
            main,
            text="Images (Ctrl/Shift-click to select multiple; Delete removes selected files):",
        ).pack(anchor="w")
        image_area = ttk.Panedwindow(main, orient=tk.HORIZONTAL)
        image_area.pack(fill="both", expand=True, pady=(4, 10))

        self.source_list = tk.Listbox(image_area, selectmode=tk.EXTENDED, exportselection=False)
        self.source_list.bind("<<ListboxSelect>>", self.preview_selected_image)
        self.source_list.bind("<ButtonRelease-1>", self.preview_clicked_image)
        self.source_list.bind("<Delete>", self.delete_selected_images)
        image_area.add(self.source_list, weight=1)

        preview_frame = ttk.LabelFrame(image_area, text="Preview", padding=6, width=520, height=420)
        preview_frame.pack_propagate(False)
        image_area.add(preview_frame, weight=2)
        self.preview_label = ttk.Label(
            preview_frame,
            text="Click an image to preview",
            anchor="center",
            justify="center",
            wraplength=480,
        )
        self.preview_label.pack(fill="both", expand=True)
        self._preview_photo = None

        destination = ttk.LabelFrame(main, text="Destination document", padding=10)
        destination.pack(fill="x", pady=(0, 10))
        self._file_row(destination, "Append to:", self.destination_path, self._browse_destination)

        ttk.Button(
            main,
            text="Append Selected Images",
            command=self.append_selected,
        ).pack(anchor="e", pady=(0, 8))
        ttk.Separator(main).pack(fill="x", pady=(0, 8))
        ttk.Label(main, textvariable=self.status, wraplength=570,
                  foreground="#145a32").pack(anchor="w")

    def _browse_source_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="Select folder of images")
        if not folder:
            self._restore_manager_focus()
            return

        self.source_folder.set(folder)
        extensions = {".bmp", ".emf", ".gif", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".wmf"}
        try:
            names = os.listdir(folder)
        except OSError as exc:
            messagebox.showerror(
                "Could not read folder",
                f"The selected folder could not be read.\n\nDetails: {exc}",
                parent=self.root,
            )
            self._restore_manager_focus()
            return

        self.source_files = sorted(
            (
                os.path.join(folder, name)
                for name in names
                if os.path.splitext(name)[1].lower() in extensions
                and not name.startswith("~$")
                and os.path.isfile(os.path.join(folder, name))
            ),
            key=_filename_sort_key,
        )
        self.source_list.delete(0, tk.END)
        for path in self.source_files:
            self.source_list.insert(tk.END, os.path.basename(path))
        self._clear_image_preview()
        self._restore_manager_focus()

    def _clear_image_preview(self):
        self._preview_photo = None
        self.preview_label.configure(image="", text="Click an image to preview")

    def preview_selected_image(self, _event=None):
        selected = self.source_list.curselection()
        if not selected:
            self._clear_image_preview()
            return

        index = int(self.source_list.index(tk.ACTIVE))
        if index < 0 or index >= len(self.source_files):
            return
        self._show_image_preview(self.source_files[index])

    def preview_clicked_image(self, event):
        index = self.source_list.nearest(event.y)
        bounds = self.source_list.bbox(index)
        if bounds is None or not bounds[1] <= event.y < bounds[1] + bounds[3]:
            return
        if index < 0 or index >= len(self.source_files):
            return
        self._show_image_preview(self.source_files[index])

    def _show_image_preview(self, image_path):
        try:
            from PIL import Image, ImageOps, ImageTk
        except ImportError as error:
            self._clear_image_preview()
            self.preview_label.configure(text="Preview requires Pillow")
            messagebox.showerror(
                "Image preview unavailable",
                "Install Pillow with 'pip install Pillow' to preview images.\n\n"
                f"Details: {error}",
                parent=self.root,
            )
            return

        try:
            with Image.open(image_path) as image:
                preview = ImageOps.exif_transpose(image)
                preview.thumbnail((480, 380), Image.Resampling.LANCZOS)
                preview = preview.convert("RGBA" if "transparency" in preview.info else "RGB")
                self._preview_photo = ImageTk.PhotoImage(preview)
        except (OSError, ValueError, tk.TclError) as error:
            self._clear_image_preview()
            self.preview_label.configure(text="Preview unavailable")
            messagebox.showerror(
                "Could not preview image",
                f"The selected image could not be displayed:\n{image_path}\n\nDetails: {error}",
                parent=self.root,
            )
            return

        self.preview_label.configure(image=self._preview_photo, text="")

    def _confirm_delete_images(self, image_paths):
        names = [os.path.basename(path) for path in image_paths]
        listed_names = names[:8]
        if len(names) > len(listed_names):
            listed_names.append(f"... and {len(names) - len(listed_names)} more")

        dialog = tk.Toplevel(self.root)
        dialog.title("Confirm image deletion")
        dialog.transient(self.root)
        dialog.resizable(False, False)

        content = ttk.Frame(dialog, padding=16)
        content.pack(fill="both", expand=True)
        ttk.Label(
            content,
            text=(
                f"Delete {len(names)} selected image(s) from the folder?\n"
                "This permanently deletes the files.\n\n"
                "Press Enter to confirm or Escape to cancel.\n\n"
                + "\n".join(listed_names)
            ),
            justify="left",
            wraplength=460,
        ).pack(anchor="w")

        result = {"confirmed": False}

        def finish(confirmed):
            result["confirmed"] = confirmed
            dialog.destroy()

        buttons = ttk.Frame(content)
        buttons.pack(fill="x", pady=(16, 0))
        yes_button = ttk.Button(buttons, text="Yes, delete", command=lambda: finish(True))
        yes_button.pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Cancel", command=lambda: finish(False)).pack(side="right")
        dialog.bind("<Return>", lambda _event: finish(True))
        dialog.bind("<Escape>", lambda _event: finish(False))
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        dialog.wait_visibility()
        dialog.grab_set()
        yes_button.focus_set()
        dialog.wait_window()
        return result["confirmed"]

    def delete_selected_images(self, _event=None):
        selected_indices = self.source_list.curselection()
        image_paths = [self.source_files[index] for index in selected_indices]
        if not image_paths:
            return "break"
        if not self._confirm_delete_images(image_paths):
            return "break"

        deleted = []
        failures = []
        for image_path in image_paths:
            try:
                os.remove(image_path)
            except OSError as error:
                failures.append((image_path, error))
            else:
                deleted.append(image_path)

        if deleted:
            self.source_files = [
                path for path in self.source_files
                if path not in deleted and os.path.isfile(path)
            ]
            self.source_list.delete(0, tk.END)
            for path in self.source_files:
                self.source_list.insert(tk.END, os.path.basename(path))
            self._clear_image_preview()

        if failures:
            self.status.set(
                f"Deleted {len(deleted)} image(s); could not delete {len(failures)}."
            )
            details = "\n".join(
                f"{path}: {error}" for path, error in failures
            )
            messagebox.showerror(
                "Some images could not be deleted",
                f"Deleted {len(deleted)} image(s), but these files could not be deleted:\n\n{details}",
                parent=self.root,
            )
        elif deleted:
            self.status.set(f"Deleted {len(deleted)} image(s) from the folder.")
            messagebox.showinfo(
                "Images deleted",
                f"Deleted {len(deleted)} image(s) from the folder and removed them from the list.",
                parent=self.root,
            )
        return "break"

    def _append_image(self, image_path, destination_path):
        self._word = self._get_word()
        destination_doc = self._open_doc(self._word, destination_path)

        target = self._word_call(lambda: destination_doc.Content)
        self._word_call(lambda: target.Collapse(WD_COLLAPSE_END))
        target = self._separate_text_insertion(destination_doc, target)
        inline_shapes = self._word_call(lambda: destination_doc.InlineShapes)
        self._word_call(
            lambda: inline_shapes.AddPicture(
                os.path.abspath(image_path),
                False,
                True,
                target,
            )
        )
        self._word_call(destination_doc.Save)

    def append_selected(self):
        selected_indices = self.source_list.curselection()
        images = sorted(
            (self.source_files[index] for index in selected_indices),
            key=_filename_sort_key,
        )
        destination = self.destination_path.get().strip()
        if not images:
            messagebox.showerror(
                "Images required",
                "Choose one or more images.",
                parent=self.root,
            )
            return
        if not destination or not os.path.isfile(destination):
            messagebox.showerror(
                "Destination required",
                "Choose an existing destination Word document.",
                parent=self.root,
            )
            return

        missing_images = [image for image in images if not os.path.isfile(image)]
        if missing_images:
            messagebox.showerror(
                "Image unavailable",
                "These image files no longer exist:\n\n" + "\n".join(missing_images),
                parent=self.root,
            )
            return

        completed = 0
        try:
            for image in images:
                self._append_image(image, destination)
                completed += 1

            self.status.set(f"Success: appended {completed} image(s) and saved the destination.")
            messagebox.showinfo(
                "Completed",
                f"Appended {completed} image(s) to the end of the destination and saved it.",
                parent=self.root,
            )
        except Exception as exc:
            self.status.set(f"Append stopped after {completed} image(s).")
            messagebox.showerror(
                "Append stopped",
                "Appending stopped after an error. Any images already appended remain saved.\n\n"
                f"Failed image: {image}\n\nDetails: {exc}",
                parent=self.root,
            )
        finally:
            self._restore_manager_focus()


def main():
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    WordCopyPasteManager(root)
    root.mainloop()


if __name__ == "__main__":
    main()
