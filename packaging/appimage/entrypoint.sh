# -I: ignore PYTHONPATH, user site-packages and the cwd, so the bundled
# pr_react_bot always loads.
# Inside the AppImage sys.executable is the AppImage itself, so the daemon spawn
# (`sys.executable -m <module>`) lands here; pass it to Python, not the CLI.
if [ "$1" = "-m" ]; then
    {{ python-executable }} -I "$@"
else
    {{ python-executable }} -I -m pr_react_bot "$@"
fi
