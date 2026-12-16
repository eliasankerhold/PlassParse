@echo off
rem Build a single-file Windows executable. Needs Python 3.11 or newer (with tkinter, which is included
rem in the standard python.org installer) - run this ON A WINDOWS PC.
py -3 -m pip install --upgrade pyinstaller || goto :error
py -3 -m PyInstaller --onefile --windowed --clean --name PlassysThicknessTracker run_tracker.py || goto :error
copy /Y config.example.toml dist\config.toml
echo.
echo Done: dist\PlassysThicknessTracker.exe   (edit dist\config.toml before first start)
exit /b 0
:error
echo Build failed.
exit /b 1
