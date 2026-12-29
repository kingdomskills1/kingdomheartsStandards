# Docx Toolkit

A Windows desktop utility for extracting and numbering headings from DOCX documents and optimizing DOCX file size.

The main window also includes a **Copy/Paste Manager** button for transferring
complete Word documents or selected Word content while preserving formatting.
You can select multiple Word files or a folder; documents are inserted in
filename order. This feature requires Windows, Microsoft Word desktop, and
`pywin32`. Install the dependency with `py -m pip install pywin32`.

The **Append** button opens a window where you can choose a folder, select one
or more image files, and insert them in filename order at the end of a
destination document. Click an image to preview it; drag the divider to resize
the preview pane. Press Delete in the image list to remove selected files from
the folder after confirmation; Enter confirms and Escape cancels. Appending
images requires Windows, Microsoft Word desktop, and `pywin32`.

Click **DOCX to Text** to open the converter window. Choose a DOCX file and
convert its paragraphs and table text, in document order, to a UTF-8 `.txt`
file. The currently selected document is prefilled when available.

## Project Layout

Run the automation from this Code directory. The project files and supporting modules are contained alongside this README.

## Usage

Review the Python entry points in this directory and run the appropriate script or executable from Windows.

## Description

A Windows desktop utility for extracting and numbering headings from DOCX documents and optimizing DOCX file size.

## Purpose

Extract, number, and organize DOCX headings or reduce DOCX image size.
