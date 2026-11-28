#!/bin/bash
# Modern Day SD Card Validator - Raspberry Pi / Linux installer
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/sd-validator"
echo "Installing Modern Day SD Card Validator..."
sudo apt-get update -qq || true
sudo apt-get install -y python3 python3-tk python3-pil python3-pil.imagetk
echo "Installing label reader (Tesseract OCR) for the Scan button..."
sudo apt-get install -y tesseract-ocr python3-qrcode || true
python3 -c "import pytesseract" 2>/dev/null || sudo apt-get install -y python3-pytesseract 2>/dev/null || \
  python3 -m pip install --user --break-system-packages pytesseract 2>/dev/null || true
mkdir -p "$DEST" "$HOME/.local/share/applications" "$HOME/Desktop"
if [ -f "$DIR/sd_validator.py" ]; then
  cp "$DIR/sd_validator.py" "$DEST/"
else
  echo "Downloading the app..."
  curl -fsSL "https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/sd_validator.py" -o "$DEST/sd_validator.py"
fi
python3 - "$DEST/icon.png" <<'PY'
import sys; sys.path.insert(0, sys.argv[1].rsplit('/',1)[0])
import sd_validator as V
im = V.make_card_art({"brand": "VALIDATE", "labeled_gb": 64, "claimed_class": "U3", "color": "#2563eb"}, scale=0.4)
im and im.save(sys.argv[1])
PY
cat > "$HOME/.local/share/applications/sd-validator.desktop" <<DESK
[Desktop Entry]
Name=Modern Day SD Card Validator
Comment=Bit-by-bit SD card test, speeds, fake card check and card catalog
Exec=python3 $DEST/sd_validator.py
Icon=$DEST/icon.png
Terminal=false
Type=Application
Categories=Utility;System;
DESK
cp "$HOME/.local/share/applications/sd-validator.desktop" "$HOME/Desktop/"
chmod +x "$HOME/Desktop/sd-validator.desktop"
gio set "$HOME/Desktop/sd-validator.desktop" metadata::trusted true 2>/dev/null || true
echo "Done! Find it in the menu under Accessories/System Tools, or on the Desktop."
echo "Catalog lives in ~/SDCardCatalog"
