<p align="center">
  <a href="https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/"><img src="screenshots/flash_standard.png" alt="The Flash Standard - real SD cards, real results"></a>
</p>

<h1 align="center">Modern Day SD Card Validator<br><sub>and <a href="https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/">The Flash Standard</a> community card database</sub></h1>

<p align="center">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%20%7C%2011-2563eb">
  <img alt="Raspberry Pi" src="https://img.shields.io/badge/Raspberry%20Pi-400%20%7C%20500%20%7C%205%20%7C%204-c51a4a">
  <img alt="Destructive tests only" src="https://img.shields.io/badge/community%20data-destructive%20whole--card%20tests%20only-34d07a">
  <img alt="No ads" src="https://img.shields.io/badge/ads%20%26%20sponsors-none-8d9bb3">
</p>

<p align="center">
  <a href="https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/"><b>📊 Browse the cards</b></a> ·
  <a href="https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/test.html"><b>🧪 Test in your browser</b></a> ·
  <a href="#-easy-install"><b>⬇ Install</b></a> ·
  <a href="https://github.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/discussions"><b>💬 Community chat</b></a> ·
  <a href="#-how-the-data-stays-honest"><b>🛡 Why you can trust it</b></a>
</p>

---

Flash prices keep going up, and fake SD cards are everywhere: a "1 TB" card that really holds 64 GB, or a "V30" card that crawls. **This is a free tool and a friendly community that finds out the truth.** Test your card bit by bit, see the real capacity and real speeds, and share the result with **The Flash Standard**, an open database where everyone can compare cards and chat about them.

## 🍓 Best test bench: a Raspberry Pi

Any Windows PC or Linux computer works, but **a Raspberry Pi gives the most genuine, authentic test**:

- **No card reader in the way.** The Pi's built-in slot wires the card straight to the processor. A USB card reader sits in the middle and can slow things down, hide errors, or make the same card look different from reader to reader.
- **It reads the card's chip ID.** Only a built-in slot can read the card's permanent chip ID: the real maker, model name, manufacture date and serial number. USB readers hide it. A fake labeled "SanDisk" often shows a different maker in its chip ID.
- **Everyone's results line up.** Pis are the same everywhere, so results from different people can be compared fairly. That's what makes The Flash Standard a real standard. Pi built-in slot results get a 🍓 on the website.
- **Cheap, and no extra reader needed.** A Raspberry Pi 400 is sometimes on sale for around $39 with a 32 GB card. With **RAM test mode** the Pi runs from memory, so you take out the boot card and test card after card in the built-in slot.

> One honest note: the built-in slot has a top speed (about 40–50 MB/s on a Pi 4/400, about 90–100 MB/s on a Pi 5/500). Faster cards show that top speed, so for top-speed bragging rights a fast USB 3 reader can show more. For capacity, errors, fakes and the chip ID, the Pi is the most trustworthy.

## ⚡ Easy install

### 🧪 No install: test right in your browser
**[Open the web tester →](https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/test.html)** It works in Chrome or Edge on Windows, Mac, Linux and Raspberry Pi. It runs a full bit-by-bit test of the free space. Browser results stay private; to share a card, use the app's destructive test. The app below measures speeds more exactly and adds the A1/A2 test.

### 🪟 Windows 10/11
Open **PowerShell** (Start menu → type *PowerShell*), paste this line and press Enter:
```powershell
irm https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/install_windows.ps1 | iex
```

### 🍓 Raspberry Pi (400 / 500 / 5 / 4) or Linux
Open a **Terminal**, paste this line and press Enter:
```bash
curl -fsSL https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/install_pi.sh | bash
```

