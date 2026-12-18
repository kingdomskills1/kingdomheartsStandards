# Shot / Session Log Builder

A Windows desktop utility for previewing database tables and building formatted shot and session logs.

## Project Layout

Run the automation from this project directory. The Python entry point and supporting files are contained alongside this README.

## Usage

Run `shot_session_tool.py` with Python. Install `pyodbc` and the Microsoft Access Database Engine to open Access databases; SQLite databases need no extra package.

## Description

A Windows desktop utility for previewing database tables and building formatted shot and session logs. The selected database is opened read-only, and shot/session data is saved to a JSON file next to the database.

## Purpose

Create and save formatted shot/session logs from Access or SQLite database records.
