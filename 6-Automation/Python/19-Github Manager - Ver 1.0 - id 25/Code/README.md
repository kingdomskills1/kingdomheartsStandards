# GitHub Push, Download & Upload

A Windows GUI for resumable GitHub pushes, downloading public files or folders, and uploading local files or folder contents to a selected GitHub repository folder.

## Project Layout

Run the automation from this project directory. The Python entry point and supporting files are contained alongside this README.

## Usage

Run `github_manager.py` with Python 3.8+ on Windows. Git for Windows must be available in `PATH`.

To upload, click **Sign in with browser** in Upload Service or sign in on the Push Service tab. Complete GitHub authorization, then select the intended account under **Account for push**. In Upload Service, paste a GitHub repository URL (for example, `https://github.com/owner/repository.git`) and click **Load URL**, or refresh the repository list and choose a repository. Choose a branch and refresh the folder tree, then select the cloud destination folder and a local file or folder. A folder upload places its contents in the selected cloud folder and preserves nested subfolders; it skips `.git` metadata and empty folders. Existing files require overwrite confirmation. Files are committed directly to the cloud branch, one commit per file; no local clone is needed.

The selected GitHub account must have write access to the repository to upload. Read access is enough to load branches and folders, but not to commit files.

If GitHub requests report a certificate verification error, update the trusted certificate bundle with `python -m pip install --upgrade certifi` using the same Python installation that runs the app, and verify Windows date and time.

## Description

A Windows GUI for resumable GitHub pushes, downloading public files or folders, and uploading local files or folder contents into a chosen repository folder.

## Purpose

Push local commits in manageable chunks, download public GitHub content, and upload local files or folder contents to GitHub without storing the account token in the application settings.
