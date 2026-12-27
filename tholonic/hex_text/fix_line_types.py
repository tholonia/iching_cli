#!/usr/bin/env python3
"""
Fix the line_type arrays in all hexagram JSON files.
Derives the correct bottom-to-top (line1..line6) order from binary_sequence,
where LSB = line 1 (bottom) and bit 5 = line 6 (top).
"""

import json
import glob
import os

REGEN_DIR = os.path.dirname(os.path.abspath(__file__))

def binary_sequence_to_line_types(binary_sequence: int) -> list[str]:
    """
    Convert a 6-bit binary_sequence to a list of 6 line types,
    ordered bottom to top (index 0 = line 1, index 5 = line 6).
    LSB corresponds to line 1 (bottom).
    Yang = 1, Yin = 0.
    """
    lines = []
    for bit in range(6):
        if (binary_sequence >> bit) & 1:
            lines.append("yang")
        else:
            lines.append("yin")
    return lines  # [line1, line2, line3, line4, line5, line6]

def fix_file(filepath: str) -> tuple[bool, str]:
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)

    binary_sequence = data.get("binary_sequence")
    if binary_sequence is None:
        return False, "no binary_sequence field"

    correct = binary_sequence_to_line_types(binary_sequence)
    current = data.get("line_type", [])

    if current == correct:
        return False, "already correct"

    data["line_type"] = correct

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")

    return True, f"{current} → {correct}"

def main():
    files = sorted(glob.glob(os.path.join(REGEN_DIR, "*.json")))
    # exclude this script if accidentally matched
    files = [f for f in files if not f.endswith("fix_line_types.py")]

    changed = 0
    for filepath in files:
        name = os.path.basename(filepath)
        try:
            updated, msg = fix_file(filepath)
            if updated:
                print(f"  FIXED  {name}: {msg}")
                changed += 1
            else:
                print(f"  ok     {name}: {msg}")
        except Exception as e:
            print(f"  ERROR  {name}: {e}")

    print(f"\nDone. {changed}/{len(files)} files updated.")

if __name__ == "__main__":
    main()
