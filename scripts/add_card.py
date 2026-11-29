#!/usr/bin/env python3
"""
Community card database bot.
Runs in GitHub Actions when someone opens an issue titled "[card-result] ...".
Checks the result came from a FULL bit-by-bit test by Modern Day SD Card Validator,
then adds it to docs/cards.json (the database behind the community web page).
"""
import json, os, re, sys, hashlib, datetime

DB = os.path.join(os.path.dirname(__file__), "..", "docs", "cards.json")
APP = "Modern Day SD Card Validator"
MAX_PER_USER_PER_DAY = 25

STR_FIELDS = {"brand": 40, "model": 40, "claimed_class": 12, "claimed_app": 4, "bought_at": 40, "price": 20,
              "card_type": 6, "chip_maker": 40, "chip_name": 12, "chip_date": 10, "reader": 60, "os": 12,
              "fs_type": 12, "app_rating": 12, "speed_rating": 24, "verdict": 80, "grade": 1, "tested_on": 10,
              "test_id": 32, "app_version": 10, "mode": 6, "source": 8,
              "card_uid": 16, "uid_source": 8}
NUM_FIELDS = ["labeled_gb", "shows_gb", "free_gb", "written_gb", "verified_gb", "coverage", "bad_mib", "bit_errors",
              "real_gb", "write_avg", "write_sustained", "write_min", "write_max", "read_avg", "read_min", "read_max",
              "iops_read", "iops_write", "passes", "duration_min"]


MAX_PHOTOS = 6
PHOTO_RE = re.compile(r"https://(?:github\.com/user-attachments/assets/[0-9a-fA-F-]{20,}"
                      r"|user-images\.githubusercontent\.com/[\w./-]+?\.(?:png|jpe?g|gif|webp))(?=[\s)\"'<>]|$)")


def find_photos(text):
    """Images people dragged into the post (GitHub hosts them)."""
    out = []
    for u in PHOTO_RE.findall(text or ""):
        if u not in out:
            out.append(u)
    return out


def share_check(payload):
    body = {k: v for k, v in payload.items() if k != "check"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def validate(p, db, user):
    errs = []
    if p.get("schema") != 1 or p.get("app") != APP:
        errs.append("This doesn't look like a result from Modern Day SD Card Validator.")
        return errs
    if p.get("check") != share_check(p):
        errs.append("The result block was changed after the test, so it can't be trusted. "
                    "Please share again straight from the app without editing.")
    if not (p.get("full_test") is True and p.get("mode") == "full"):
        errs.append("Only FULL bit-by-bit tests are accepted (quick tests can miss fake cards).")
    if not (p.get("source") == "raw" and p.get("destructive") is True):
        errs.append("Only DESTRUCTIVE whole-card tests are accepted. In the app, tick '⚠ Full-card test' and test the card again. "
                    "It erases the card's data (it doesn't harm the card) and checks 100% of it.")
    for k in NUM_FIELDS:
        if not isinstance(p.get(k), (int, float)) or isinstance(p.get(k), bool) or p[k] < 0:
            errs.append(f"Field '{k}' is missing or not a number.")
    for k, n in STR_FIELDS.items():
        if not isinstance(p.get(k, ""), str) or len(p.get(k, "")) > n:
            errs.append(f"Field '{k}' is not valid.")
    if errs:
        return errs
    if p["coverage"] < 0.95:
        errs.append("Less than 95% of the card's free space was tested.")
    if p["passes"] < 1:
        errs.append("The test didn't finish a full write + verify pass.")
    if not p["brand"].strip():
        errs.append("Brand is empty - type the brand in the app and share again.")
    if p["labeled_gb"] <= 0:
        errs.append("Label size is empty - type the size printed on the card and share again.")
    if p["free_gb"] > p["shows_gb"] * 1.01 + 0.01 or p["written_gb"] > p["free_gb"] * 1.01 + 0.01 \
            or p["verified_gb"] > p["written_gb"] + 0.01:
        errs.append("The sizes in this result don't add up.")
    for k in ("write_avg", "read_avg", "write_max", "read_max"):
        if not 0 < p[k] <= 1200:
            errs.append(f"{k.replace('_', ' ')} of {p[k]} MB/s isn't possible for an SD card.")
    if p["write_avg"] > 0 and p["read_avg"] > 0:
        need = (p["written_gb"] * 1000 / p["write_avg"] + p["written_gb"] * 1000 / p["read_avg"]) / 60 * p["passes"]
        if need > p["duration_min"] * 1.5 + 2:
            errs.append("The test time is too short for the amount of data and speeds reported.")
    if p["grade"] not in "ABCDF" or not p["grade"]:
        errs.append("Grade is not valid.")
    if p["bad_mib"] == 0 and not p["verdict"].startswith("PASS"):
        errs.append("Verdict doesn't match the error count.")
    if p["fake"] and p["bad_mib"] == 0:
        errs.append("Marked as fake but no bad data was found.")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(p.get("color", ""))):
        errs.append("Card color is not valid.")
    if not re.fullmatch(r"[0-9a-f]{32}", p["test_id"]):
        errs.append("Test ID is not valid.")
    elif any(c.get("test_id") == p["test_id"] for c in db):
        errs.append("This exact test is already in the database - thanks!")
    today = datetime.date.today().isoformat()
    if sum(1 for c in db if c.get("submitted_by") == user and c.get("added") == today) >= MAX_PER_USER_PER_DAY:
        errs.append(f"Daily limit of {MAX_PER_USER_PER_DAY} cards per person reached - try again tomorrow.")
    return errs


