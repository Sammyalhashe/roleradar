"""Strip a person's name, email, phone numbers and links from exported resume text, then delete the
identity file. Prints counts only; never prints resume text."""

import argparse
import json
import re
from pathlib import Path

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL = re.compile(r"(?:https?://|www\.)\S+|(?:linkedin|github)\.com/\S*", re.I)
PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{7,}\d)(?!\d)")


def name_pattern(names: list[str]) -> re.Pattern[str]:
    parts = {w for n in names for w in re.split(r"[\s@._-]+", n) if len(w) >= 3}
    return re.compile(r"\b(?:" + "|".join(re.escape(p) for p in sorted(parts, key=len, reverse=True)) + r")\b", re.I)


def redact(text: str, names: re.Pattern[str]) -> tuple[str, dict[str, int]]:
    counts = {}
    for label, pattern, token in (("email", EMAIL, "[EMAIL]"), ("url", URL, "[LINK]"), ("phone", PHONE, "[PHONE]"), ("name", names, "[NAME]")):
        text, counts[label] = pattern.subn(token, text)
    return text, counts


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--also", nargs="*", default=[], help="extra name words to redact")
    args = parser.parse_args()
    info_path = args.data / "userinfo.json"
    info = json.loads(info_path.read_text())[0] if info_path.exists() else {}
    names = name_pattern([info.get("name") or "", info.get("email") or "", *args.also])
    resumes = json.loads((args.data / "resumes.json").read_text())
    for r in resumes:
        for field in ("extracted_text", "standing_context", "learned_preferences", "label"):
            r[field], counts = redact(r[field] or "", names)
            print(f"resume {r['id']} {field}: {counts}")
    (args.data / "resumes.json").write_text(json.dumps(resumes))
    residual = sum(len(p.findall(r["extracted_text"])) for r in resumes for p in (EMAIL, PHONE, names))
    print("residual identifiers after redaction:", residual)
    info_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
