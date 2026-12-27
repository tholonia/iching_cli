#!/usr/bin/env python3
"""
I Ching Web GUI — a Flask web interface for the iching_cli project.

Runs a local web server on port 5641 with three tabs:

  1. CAST      — ask a question, cast a full reading (with optional
                 true-random mode via RANDOM.ORG), comment on the result
  2. BY BINARY — look up a hexagram by its binary value (bseq 0-63)
  3. BY CLASSIC— look up a hexagram by its classic I-Ching order (cseq 1-64)

Comments are stored in the accounts database `comments` table, one row per note,
tied to the account that saved it and the hexagram's binary value.

This file is NEW code; throw.py and update.py are NOT modified.
The divination engine below (DivideStalks ... LineCast, b2c/c2b dicts,
hexagram_to_trigrams, etc.) is ported verbatim from throw.py so the GUI
produces identical casts. Keep this block in sync if throw.py changes.

Run:    ./gui.py           (then it opens http://localhost:5641)
"""

import datetime
import html
import json
import os
import random
import re
import sqlite3
import threading
import webbrowser

import requests
from flask import Flask, abort, redirect, render_template, request, send_from_directory, session, url_for
from jinja2 import Environment, DictLoader

PORT = 5641

# ══════════════════════════════════════════════════════════════════════════════
# Divination engine — ported verbatim from throw.py (do not diverge casually)
# ══════════════════════════════════════════════════════════════════════════════


def get_true_random_number(min_val, max_val):
    """Get a true random number from random.org (ported from throw.py)."""
    url = f"https://www.random.org/integers/?num=1&min={min_val}&max={max_val}&col=1&base=10&format=plain&rnd=new"
    response = requests.get(url, timeout=15)
    if response.status_code == 200:
        return int(response.text.strip())
    raise Exception(f"Error fetching random number: {response.status_code}")


def binary_to_decimal(binary_str):
    """Convert a binary string to a decimal number (ported from throw.py)."""
    return int(binary_str, 2)


def decimal_to_six_digit_binary(decimal_number):
    """Convert 0-63 to a six-digit binary string (ported from throw.py)."""
    if decimal_number < 0 or decimal_number >= 64:
        raise ValueError("Number must be between 0 and 63 inclusive.")
    return format(decimal_number, '06b')


def bits_bottom_first(bseq):
    """The six lines of a hexagram, index 0 = the bottom line.

    The binary value's 1's place is the bottom line and its 32's place is
    the top line. Binary 2 (000010) is therefore a yang line in the second
    place from the bottom.
    """
    return [int(c) for c in reversed(decimal_to_six_digit_binary(bseq))]


def lst2str(num_list):
    """Convert a list of ints to a concatenated digit string (ported from throw.py)."""
    return ''.join(map(str, num_list))


# Cast state — same global-variable design as throw.py so the port stays diffable
true_random = False
Stalks = 50
HandPile = 0
EastPile = 0
WestPile = 0
EastRemainder = 0
WestRemainder = 0
CountValue1 = 0
CountValue2 = 0
CountValue3 = 0
LineValue = 0
line_vals = []


def DivideStalks(YarrowStalks):
    """Divide stalks into East/West piles (ported verbatim from throw.py)."""
    global HandPile, EastPile, WestPile
    global true_random
    if true_random:
        WestPile = get_true_random_number(1, YarrowStalks)
    else:
        WestPile = random.randint(1, YarrowStalks)
    EastPile = YarrowStalks - WestPile
    WestPile -= 1
    HandPile = 1


def DivideEastAndWest():
    """Compute pile remainders mod 4 (ported verbatim from throw.py)."""
    global EastRemainder, WestRemainder, HandPile
    EastRemainder = EastPile % 4
    WestRemainder = WestPile % 4
    if EastRemainder == 0:
        EastRemainder = 4
    if WestRemainder == 0:
        WestRemainder = 4
    HandPile += EastRemainder + WestRemainder


def LineCast():
    """Cast one line via the yarrow-stalk method (ported verbatim from throw.py)."""
    global Stalks, CountValue1, CountValue2, CountValue3, LineValue
    Stalks = 49
    DivideStalks(Stalks)
    DivideEastAndWest()
    if EastRemainder + WestRemainder + 1 == 9:
        CountValue1 = 2
    elif EastRemainder + WestRemainder + 1 == 5:
        CountValue1 = 3
    Stalks -= HandPile
    DivideStalks(Stalks)
    DivideEastAndWest()
    if EastRemainder + WestRemainder + 1 == 8:
        CountValue2 = 2
    elif EastRemainder + WestRemainder + 1 == 4:
        CountValue2 = 3
    Stalks -= HandPile
    DivideStalks(Stalks)
    DivideEastAndWest()
    if EastRemainder + WestRemainder + 1 == 8:
        CountValue3 = 2
    elif EastRemainder + WestRemainder + 1 == 4:
        CountValue3 = 3
    LineValue = CountValue1 + CountValue2 + CountValue3


def hexagram_to_trigrams(hexlst):
    """Split hexagram into lower/upper trigram decimals (ported from throw.py)."""
    if len(hexlst) != 6:
        raise ValueError("Input list must contain exactly six elements.")
    if not all(x in (0, 1) for x in hexlst):
        raise ValueError("All elements in the input list must be either 0 or 1.")
    lval = binary_to_decimal(''.join(map(str, hexlst[:3])))
    uval = binary_to_decimal(''.join(map(str, hexlst[3:])))
    return lval, uval


def is_moving_lines(line_vals):
    """True if any line value is 6 or 9 (ported from throw.py)."""
    return any(line_val in (6, 9) for line_val in line_vals)


# Line pictures derived from the line value (6/7/8/9), mirroring the glyphs
# DrawLine produces in throw.py (∘ = old yin changing to yang, × = old yang
# changing to yin). Derived directly from values so pages render identically
# after a server restart without depending on cast-time globals.
PICS_FROM = {6: '━━━   ━━━∘', 7: '─────────', 8: '───   ───', 9: '━━━━━━━━━×'}
PICS_TO = {6: '─────────', 7: '─────────', 8: '───   ───', 9: '───   ───'}

# binary value (bseq 0-63) -> classical order (cseq 1-64); verbatim from throw.py
b2c_dict = {
    0: 2, 1: 24, 2: 7, 3: 19, 4: 15, 5: 36, 6: 46, 7: 11, 8: 16, 9: 51,
    10: 40, 11: 54, 12: 62, 13: 55, 14: 32, 15: 34, 16: 8, 17: 3, 18: 29,
    19: 60, 20: 39, 21: 63, 22: 48, 23: 5, 24: 45, 25: 17, 26: 47, 27: 58,
    28: 31, 29: 49, 30: 28, 31: 43, 32: 23, 33: 27, 34: 4, 35: 41, 36: 52,
    37: 22, 38: 18, 39: 26, 40: 35, 41: 21, 42: 64, 43: 38, 44: 56, 45: 30,
    46: 50, 47: 14, 48: 20, 49: 42, 50: 59, 51: 61, 52: 53, 53: 37, 54: 57,
    55: 9, 56: 12, 57: 25, 58: 6, 59: 10, 60: 33, 61: 13, 62: 44, 63: 1
}