def clean(p):
    out = {}
    for k, n in STR_FIELDS.items():
        out[k] = re.sub(r"[<>\x00-\x1f]", "", p.get(k, ""))[:n].strip()
    for k in NUM_FIELDS:
        out[k] = p[k]
    out["fake"] = bool(p["fake"])
    out["destructive"] = bool(p.get("destructive"))
    out["score"] = p.get("score") if isinstance(p.get("score"), int) else None
    out["color"] = p["color"]
    return out


def write_out(status, msg, close):
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"status={status}\n")
            f.write(f"close={'yes' if close else 'no'}\n")
            f.write(f"message<<EOF_MSG_7d1\n{msg}\nEOF_MSG_7d1\n")
    print(status)
    print(msg)


OWNER_ROLE = "OWNER"          # only the owner of this repository can remove cards


def remove_cards(test_ids, db):
    removed = []
    for tid in test_ids:
        for c in [c for c in db if c.get("test_id") == tid]:
            db.remove(c); removed.append(c)
    return removed


def card_names(cards):
    return ", ".join(f"{c.get('brand', '')} {c.get('model', '')} {c.get('labeled_gb', 0):g} GB".strip() for c in cards)


def save_db(db):
    with open(DB, "w", encoding="utf-8") as f:
        json.dump(db, f, indent=1, ensure_ascii=False)
        f.write("\n")


def ids_in(text):
    return list(dict.fromkeys(re.findall(r"\b[0-9a-f]{32}\b", text or "")))[:50]


def removal_issue(issue):
    """Issue titled [card-remove]. The owner's requests are done right away; anyone else's wait for the owner."""
    db = json.load(open(DB, encoding="utf-8")) if os.path.exists(DB) else []
    ids = ids_in(issue.get("body"))
    if not ids:
        return write_out("rejected", "❌ I couldn't find which test to remove. Please use the Remove button in the app or on the website.", True)
    found = [c for c in db if c.get("test_id") in ids]
    if not found:
        return write_out("noop", "Nothing to remove: that test isn't in the database (maybe it was already removed).", True)
    if issue.get("author_association") != OWNER_ROLE:
        return write_out("noop", f"📨 Removal request received for: {card_names(found)}.\n\n"
                                 "Only the database owner can remove cards. They'll review this request. "
                                 "(Owner: comment `/approve` to remove it, or close this to keep it.)", False)
    removed = remove_cards(ids, db)
    save_db(db)
    write_out("ok", f"🗑 Removed from the community database: {card_names(removed)}.", True)


