@echo off
rem CHENG AI full-screen TUI (Textual). Alias for cheng-mon — cheng.py launches the TUI
rem and parses --workspace / --team / --sessions / --ask. Works in any terminal via PATH.
python "%~dp0..\cheng.py" %*