# classical order (cseq 1-64) -> binary value (bseq 0-63); verbatim from throw.py
c2b_dict = {
    2: 0, 24: 1, 7: 2, 19: 3, 15: 4, 36: 5, 46: 6, 11: 7, 16: 8, 51: 9,
    40: 10, 54: 11, 62: 12, 55: 13, 32: 14, 34: 15, 8: 16, 3: 17, 29: 18,
    60: 19, 39: 20, 63: 21, 48: 22, 5: 23, 45: 24, 17: 25, 47: 26, 58: 27,
    31: 28, 49: 29, 28: 30, 43: 31, 23: 32, 27: 33, 4: 34, 41: 35, 52: 36,
    22: 37, 18: 38, 26: 39, 35: 40, 21: 41, 64: 42, 38: 43, 56: 44, 30: 45,
    50: 46, 14: 47, 20: 48, 42: 49, 59: 50, 61: 51, 53: 52, 37: 53, 57: 54,
    9: 55, 12: 56, 25: 57, 6: 58, 10: 59, 33: 60, 13: 61, 44: 62, 1: 63
}

# ══════════════════════════════════════════════════════════════════════════════
# Database layer — same files as the CLI (hexagrams.db / trigrams.db),
# but with parameterized queries and NULL-safe value fetching.
# ══════════════════════════════════════════════════════════════════════════════


def hval(key, bseq):
    """NULL-safe fetch of a hexagrams-table column by bseq (avoids the CLI's
    str(None) -> 'None' wart)."""
    conn = sqlite3.connect('hexagrams.db')
    try:
        row = conn.execute(f"SELECT {key} FROM hexagrams WHERE bseq = ?", (bseq,)).fetchone()
        if row is None or row[0] is None:
            return ""
        return str(row[0]).strip()
    finally:
        conn.close()


def tval(key, bseq):
    """NULL-safe fetch of an xref_trigrams-table column by bseq."""
    conn = sqlite3.connect('trigrams.db')
    try:
        row = conn.execute(f"SELECT {key} FROM xref_trigrams WHERE bseq = ?", (bseq,)).fetchone()
        if row is None or row[0] is None:
            return ""
        return str(row[0]).strip()
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════════════════
# Tholonic interpretation layer — from the I Ching Book project.
# hex_text/NN.json is keyed by King Wen order (cseq 1-64); images live in hex_image/.
# ══════════════════════════════════════════════════════════════════════════════

# Project-local copies of the Tholonic book assets (not symlinks to /home/jw/books).
_BASE = os.path.dirname(os.path.abspath(__file__))
REGEN_DIR = os.path.join(_BASE, 'tholonic', 'hex_text')
PROD_DIR = os.path.join(_BASE, 'tholonic', 'hex_image')

# Accounts live beside the app, separate from hexagrams.db, so one person's
# comments never land in the shared hexagram text the CLI also reads.
ACCOUNTS_DB = os.path.join(_BASE, 'accounts.db')
ACCOUNTS_SECRET = os.path.join(_BASE, 'accounts.secret')
ADMIN_PASSWORD_FILE = os.path.join(_BASE, 'accounts_admin.txt')
HEX_EDIT_FIELDS = ("title", "trans", "explanation", "judge_old", "judge_exp")


def accounts_conn():
    conn = sqlite3.connect(ACCOUNTS_DB)
    conn.row_factory = sqlite3.Row
    return conn


def init_accounts():
    """Create the account tables and, the first time, an admin login.
    Returns the new admin password, or None if admin already exists."""
    conn = accounts_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            bseq INTEGER NOT NULL,
            body TEXT NOT NULL,
            created TEXT NOT NULL
        );
    """)
    existing = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "notes" in existing:
        conn.execute("INSERT INTO comments (id, user_id, bseq, body, created) SELECT id, user_id, bseq, body, created FROM notes")
        conn.execute("DROP TABLE notes")
    created_password = None
    if conn.execute("SELECT id FROM users WHERE is_admin = 1").fetchone() is None:
        import secrets
        from werkzeug.security import generate_password_hash
        created_password = secrets.token_urlsafe(9)
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, created) VALUES (?,?,1,?)",
            ("admin", generate_password_hash(created_password),
             datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        with open(ADMIN_PASSWORD_FILE, "w") as f:
            f.write(f"username: admin\npassword: {created_password}\n")
        os.chmod(ADMIN_PASSWORD_FILE, 0o600)
    conn.commit()
    conn.close()
    return created_password


def load_secret():
    if os.path.isfile(ACCOUNTS_SECRET):
        with open(ACCOUNTS_SECRET) as f:
            return f.read().strip()
    secret = os.urandom(32).hex()
    with open(ACCOUNTS_SECRET, "w") as f:
        f.write(secret)
    os.chmod(ACCOUNTS_SECRET, 0o600)
    return secret


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    conn = accounts_conn()
    try:
        row = conn.execute(
            "SELECT id, username, is_admin FROM users WHERE id = ?", (uid,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        session.pop("user_id", None)
        return None
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


def notes_for(bseq, user_id=None):
    """Notes the current user (or a given user) saved on one hexagram."""
    if user_id is None:
        user = current_user()
        if not user:
            return []
        user_id = user["id"]
    conn = accounts_conn()
    try:
        rows = conn.execute(
            "SELECT id, bseq, body, created FROM comments WHERE user_id = ? AND bseq = ? ORDER BY id",
            (user_id, bseq),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def save_note(user_id, bseq, body):
    conn = accounts_conn()
    try:
        conn.execute(
            "INSERT INTO comments (user_id, bseq, body, created) VALUES (?,?,?,?)",
            (user_id, bseq, body, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()


def list_users():
    conn = accounts_conn()
    try:
        rows = conn.execute(
            "SELECT u.id, u.username, u.is_admin, u.created, "
            "(SELECT COUNT(*) FROM comments n WHERE n.user_id = u.id) AS n_notes "
            "FROM users u ORDER BY u.id"
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def hexagram_record(bseq):
    conn = sqlite3.connect("hexagrams.db")
    try:
        row = conn.execute(
            f"SELECT {', '.join(HEX_EDIT_FIELDS)} FROM hexagrams WHERE bseq = ?", (bseq,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {field: ("" if value is None else str(value)) for field, value in zip(HEX_EDIT_FIELDS, row)}


def update_hexagram_fields(bseq, fields):
    sets, vals = [], []
    for field in HEX_EDIT_FIELDS:
        if field in fields:
            sets.append(f"{field} = ?")
            vals.append(fields[field])
    if not sets:
        return
    vals.append(bseq)
    conn = sqlite3.connect("hexagrams.db")
    try:
        conn.execute(f"UPDATE hexagrams SET {', '.join(sets)} WHERE bseq = ?", vals)
        conn.commit()
    finally:
        conn.close()


def qident(name):
    """Quote a SQL identifier that has already been checked against the schema."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or ""):
        raise ValueError(name)
    return '"' + name + '"'