def add_photos(ev):
    """Someone commented on a shared card's post. If it's the person who shared it and they added photos, save them."""
    issue, comment = ev["issue"], ev["comment"]
    who = (comment.get("user") or {}).get("login", "")
    if (comment.get("user") or {}).get("type") == "Bot":
        return write_out("", "", False)
    body = (comment.get("body") or "").strip()
    if re.match(r"^/(remove|delete|approve)\b", body, re.I):
        if comment.get("author_association") != OWNER_ROLE:
            return write_out("noop", "⚠ Only the database owner can remove cards.", False)
        db = json.load(open(DB, encoding="utf-8")) if os.path.exists(DB) else []
        if (issue.get("title") or "").startswith("[card-remove]"):      # owner approves someone's request
            ids = ids_in(issue.get("body"))
        else:                                                          # owner removes the card shared in this post
            ids = [c["test_id"] for c in db if c.get("issue") == issue.get("number") and c.get("test_id")]
        removed = remove_cards(ids, db)
        if removed:
            save_db(db)
            return write_out("ok", f"🗑 Removed from the community database: {card_names(removed)}.", True)
        return write_out("noop", "Nothing to remove: it isn't in the database anymore.", True)
    if who != (issue.get("user") or {}).get("login"):
        return write_out("", "", False)                 # only the tester can add photos; stay quiet otherwise
    new = find_photos(comment.get("body"))
    if not new:
        return write_out("", "", False)
    db = json.load(open(DB, encoding="utf-8")) if os.path.exists(DB) else []
    entry = next((c for c in db if c.get("issue") == issue.get("number")), None)
    if not entry:
        return write_out("", "", False)
    have = entry.get("photos") or []
    added = [u for u in new if u not in have][:max(0, MAX_PHOTOS - len(have))]
    if not added:
        return write_out("noop", f"📷 This card already has the most photos allowed ({MAX_PHOTOS}).", False)
    entry["photos"] = have + added
    with open(DB, "w", encoding="utf-8") as f:
        json.dump(db, f, indent=1, ensure_ascii=False)
        f.write("\n")
    write_out("ok", f"📷 Added {len(added)} photo(s) to this card on the community page. Thanks!", False)


def main():
    ev_path = os.environ.get("GITHUB_EVENT_PATH")
    if ev_path:
        ev = json.load(open(ev_path, encoding="utf-8"))
        if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment":
            return add_photos(ev)
        issue = ev["issue"]
    else:  # local test: python add_card.py issue.json
        issue = json.load(open(sys.argv[1], encoding="utf-8"))
    if (issue.get("title") or "").startswith("[card-remove]"):
        return removal_issue(issue)
    body = issue.get("body") or ""
    user = (issue.get("user") or {}).get("login", "someone")
    num = issue.get("number", 0)
    db = json.load(open(DB, encoding="utf-8")) if os.path.exists(DB) else []

    m = re.search(r"```json\s*(\{.*?\})\s*```", body, re.S)
    payload = None
    if m:
        try:
            payload = json.loads(m.group(1))
        except Exception:
            payload = None
    if not isinstance(payload, dict):
        errs = ["I couldn't find the test result in this post. Please share straight from the app."]
    else:
        errs = validate(payload, db, user)

    if errs:
        status = "rejected"
        msg = ("❌ **Not added to the community database.**\n\n" + "\n".join(f"- {e}" for e in errs)
               + "\n\nOnly unedited results from a *destructive whole-card test* in Modern Day SD Card Validator are accepted.")
    else:
        status = "ok"
        entry = clean(payload)
        entry.update({"submitted_by": user, "issue": num, "added": datetime.date.today().isoformat()})
        photos = find_photos(body.replace(m.group(0), ""))[:MAX_PHOTOS]
        if photos:
            entry["photos"] = photos
        db.insert(0, entry)
        with open(DB, "w", encoding="utf-8") as f:
            json.dump(db, f, indent=1, ensure_ascii=False)
            f.write("\n")
        size = f"{entry['labeled_gb']:g} GB"
        msg = (f"✅ **Added!** {entry['brand']} {entry['model']} {size} - {entry['verdict']} (grade {entry['grade']}).\n\n"
               f"Write {entry['write_avg']} MB/s · read {entry['read_avg']} MB/s. Thanks for helping everyone buy real cards!\n\n"
               + (f"📷 {len(photos)} photo(s) added.\n\n" if photos else
                  "📷 Want to add a photo of the card? Drag it into a comment here and it'll be added.\n\n") +
               f"It will show up on the community page in a minute or two: "
               f"https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/")
    write_out(status, msg, True)


if __name__ == "__main__":
    main()