### 📦 Or just download it
[**⬇ Download ZIP**](https://github.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/archive/refs/heads/main.zip), unzip it, then double-click `Run_SD_Validator_Windows.bat` (Windows) or run `./install_pi.sh` (Pi).

Both installers add a Desktop icon and a menu entry. The Windows installer also installs Python if you don't have it.

## 🔬 What the app does

<img src="screenshots/test_done.png" alt="Test screen">

<sub>Screenshot from a demo run on a RAM disk, so the speeds are unrealistically high.</sub>

| | |
|---|---|
| ✅ **Bit-by-bit test** | Fills the card's free space with unique data, then reads every bit back and compares it. Your own files are never touched. |
| 🕵️ **Fake card detection** | Every block carries its own address. If a card loses data or loops back to the start, you see the **real** capacity. |
| 🚀 **Real speeds** | Average, sustained, min and max write/read, with the computer's cache bypassed, plus a live graph across the whole card. |
| 🔍 **Scan card** | One click fills in the details. It reads the card's size, the reader, the chip ID (on built-in slots) and what the card is used for, reads the **label from a photo or webcam** (brand, line, size, V30/U3/A2 marks, color), and shows what the community found for that card. |
| 📱 **Phone photo** | Press **Phone photo**, scan the QR code with your phone, and snap the label. The photo goes straight to the app or web page and gets read automatically. |
| 🆔 **Card ID** | Each card gets an ID automatically: the **chip serial (CID)** when the reader allows it (built-in slots on Linux), otherwise the volume serial. Retests of the same card get linked in your catalog, and the community database can tell when the same card was tested again (only a scrambled form of the serial is shared). |
| ⟳ **Updates** | The app shows its version, checks GitHub for a newer one, and updates itself with one click. Your catalog and settings are kept. |
| 🏷 **Label check** | Compares what you measured with Class 10 / U1 / U3 / V30 / V60 / V90 and A1 / A2 (4K random IOPS). |
| 🧨 **Destructive full-card test** | Optional checkbox for **maximum validation**. "Destructive" only means the card's **data is erased**; the card itself isn't harmed (writing it once is normal use). **100% of the card**, every bit including where the partitions were, gets written and checked, then it's formatted again. Asks for admin rights and for you to type ERASE, and refuses system disks. |
| 🍓 **Pi SD slot tab** | On a Raspberry Pi 4/400/5/500: run the Pi from USB and the built-in slot becomes a test slot. The tab walks you through moving to USB, sees each card the moment it's inserted, reads its **chip serial, maker and date**, and has a **batch mode** that tests card after card. |
| 🧠 **Pi RAM test mode** | **No USB reader needed.** On a Pi 4/400/5/500 the Pi restarts into a small tester that runs entirely from memory. Take the boot card out, then insert card after card in the built-in slot: each is erased and every bit tested, shown on a big full-screen display with the card's picture, a progress bar and a green PASS or red FAKE. Put your boot card back and the results are saved and the Pi restarts normally, with every test in your catalog (ready to share). The boot card is recognized by its chip serial and never touched; unplugging the power always returns to normal. |
| 🔁 **Durability passes** | Run 1–50 write + verify passes to wear-test a card. |
| 🎓 **Grade A–F** | A plain-English verdict, e.g. *PASS - every bit verified* or *FAKE CARD - real capacity about 58 GB*. |
| 🗂 **Card catalog** | Every test is saved automatically to your own database with **all its photos** (flip through them with ◀ ▶) plus a drawn picture of the card, a full HTML report, and that card's history. Unfinished card details are autosaved too, and even a test that's stopped or hits an error gets saved. |
| ☁ **Sync with the public database** | One checkbox. Destructive whole-card tests get shared, and the app downloads the public database so you can browse everyone's results in the **🌐 Public database** view. Your shared tests are marked ✓ once they're in. A **Share new** button catches up on anything not yet shared. |
| 🌐 **Share in one click** | After a **destructive whole-card** test (the only kind the public database accepts), your browser opens a ready-made post. Press **Create**, and it's on The Flash Standard. |

<p align="center"><img src="screenshots/catalog.png" width="49%" alt="Card catalog"> <img src="screenshots/card_picture.png" width="22%" alt="Drawn card picture"></p>

## 🌐 The Flash Standard: the community database

**[hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator](https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/)**

- Every card model gets its own page: all tests, median speeds, real sizes, where people bought it and what they paid ($/GB).
- **🚨 Latest fakes**: fake cards are flagged at the top, together with the store they came from.
- **Brand scoreboard**: passed vs fake counts and average speeds per brand.
- **💬 Chat per card**: every card has its own comment thread. Click a card, then **Leave a comment**.
- **💬 Community chat**: [Discussions](https://github.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/discussions) is the place to say hi, ask "which card should I buy for my Pi?", or share tips.

## 🛡 How the data stays honest

1. **Destructive whole-card tests only.** Only a test that erased the card's data (without harming the card) and checked **100% of it** can be shared. Quick tests, free-space tests and browser tests stay private.
2. **Tamper check.** Each shared result carries a fingerprint. Edit any number, and the bot rejects it.
3. **Sanity checks.** The bot turns away impossible speeds, sizes that don't add up, a test that finished too fast, duplicates and spam.
4. **Out in the open.** Every entry links to its public submission and the person who sent it. The raw data is [`docs/cards.json`](docs/cards.json), so anyone can check it or build on it.
5. **Nobody pays.** No ads, no sponsors, no affiliate links.

> Honest note: a determined person could still fake a result by changing the app itself. That's why every entry is public and linked to its sender, and why many tests of the same card model count for more than one.

## 🤝 Community rules

Be kind, share what you actually measured, and say where you bought the card so others can avoid bad sellers. Brands and stores are judged by the data, not by insults.

## 📁 What's in this repo

| Path | What it is |
|---|---|
| `sd_validator.py` | The app (Python + Tkinter, one file) |
| `install_windows.ps1`, `install_pi.sh`, `Run_SD_Validator_Windows.bat` | Installers / launcher |
| `docs/` | The Flash Standard web page, the browser tester (`test.html`) and the database (`cards.json`) |
| `scripts/add_card.py`, `.github/workflows/add-card.yml` | The bot that checks shared results and adds them |
| `sample_report.html` | An example of the report the app saves |

<sub>Check the test engine without the GUI: <code>python sd_validator.py --selftest &lt;folder&gt; 0.5</code></sub>