DATA_SOURCES = {
    "hexagrams": os.path.join(_BASE, "hexagrams.db"),
    "trigrams": os.path.join(_BASE, "trigrams.db"),
    "accounts": ACCOUNTS_DB,
}
DATA_TABLES = {
    "hexagrams": ("hexagrams",),
    "trigrams": ("xref_trigrams",),
    "accounts": ("users", "comments"),
}


def data_columns(db_key, table):
    if db_key not in DATA_TABLES or table not in DATA_TABLES[db_key]:
        return None
    conn = sqlite3.connect(DATA_SOURCES[db_key])
    try:
        rows = conn.execute(f"PRAGMA table_info({qident(table)})").fetchall()
    finally:
        conn.close()
    return [
        {"name": name, "type": typ or "", "notnull": bool(notnull), "pk": pk}
        for _cid, name, typ, notnull, _default, pk in rows
    ]


def data_pk(columns):
    keyed = [c["name"] for c in columns if c["pk"]]
    return keyed[0] if keyed else columns[0]["name"]


def data_preview_names(columns):
    """A few short columns for the row list, skipping the long text fields."""
    preferred = ("pseq", "title", "trans", "username", "is_admin", "user_id", "bseq", "body", "created")
    names = [c["name"] for c in columns if c["pk"] == 0 and c["name"] in preferred]
    if not names:
        names = [
            c["name"] for c in columns
            if c["pk"] == 0 and "TEXT" not in c["type"].upper()
            and not c["name"].endswith(("_exp", "_org"))
        ]
    return names[:5]


def data_is_long(column):
    typ = column["type"].upper()
    return "TEXT" in typ or column["name"] in ("comment", "password_hash", "body", "explanation")


def clip(value, limit=80):
    text = "" if value is None else str(value).replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def data_list(db_key, table):
    columns = data_columns(db_key, table)
    pk = data_pk(columns)
    show = [pk] + [name for name in data_preview_names(columns) if name != pk]
    conn = sqlite3.connect(DATA_SOURCES[db_key])
    try:
        sql = (
            "SELECT " + ", ".join(qident(name) for name in show)
            + f" FROM {qident(table)} ORDER BY {qident(pk)}"
        )
        fetched = conn.execute(sql).fetchall()
    finally:
        conn.close()
    rows = []
    for record in fetched:
        rows.append({
            "pk": record[0],
            "cells": [clip(value) for value in record],
        })
    return {"pk": pk, "headers": show, "rows": rows}


