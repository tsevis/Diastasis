#!/bin/bash
# Launch the GUI with the first Python that has every dependency installed.
# Set PYTHON to force a specific interpreter.
cd "$(dirname "$0")" || exit 1
export DYLD_LIBRARY_PATH=/opt/homebrew/opt/cairo/lib

if [ -n "$PYTHON" ]; then
    candidates=("$PYTHON")
else
    candidates=(python3 "$HOME/miniconda3/bin/python3")
fi

for candidate in "${candidates[@]}"; do
    if "$candidate" -c "import diastasis.gui" >/dev/null 2>&1; then
        exec "$candidate" gui.py "$@"
    fi
done

echo "Diastasis: no Python with all dependencies was found." >&2
echo "Install them with: ${PYTHON:-python3} -m pip install -e '.[gui]'" >&2
"${PYTHON:-python3}" -c "import diastasis.gui" 2>&1 | tail -1 >&2
exit 1