def data_row(db_key, table, pk_value):
    columns = data_columns(db_key, table)
    pk = data_pk(columns)
    conn = sqlite3.connect(DATA_SOURCES[db_key])
    try:
        row = conn.execute(
            f"SELECT * FROM {qident(table)} WHERE {qident(pk)} = ?", (pk_value,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {column["name"]: row[index] for index, column in enumerate(columns)}


def coerce_field(column, raw, existing):
    """Turn a form string into the value stored for one column."""
    raw = "" if raw is None else raw
    if column["name"] == "password_hash":
        if raw == "" and existing is not None:
            return existing
        if raw and ":" not in raw.split("$", 1)[0]:
            from werkzeug.security import generate_password_hash
            return generate_password_hash(raw)
        return raw
    if "INT" in column["type"].upper():
        if raw.strip() == "":
            return None
        return int(raw.strip())
    return raw


def save_data_row(db_key, table, original_pk, values):
    columns = data_columns(db_key, table)
    pk = data_pk(columns)
    existing = data_row(db_key, table, original_pk) if original_pk not in (None, "") else None
    stored = {}
    for column in columns:
        stored[column["name"]] = coerce_field(
            column, values.get(column["name"], ""),
            None if existing is None else existing.get(column["name"]),
        )
    conn = sqlite3.connect(DATA_SOURCES[db_key])
    try:
        if existing is None:
            names = [c["name"] for c in columns if not (c["pk"] and stored[c["name"]] is None)]
            conn.execute(
                f"INSERT INTO {qident(table)} ({', '.join(qident(n) for n in names)}) "
                f"VALUES ({', '.join('?' for _ in names)})",
                [stored[n] for n in names],
            )
            saved_pk = stored[pk]
            if saved_pk is None:
                saved_pk = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        else:
            assignments = [c["name"] for c in columns]
            conn.execute(
                f"UPDATE {qident(table)} SET {', '.join(qident(n) + ' = ?' for n in assignments)} "
                f"WHERE {qident(pk)} = ?",
                [stored[n] for n in assignments] + [original_pk],
            )
            saved_pk = stored[pk]
        conn.commit()
    finally:
        conn.close()
    return saved_pk


def delete_data_row(db_key, table, pk_value, acting_user):
    columns = data_columns(db_key, table)
    pk = data_pk(columns)
    if db_key == "accounts" and table == "users" and str(pk_value) == str(acting_user["id"]):
        raise ValueError("You cannot delete the account you are logged in with.")
    conn = sqlite3.connect(DATA_SOURCES[db_key])
    try:
        if db_key == "accounts" and table == "users":
            conn.execute("DELETE FROM comments WHERE user_id = ?", (pk_value,))
        conn.execute(f"DELETE FROM {qident(table)} WHERE {qident(pk)} = ?", (pk_value,))
        conn.commit()
    finally:
        conn.close()


def local_path(path):
    """A redirect target that stays on this server."""
    if path and path.startswith("/") and not path.startswith("//"):
        return path
    return None


NEW_ADMIN_PASSWORD = init_accounts()


def load_tholonic(cseq):
    """Load the Tholonic interpretation for a King Wen sequence number.
    Returns None if the JSON is missing or malformed."""
    path = os.path.join(REGEN_DIR, f"{cseq:02d}.json")
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    ta = d.get('tholonic_analysis', {}) or {}
    return {
        'code': d.get('hexagram_code', ''),
        'name': d.get('name', ''),
        'description': d.get('description', ''),
        'negotiation': ta.get('negotiation', ''),
        'limitation': ta.get('limitation', ''),
        'contribution': ta.get('contribution', ''),
        'significance': ta.get('significance_in_thologram', ''),
        'image_desc': (d.get('image', {}) or {}).get('description', ''),
        'image_file': (d.get('image', {}) or {}).get('file', f"{cseq:02d}.png"),
    }


def hex_ref(bseq):
    """Readable reference for a hexagram: 'c17 / b25, "Following"'."""
    return f'c{b2c_dict[bseq]} / b{bseq}, "{hval("trans", bseq)}"'


def suggested_prefix(bseq, relation, from_b=None, to_b=None, question=None):
    """Sentence-form comment prefix describing how this hexagram was reached.
    relation: 'CAUSE' (first of a changing pair), 'EFFECT' (second), or 'STATIC'."""
    asked = f'Asked "{question}". ' if question else ""
    if relation == 'STATIC':
        return (f'{asked}This appeared as a single hexagram with no moving lines: '
                f'{hex_ref(bseq)}.')
    if relation == 'CAUSE':
        return (f'{asked}This is the first hexagram that appeared, {hex_ref(from_b)}, '
                f'which changed to {hex_ref(to_b)}.')
    return (f'{asked}This is the second hexagram, {hex_ref(to_b)}, '
            f'which the first hexagram, {hex_ref(from_b)}, changed into.')


# ══════════════════════════════════════════════════════════════════════════════
# Reading construction
# ══════════════════════════════════════════════════════════════════════════════


def cast_hexagram():
    """Cast all six lines (same loop as throw.py's module-level cast).
    Returns (line_vals, from_binary_list, to_binary_list)."""
    # from/to transitions per line value — the exact mapping DrawLine applies
    # in throw.py: 6 old-yin (0->1), 7 yang (1->1), 8 yin (0->0), 9 old-yang (1->0)
    FROM_OF = {6: 0, 7: 1, 8: 0, 9: 1}
    TO_OF = {6: 1, 7: 1, 8: 0, 9: 0}
    lvals = []
    from_lst = []
    to_lst = []
    for _ in range(6):
        LineCast()
        lvals.append(LineValue)
        from_lst.append(FROM_OF[LineValue])
        to_lst.append(TO_OF[LineValue])
    return lvals, from_lst, to_lst


def build_hexagram_view(bseq, line_vals, mode, relation, from_b=None, to_b=None, question=None):
    """Collect everything the template needs about one hexagram.
    mode: 'from' shows the cast lines, 'to' shows the transformed lines."""
    lower_b, upper_b = hexagram_to_trigrams(bits_bottom_first(bseq))
    pics = PICS_FROM if mode == 'from' else PICS_TO
    # Lines rendered top-first. The binary string is stored bottom-first
    # (index 0 = line 1, "at the beginning"), so the picture is reversed and
    # cast index i is line number i+1.
    lines = [{'num': i + 1, 'pic': pics[line_vals[i]], 'val': line_vals[i],
              'changing': line_vals[i] in (6, 9)}
             for i in range(5, -1, -1)]

    # Moving-line texts, shown top-to-bottom to match the picture.
    # line_1..line_6 in the DB are numbered bottom-first ("at the beginning" = line_1).
    moving = []
    for cast_idx in range(5, -1, -1):
        if line_vals[cast_idx] in (6, 9):
            n = cast_idx + 1
            moving.append({
                'num': n,
                'name': hval(f'line_{n}', bseq),
                'org': hval(f'line_{n}_org', bseq),
                'exp': hval(f'line_{n}_exp', bseq),
            })

    return {
        'bseq': bseq,
        'cseq': b2c_dict[bseq],
        'title': hval('title', bseq),
        'trans': hval('trans', bseq),
        'pseq': hval('pseq', bseq),
        'upper': {
            'trans': tval('trans', upper_b), 'title': tval('title', upper_b),
            'element': tval('t_element', upper_b), 'polarity': tval('polarity', upper_b),
            'planet': tval('planet', upper_b),
        },
        'lower': {
            'trans': tval('trans', lower_b), 'title': tval('title', lower_b),
            'element': tval('t_element', lower_b), 'polarity': tval('polarity', lower_b),
            'planet': tval('planet', lower_b),
        },
        'explanation': hval('explanation', bseq),
        'judge_old': hval('judge_old', bseq),
        'judge_exp': hval('judge_exp', bseq),
        'tholonic': load_tholonic(b2c_dict[bseq]),
        'lines': lines,
        'moving': moving,
        'prefix': suggested_prefix(bseq, relation, from_b, to_b, question),
    }


def build_static_view(bseq):
    """Build a view of a fixed (non-cast) hexagram: all lines stable,
    derived from the hexagram's own binary pattern."""
    bits = bits_bottom_first(bseq)
    lvals = [7 if bit else 8 for bit in bits]   # stable yang / stable yin
    return build_hexagram_view(bseq, lvals, 'from', 'STATIC', bseq, bseq)


def rebuild(snap):
    """Rebuild the reading view from the session snapshot (fresh DB reads)."""
    from_b, to_b, lvals = snap["from_b"], snap["to_b"], snap["line_vals"]
    moving = is_moving_lines(lvals)
    question = snap.get("question")
    first = build_hexagram_view(from_b, lvals, 'from',
                                "CAUSE" if moving else "STATIC", from_b, to_b, question)
    second = build_hexagram_view(to_b, lvals, 'to', "EFFECT", from_b, to_b, question) if moving else None
    return {
        "question": snap["question"],
        "true_random": snap["true_random"],
        "ts": snap["ts"],
        "moving": moving,
        "first": first,
        "second": second,
    }


# ══════════════════════════════════════════════════════════════════════════════
# Flask app + templates
# ══════════════════════════════════════════════════════════════════════════════

app = Flask(__name__)
app.secret_key = load_secret()


@app.context_processor
def inject_user():
    return {"user": current_user(), "notes_for": notes_for}

BASE = """
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>I Ching</title>
<style>
  body { background:#14110f; color:#d8d2c4; font-family: Georgia, 'Times New Roman', serif;
         max-width: 860px; margin: 2rem auto; padding: 0 1rem; line-height:1.55; }
  h1 { color:#c9a227; font-weight:normal; letter-spacing:.08em; margin-bottom:0; }
  h2 { color:#c9a227; font-weight:normal; font-size:1.15rem; border-bottom:1px solid #3a332b; padding-bottom:.25rem; }
  nav { margin:.6rem 0 1.2rem; border-bottom:1px solid #3a332b; }
  nav a { display:inline-block; padding:.4rem 1rem .45rem; margin-right:.3rem;
          color:#a89f8d; text-decoration:none; border:1px solid #3a332b; border-bottom:0;
          border-radius:6px 6px 0 0; background:#1a1613; }
  nav a.active { color:#c9a227; background:#1d1916; }
  nav a:hover { color:#e0b52f; }
  .card { background:#1d1916; border:1px solid #3a332b; border-radius:8px; padding:1rem 1.25rem; margin:1rem 0; }
  textarea { width:100%; background:#0f0d0b; color:#d8d2c4;
             border:1px solid #4a4238; border-radius:4px; padding:.5rem;
             font-family:inherit; font-size:1rem; box-sizing:border-box; min-height:7em; }
  input[type=number], input[type=text], input[type=password] {
                       background:#0f0d0b; color:#d8d2c4; border:1px solid #4a4238;
                       border-radius:4px; padding:.5rem; font-size:1rem; }
  input[type=number] { width:7rem; font-size:1.1rem; }
  input[type=text], input[type=password] { width:16rem; }
  button { background:#c9a227; color:#14110f; border:0; border-radius:4px;
           padding:.55rem 1.4rem; font-size:1rem; cursor:pointer; font-family:inherit; }
  button:hover { background:#e0b52f; }
  .hexlines { font-family: monospace; font-size: 1.6rem; line-height: 1.35; text-align:center; }
  .changing { color:#e06c5a; }
  .stable   { color:#d8d2c4; }
  .label { color:#8d8272; font-size:.8rem; letter-spacing:.08em; text-transform:uppercase; }
  .meta  { color:#a89f8d; }
  blockquote { border-left:3px solid #3a332b; margin:.4rem 0; padding-left:.9rem;
               color:#bdb4a3; white-space:pre-wrap; }
  .comment-old { white-space:pre-wrap; color:#bdb4a3; background:#171310;
                 border:1px solid #2c261f; border-radius:4px; padding:.6rem .8rem; margin:.5rem 0; }
  .pair { display:flex; gap:1rem; align-items:stretch; }
  .pair > .card { flex:1; }
  small.dim { color:#6f665a; }
  .error { color:#e06c5a; }
  a.jump { color:#c9a227; }
  input.wide { width:100%; box-sizing:border-box; }
  table.grid { width:100%; border-collapse:collapse; font-size:.92rem; }
  table.grid th, table.grid td { border-bottom:1px solid #3a332b; padding:.35rem .45rem; text-align:left; vertical-align:top; }
  table.grid td { max-width:18rem; }
  .tholonic { border-left:3px solid #4a4238; padding-left:.9rem; margin-top:.3rem; }
  .tholonic-img { max-width:200px; max-height:200px; border-radius:6px; border:1px solid #3a332b; flex-shrink:0; }
</style>
</head>
<body>
<h1>&#11041; I Ching</h1>

<nav>
  <a href="{{ url_for('index') }}" class="{{ 'active' if tab == 'main' }}">Cast</a>
  <a href="{{ url_for('by_binary') }}" class="{{ 'active' if tab == 'binary' }}">By Binary</a>
  <a href="{{ url_for('by_classic') }}" class="{{ 'active' if tab == 'classic' }}">By Classic</a>
  {% if user and user.is_admin %}
  <a href="{{ url_for('admin') }}" class="{{ 'active' if tab == 'admin' }}">Admin</a>
  {% endif %}
  <span style="float:right">
  {% if user %}
    <span class="meta">{{ user.username }}</span>
    <a href="{{ url_for('logout') }}">Log out</a>
  {% else %}
    <a href="{{ url_for('login') }}" class="{{ 'active' if tab == 'login' }}">Log in</a>
  {% endif %}
  </span>
</nav>

{% block content %}{% endblock %}

<small class="dim">iching_cli web gui &mdash; port {{ port }} &mdash; readings are open to everyone; comments belong to the account that saved them</small>
</body>
</html>
"""

MAIN = """
{% extends 'base.html' %}

{% macro hexcard(hx, heading, show_moving) %}
<div class="card">
  <div class="label">{{ heading }}</div>
  <div class="hexlines">
    {% for l in hx.lines %}
    <div class="{{ 'changing' if l.changing else 'stable' }}">{{ l.pic }}</div>
    {% endfor %}
  </div>
  <h2>{{ hx.cseq }}. {{ hx.title }}</h2>
  <div class="meta">{{ hx.trans }} &mdash; b{{ hx.bseq }} &mdash; I-Ching order {{ hx.pseq }}</div>
  <div class="meta" style="margin-top:.4rem">
    <b>Upper:</b> {{ hx.upper.trans }} ({{ hx.upper.title }}), {{ hx.upper.element }}, {{ hx.upper.polarity }}, {{ hx.upper.planet }}<br>
    <b>Lower:</b> {{ hx.lower.trans }} ({{ hx.lower.title }}), {{ hx.lower.element }}, {{ hx.lower.polarity }}, {{ hx.lower.planet }}
  </div>
  <div class="label" style="margin-top:.8rem">Explanation</div>
  <blockquote>{{ hx.explanation }}</blockquote>
  <div class="label">Judgment</div>
  <blockquote>{{ hx.judge_old }}</blockquote>
  <div class="label">Judgment Explanation</div>
  <blockquote>{{ hx.judge_exp }}</blockquote>
  {% if hx.tholonic %}
  <div class="label" style="margin-top:.9rem">Tholonic Interpretation</div>
  <div class="tholonic">
    <div style="display:flex; gap:1rem; align-items:flex-start; margin-top:.4rem;">
      <img src="{{ url_for('hex_image', filename=hx.tholonic.image_file) }}"
           alt="{{ hx.tholonic.name }}" class="tholonic-img">
      <div style="flex:1">
        <div><b>{{ hx.tholonic.code }} {{ hx.tholonic.name }}</b></div>
        <blockquote>{{ hx.tholonic.description }}</blockquote>
      </div>
    </div>
    <div class="label" style="margin-top:.6rem">Negotiation</div>
    <blockquote>{{ hx.tholonic.negotiation }}</blockquote>
    <div class="label">Limitation</div>
    <blockquote>{{ hx.tholonic.limitation }}</blockquote>
    <div class="label">Contribution</div>
    <blockquote>{{ hx.tholonic.contribution }}</blockquote>
    <div class="label">Significance in Thologram</div>
    <blockquote>{{ hx.tholonic.significance }}</blockquote>
    <div class="label">Image</div>
    <blockquote>{{ hx.tholonic.image_desc }}</blockquote>
  </div>
  {% endif %}
  {% if show_moving and hx.moving %}
  <div class="label" style="margin-top:.8rem">Moving Lines</div>
    {% for m in hx.moving %}
  <div style="margin-top:.5rem">
    <div class="label">Line {{ m.num }}</div>
    <b>{{ m.name }}</b>
    <blockquote><i>{{ m.org }}</i><br>{{ m.exp }}</blockquote>
  </div>
    {% endfor %}
  {% endif %}
  <div class="label" style="margin-top:.8rem">Your comments</div>
  {% if user %}
    {% set mine = notes_for(hx.bseq) %}
    {% if mine %}
      {% for n in mine %}
      <div class="comment-old">{{ n.body }}</div>
      {% endfor %}
    {% else %}
      <small class="dim">None of yours on this hexagram yet.</small>
    {% endif %}
  {% else %}
    <small class="dim">Log in to keep comments of your own.</small>
  {% endif %}
</div>
{% endmacro %}

{% block content %}
<form method="post" action="{{ url_for('cast') }}">
  <div class="card">
    <div class="label">Question</div>
    <textarea name="question" placeholder="Ask&hellip;">{{ session.get('question','') }}</textarea>
    <div style="margin-top:.6rem; display:flex; justify-content:space-between; align-items:center;">
      <label><input type="checkbox" name="true_random" value="1"
        {% if session.get('true_random') %}checked{% endif %}>
        true random (RANDOM.ORG &mdash; slow, authentic)</label>
      <button type="submit">Cast &#9737;</button>
    </div>
  </div>
</form>

{% if reading %}
  <div class="card">
    <div class="label">Question</div>
    <div>&ldquo;{{ reading.question }}&rdquo;</div>
    <small class="dim">cast {{ reading.ts }} &mdash;
      {% if reading.true_random %}true random (RANDOM.ORG){% else %}pseudo-random{% endif %}</small>
  </div>

  {% if reading.moving %}
  <div class="pair">
    {{ hexcard(reading.first, 'First Hexagram', true) }}
    {{ hexcard(reading.second, 'Second Hexagram (changes to)', false) }}
  </div>
  {% else %}
  {{ hexcard(reading.first, 'Hexagram (no moving lines)', false) }}
  {% endif %}

  {% for hx in [reading.first, reading.second] if hx %}
  <div class="card">
    <h2>Comments &mdash; {{ hx.title }} <small class="dim">(b{{ hx.bseq }} / c{{ hx.cseq }})</small></h2>
    {% if user %}
      {% set mine = notes_for(hx.bseq) %}
      {% if mine %}
      <div class="label">Yours</div>
        {% for n in mine %}
        <div class="comment-old">{{ n.body }}</div>
        {% endfor %}
      {% else %}
      <small class="dim">Nothing saved here yet. The box starts with a sentence describing this reading; add your own words to it.</small>
      {% endif %}
      <form method="post" action="{{ url_for('comment') }}">
        <input type="hidden" name="bseq" value="{{ hx.bseq }}">
        <input type="hidden" name="back_to" value="{{ url_for('index') }}">
        <textarea name="text">{{ hx.prefix }}</textarea>
        <div style="margin-top:.5rem; text-align:right;">
          <button type="submit">Save to my comments</button>
        </div>
      </form>
    {% else %}
      <small class="dim">Casting and reading work without an account. <a class="jump" href="{{ url_for('login') }}">Log in</a>
      or <a class="jump" href="{{ url_for('register') }}">create one</a> to save this comment.</small>
    {% endif %}
  </div>
  {% endfor %}
{% endif %}
{% endblock %}
"""

LOOKUP = """
{% extends 'base.html' %}
{% from 'main.html' import hexcard %}

{% block content %}
<form method="get" action="{{ url_for('by_binary' if tab == 'binary' else 'by_classic') }}">
  <div class="card" style="display:flex; gap:1rem; align-items:center;">
    {% if tab == 'binary' %}
    <div class="label">Binary value (0&ndash;63)</div>
    <input type="number" name="b" min="0" max="63" value="{{ queried if queried is not none else '' }}">
    {% else %}
    <div class="label">Classic I-Ching order (1&ndash;64)</div>
    <input type="number" name="c" min="1" max="64" value="{{ queried if queried is not none else '' }}">
    {% endif %}
    <button type="submit">Show</button>
    {% if err %}<span class="error">{{ err }}</span>{% endif %}
  </div>
</form>

{% if hx %}
  {{ hexcard(hx, 'Hexagram b' ~ hx.bseq ~ ' / c' ~ hx.cseq, false) }}

  <div class="card">
    <h2>Comments &mdash; {{ hx.title }} <small class="dim">(b{{ hx.bseq }} / c{{ hx.cseq }})</small></h2>
    {% if user %}
      {% set mine = notes_for(hx.bseq) %}
      {% if mine %}
      <div class="label">Yours</div>
        {% for n in mine %}
        <div class="comment-old">{{ n.body }}</div>
        {% endfor %}
      {% else %}
      <small class="dim">Nothing saved here yet.</small>
      {% endif %}
      <form method="post" action="{{ url_for('comment') }}">
        <input type="hidden" name="bseq" value="{{ hx.bseq }}">
        <input type="hidden" name="back_to" value="{{ request.full_path }}">
        <textarea name="text"></textarea>
        <div style="margin-top:.5rem; text-align:right;">
          <button type="submit">Save to my comments</button>
        </div>
      </form>
    {% else %}
      <small class="dim">Looking up hexagrams works without an account. <a class="jump" href="{{ url_for('login') }}">Log in</a>
      or <a class="jump" href="{{ url_for('register') }}">create one</a> to save a comment.</small>
    {% endif %}
  </div>
{% endif %}
{% endblock %}
"""

ACCOUNT = """
{% extends 'base.html' %}
{% block content %}
<div class="card" style="max-width:28rem">
  <div class="label">{{ heading }}</div>
  {% if error %}<div class="error" style="margin:.4rem 0">{{ error }}</div>{% endif %}
  <form method="post">
    <div style="margin:.6rem 0">
      <div class="label">Username</div>
      <input type="text" name="username" value="{{ username or '' }}" autocomplete="username" required>
    </div>
    <div style="margin:.6rem 0">
      <div class="label">Password</div>
      <input type="password" name="password" autocomplete="{{ 'current-password' if mode == 'login' else 'new-password' }}" required>
    </div>
    <button type="submit">{{ heading }}</button>
  </form>
  <div style="margin-top:.8rem">
  {% if mode == 'login' %}
    No account yet? <a class="jump" href="{{ url_for('register') }}">Create one</a>
  {% else %}
    Already have one? <a class="jump" href="{{ url_for('login') }}">Log in</a>
  {% endif %}
  </div>
</div>
{% endblock %}
"""

ADMIN = """
{% extends 'base.html' %}
{% block content %}
<div class="card">
  <div class="label">Database tables</div>
  <a class="jump" href="{{ url_for('admin_data') }}">Create, view, edit, and delete rows</a>
  <div class="meta" style="margin-top:.3rem">hexagrams, trigrams, accounts, and the comments saved by each account</div>
</div>
<div class="card">
  <div class="label">Accounts</div>
  {% for u in users %}
  <div style="display:flex; gap:1rem; align-items:center; margin:.35rem 0">
    <b>{{ u.username }}</b>
    <span class="meta">{% if u.is_admin %}admin{% else %}reader{% endif %} &middot; {{ u.n_notes }} comments</span>
    {% if u.id != user.id %}
    <form method="post" action="{{ url_for('admin_user') }}" style="margin:0">
      <input type="hidden" name="user_id" value="{{ u.id }}">
      <input type="hidden" name="action" value="toggle_admin">
      <button type="submit">{% if u.is_admin %}Remove admin{% else %}Make admin{% endif %}</button>
    </form>
    <form method="post" action="{{ url_for('admin_user') }}" style="margin:0">
      <input type="hidden" name="user_id" value="{{ u.id }}">
      <input type="hidden" name="action" value="delete">
      <button type="submit">Delete account</button>
    </form>
    {% endif %}
  </div>
  {% endfor %}
</div>

<div class="card">
  <div class="label">Edit a hexagram in the database</div>
  <form method="get" action="{{ url_for('admin') }}" style="display:flex; gap:1rem; align-items:center">
    <span class="meta">Classic order (1&ndash;64)</span>
    <input type="number" name="c" min="1" max="64" value="{{ cseq or '' }}">
    <button type="submit">Load</button>
  </form>
  <form method="get" action="{{ url_for('admin') }}" style="display:flex; gap:1rem; align-items:center; margin-top:.6rem">
    <span class="meta">Binary value (0&ndash;63)</span>
    <input type="number" name="b" min="0" max="63" value="{{ '' if bseq is none else bseq }}">
    <button type="submit">Load</button>
  </form>
  {% if record %}
  <form method="post" action="{{ url_for('admin_hexagram') }}" style="margin-top:1rem">
    <input type="hidden" name="bseq" value="{{ bseq }}">
    <div class="meta" style="margin-bottom:.5rem">classic {{ cseq }} &middot; binary {{ bseq }}</div>
    {% for field in fields %}
    <div class="label" style="margin-top:.6rem">{{ field }}</div>
    <textarea name="{{ field }}" style="min-height:4.5em">{{ record[field] }}</textarea>
    {% endfor %}
    <div style="margin-top:.6rem; text-align:right"><button type="submit">Save to hexagrams.db</button></div>
  </form>
  {% elif err %}<div class="error">{{ err }}</div>{% endif %}
</div>
{% endblock %}
"""

CRUD = """
{% extends 'base.html' %}
{% block content %}
<div class="card">
  <div class="label">Tables</div>
  <div style="display:flex; flex-wrap:wrap; gap:.4rem 1.2rem; margin-top:.4rem">
    {% for db_key, tables in catalog %}
      {% for name in tables %}
      <a class="jump" href="{{ url_for('admin_data', db=db_key, table=name) }}">{{ db_key }} / {{ name }}</a>
      {% endfor %}
    {% endfor %}
  </div>
</div>

{% if error %}<div class="card error">{{ error }}</div>{% endif %}

{% if listing %}
<div class="card">
  <div style="display:flex; justify-content:space-between; align-items:baseline">
    <h2 style="border:0">{{ db_key }} / {{ table }}</h2>
    <a class="jump" href="{{ url_for('admin_data', db=db_key, table=table, new=1) }}">New row</a>
  </div>
  <div class="meta">{{ listing.rows|length }} rows &middot; primary key {{ listing.pk }}</div>
  <table class="grid">
    <tr>{% for header in listing.headers %}<th>{{ header }}</th>{% endfor %}</tr>
    {% for row in listing.rows %}
    <tr>
      {% for cell in row.cells %}
      <td>{% if loop.first %}<a class="jump" href="{{ url_for('admin_data', db=db_key, table=table, pk=row.pk) }}">{{ cell }}</a>{% else %}{{ cell }}{% endif %}</td>
      {% endfor %}
    </tr>
    {% endfor %}
  </table>
</div>
{% endif %}

{% if fields %}
<div class="card">
  <h2>{% if original_pk != '' %}Edit row {{ original_pk }}{% else %}New row{% endif %}</h2>
  <form method="post" action="{{ url_for('admin_data_save') }}">
    <input type="hidden" name="db" value="{{ db_key }}">
    <input type="hidden" name="table" value="{{ table }}">
    <input type="hidden" name="original_pk" value="{{ original_pk }}">
    {% for field in fields %}
    <div class="label" style="margin-top:.7rem">{{ field.name }} <span class="meta">{{ field.type }}{% if field.pk %} &middot; primary key{% endif %}</span></div>
    {% if field.long %}
    <textarea name="f_{{ field.name }}">{{ field.value }}</textarea>
    {% else %}
    <input class="wide" type="text" name="f_{{ field.name }}" value="{{ field.value }}">
    {% endif %}
    {% endfor %}
    {% if db_key == 'accounts' and table == 'users' %}
    <small class="dim">For password_hash, type a new password in plain text and it will be stored hashed. Leave it unchanged to keep the current one.</small>
    {% endif %}
    <div style="margin-top:.8rem; display:flex; justify-content:space-between">
      {% if original_pk != '' %}
      <button type="submit" name="action" value="delete">Delete this row</button>
      {% else %}<span></span>{% endif %}
      <button type="submit" name="action" value="save">Save</button>
    </div>
  </form>
</div>
{% endif %}
{% endblock %}
"""

app.jinja_env.loader = DictLoader({
    'base.html': BASE,
    'main.html': MAIN,
    'lookup.html': LOOKUP,
    'account.html': ACCOUNT,
    'admin.html': ADMIN,
    'crud.html': CRUD,
})


@app.route("/", methods=["GET"])
def index():
    reading = None
    snap = session.get("reading")
    if snap:
        reading = rebuild(snap)
    return render_template('main.html', tab='main', reading=reading, port=PORT)


@app.route("/cast", methods=["POST"])
def cast():
    global true_random
    question = (request.form.get("question") or "").strip() or "(no question)"
    true_random = bool(request.form.get("true_random"))

    _line_vals, _from_lst, _to_lst = cast_hexagram()
    from_b = binary_to_decimal(lst2str(_from_lst))
    to_b = binary_to_decimal(lst2str(_to_lst))

    session["reading"] = {
        "question": question,
        "true_random": true_random,
        "from_b": from_b,
        "to_b": to_b,
        "line_vals": list(_line_vals),
        "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    session["question"] = question
    session["true_random"] = true_random
    return redirect(url_for("index"))


@app.route("/binary", methods=["GET"])
def by_binary():
    b = request.args.get('b', type=int)
    hx, err = None, None
    if b is not None:
        if 0 <= b <= 63:
            hx = build_static_view(b)
        else:
            err = "Binary value must be between 0 and 63 (inclusive)"
    return render_template('lookup.html', tab='binary', hx=hx, err=err,
                           queried=b, port=PORT)


@app.route("/classic", methods=["GET"])
def by_classic():
    c = request.args.get('c', type=int)
    hx, err = None, None
    if c is not None:
        if 1 <= c <= 64:
            hx = build_static_view(c2b_dict[c])
        else:
            err = "Classic value must be between 1 and 64 (inclusive)"
    return render_template('lookup.html', tab='classic', hx=hx, err=err,
                           queried=c, port=PORT)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    username = ""
    if request.method == "POST":
        from werkzeug.security import check_password_hash
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        conn = accounts_conn()
        try:
            row = conn.execute(
                "SELECT id, password_hash FROM users WHERE username = ?", (username,)
            ).fetchone()
        finally:
            conn.close()
        if row and check_password_hash(row["password_hash"], password):
            session["user_id"] = row["id"]
            return redirect(local_path(request.args.get("next")) or url_for("index"))
        error = "That username and password do not match."
    return render_template("account.html", tab="login", mode="login", heading="Log in",
                           error=error, username=username, port=PORT)


@app.route("/register", methods=["GET", "POST"])
def register():
    error = None
    username = ""
    if request.method == "POST":
        from werkzeug.security import generate_password_hash
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        if not re.fullmatch(r"[A-Za-z0-9_]{2,32}", username):
            error = "Use 2 to 32 letters, digits, or underscores."
        elif len(password) < 6:
            error = "Use a password of at least 6 characters."
        else:
            conn = accounts_conn()
            try:
                conn.execute(
                    "INSERT INTO users (username, password_hash, is_admin, created) VALUES (?,?,0,?)",
                    (username, generate_password_hash(password),
                     datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
                user_id = conn.execute(
                    "SELECT id FROM users WHERE username = ?", (username,)
                ).fetchone()["id"]
            except sqlite3.IntegrityError:
                error = "That username is already taken."
                user_id = None
            finally:
                conn.close()
            if user_id:
                session["user_id"] = user_id
                return redirect(url_for("index"))
    return render_template("account.html", tab="login", mode="register", heading="Create account",
                           error=error, username=username, port=PORT)


@app.route("/logout", methods=["GET"])
def logout():
    session.pop("user_id", None)
    return redirect(url_for("index"))


# Static web roots: every folder beside this file that contains an
# index.html is served at /<folder-name>/ — automatically. Add a new
# site by dropping a folder with index.html into the project root.
STATIC_SITES = {}
for _entry in sorted(os.listdir(_BASE)):
    _dir = os.path.join(_BASE, _entry)
    if os.path.isdir(_dir) and os.path.isfile(os.path.join(_dir, 'index.html')):
        STATIC_SITES[_entry] = _dir


@app.after_request
def static_site_headers(resp):
    """Cross-origin isolation for the static sites: voskletto's wasm memory
    is a SharedArrayBuffer, which needs COOP/COEP on the document. The
    sites only load same-origin resources, so require-corp is safe."""
    for name in STATIC_SITES:
        if request.path == "/" + name or request.path.startswith("/" + name + "/"):
            resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
            resp.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
            # Werkzeug labels .gz files with Content-Encoding: gzip, which
            # makes browsers transparently decompress them. Model tarballs
            # are gunzipped by voskletto itself, so serve them as plain
            # bytes, and keep Cloudflare from edge-caching a stale copy.
            if request.path.endswith(".gz"):
                resp.headers["Content-Type"] = "application/octet-stream"
                resp.headers.pop("Content-Encoding", None)
                resp.headers["Cache-Control"] = "no-store"
            break
    return resp


@app.route("/mindsite", strict_slashes=False)
@app.route("/mindsite/<path:filename>")
@app.route("/rviewing", strict_slashes=False)
@app.route("/rviewing/<path:filename>")
def static_site(filename="index.html"):
    """Serve static site folders (exposed via iching.tholonia.com).

    The URL prefix is whichever route matched; any folder with an
    index.html in the project root can be added to the decorators."""
    site = request.path.split("/")[1]
    directory = STATIC_SITES.get(site)
    if directory is None:
        abort(404)
    return send_from_directory(directory, filename)


@app.route("/hex_image/<path:filename>")
def hex_image(filename):
    """Serve hexagram images from tholonic/hex_image/."""
    return send_from_directory(PROD_DIR, filename)


@app.route("/comment", methods=["POST"])
def comment():
    user = current_user()
    back_to = local_path(request.form.get("back_to")) or url_for("index")
    if not user:
        return redirect(url_for("login", next=back_to))
    bseq = int(request.form.get("bseq", -1))
    text = (request.form.get("text") or "").strip()
    if 0 <= bseq <= 63 and text:
        save_note(user["id"], bseq, text)
    return redirect(back_to)


def require_admin():
    user = current_user()
    if not user or not user["is_admin"]:
        return None
    return user


@app.route("/admin", methods=["GET"])
def admin():
    if require_admin() is None:
        return redirect(url_for("login", next=url_for("admin")))
    cseq = request.args.get("c", type=int)
    b_arg = request.args.get("b", type=int)
    record, bseq, err = None, None, None
    if b_arg is not None:
        if 0 <= b_arg <= 63:
            bseq = b_arg
            cseq = b2c_dict[bseq]
            record = hexagram_record(bseq)
        else:
            err = "Binary value must be between 0 and 63."
    elif cseq is not None:
        if 1 <= cseq <= 64:
            bseq = c2b_dict[cseq]
            record = hexagram_record(bseq)
        else:
            err = "Classic value must be between 1 and 64."
    return render_template(
        "admin.html", tab="admin", users=list_users(), fields=HEX_EDIT_FIELDS,
        record=record, bseq=bseq, cseq=cseq, err=err, port=PORT,
    )


@app.route("/admin/hexagram", methods=["POST"])
def admin_hexagram():
    if require_admin() is None:
        return redirect(url_for("login"))
    bseq = int(request.form.get("bseq", -1))
    if 0 <= bseq <= 63:
        update_hexagram_fields(bseq, {field: request.form.get(field, "") for field in HEX_EDIT_FIELDS})
    return redirect(url_for("admin", c=b2c_dict.get(bseq, 1)))


@app.route("/admin/user", methods=["POST"])
def admin_user():
    admin_user_row = require_admin()
    if admin_user_row is None:
        return redirect(url_for("login"))
    user_id = int(request.form.get("user_id", -1))
    action = request.form.get("action")
    if user_id > 0 and user_id != admin_user_row["id"]:
        conn = accounts_conn()
        try:
            if action == "toggle_admin":
                conn.execute("UPDATE users SET is_admin = 1 - is_admin WHERE id = ?", (user_id,))
                conn.commit()
            elif action == "delete":
                conn.execute("DELETE FROM comments WHERE user_id = ?", (user_id,))
                conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                conn.commit()
        finally:
            conn.close()
    return redirect(url_for("admin"))


def crud_fields(columns, record):
    fields = []
    for column in columns:
        value = "" if record is None or record.get(column["name"]) is None else record[column["name"]]
        fields.append({
            "name": column["name"],
            "type": column["type"],
            "pk": column["pk"],
            "long": data_is_long(column),
            "value": value,
        })
    return fields


@app.route("/admin/data", methods=["GET"])
def admin_data():
    if require_admin() is None:
        return redirect(url_for("login", next=request.full_path))
    db_key = request.args.get("db") or ""
    table = request.args.get("table") or ""
    listing = fields = None
    original_pk = ""
    error = request.args.get("error")
    if db_key and data_columns(db_key, table):
        columns = data_columns(db_key, table)
        if request.args.get("new"):
            fields = crud_fields(columns, None)
        elif request.args.get("pk") is not None:
            record = data_row(db_key, table, request.args.get("pk"))
            if record is None:
                error = "That row is not in the table."
            else:
                fields = crud_fields(columns, record)
                original_pk = request.args.get("pk")
        else:
            listing = data_list(db_key, table)
    elif db_key or table:
        error = "Unknown database or table."
    return render_template(
        "crud.html", tab="admin", catalog=list(DATA_TABLES.items()),
        db_key=db_key, table=table, listing=listing, fields=fields,
        original_pk=original_pk, error=error, port=PORT,
    )


@app.route("/admin/data/save", methods=["POST"])
def admin_data_save():
    acting = require_admin()
    if acting is None:
        return redirect(url_for("login"))
    db_key = request.form.get("db") or ""
    table = request.form.get("table") or ""
    columns = data_columns(db_key, table)
    if not columns:
        return redirect(url_for("admin_data", error="Unknown database or table."))
    original_pk = request.form.get("original_pk", "")
    action = request.form.get("action")
    try:
        if action == "delete":
            delete_data_row(db_key, table, original_pk, acting)
            return redirect(url_for("admin_data", db=db_key, table=table))
        values = {column["name"]: request.form.get(f"f_{column['name']}", "") for column in columns}
        saved_pk = save_data_row(db_key, table, original_pk, values)
        return redirect(url_for("admin_data", db=db_key, table=table, pk=saved_pk))
    except (ValueError, sqlite3.Error) as exc:
        return redirect(url_for(
            "admin_data", db=db_key, table=table,
            pk=original_pk or None, new=None if original_pk else 1,
            error=str(exc),
        ))


def open_browser():
    webbrowser.open(f"http://localhost:{PORT}")


if __name__ == "__main__":
    print(f"I Ching GUI running at http://localhost:{PORT}  (Ctrl-C to stop)")
    # A boot service sets ICHING_OPEN_BROWSER=0 so it does not launch a browser.
    if os.environ.get("ICHING_OPEN_BROWSER", "1") != "0":
        threading.Timer(0.8, open_browser).start()
    app.run(host="127.0.0.1", port=PORT, debug=False)
