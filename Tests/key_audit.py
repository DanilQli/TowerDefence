#!/usr/bin/env python3
"""Аудит ключей перевода: каждый используемый KEY_* должен существовать в CSV.

Проверки:
  1. точные литералы "KEY_..." / 'KEY_...' в .gd/.tscn/.tres/.json/.cfg/.godot;
  2. %-форматы вида "KEY_X_%d" — хотя бы один ключ CSV под шаблон;
  3. конкатенации "KEY_X_" + var — хотя бы один ключ с таким префиксом.

Запуск:  python3 Tests/key_audit.py
Exit 0 — всё сходится, exit 1 — есть висячие ссылки/пустые семейства.
"""
import csv
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE_EXT = (".gd", ".tscn", ".tres", ".json", ".cfg", ".godot")
SCAN_EXCLUDE_DIRS = {".godot", ".git", "Tests"}


def load_csv_keys():
    path = os.path.join(ROOT, "lang", "translation.csv")
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    return [r[0] for r in rows[1:] if r and r[0].strip()]


def gather_sources():
    parts = []
    for root, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SCAN_EXCLUDE_DIRS]
        for name in files:
            if name.endswith(CODE_EXT) and name != "translation.csv":
                p = os.path.join(root, name)
                try:
                    with open(p, encoding="utf-8", errors="ignore") as f:
                        parts.append(f.read())
                except OSError:
                    pass
    return "\n".join(parts)


def expand_format(fragment: str) -> re.Pattern:
    pat = re.escape(fragment)
    pat = re.sub(r"%0?\d*d", r"\\d{1,4}", pat)
    pat = re.sub(r"%0?\d*s", r"[A-Za-z0-9_]+", pat)
    return re.compile("^" + pat + "$")


def main() -> int:
    keys = set(load_csv_keys())
    blob = gather_sources()

    exact = set(re.findall(r'"(KEY_[A-Z0-9_]+)"', blob))
    exact |= set(re.findall(r"'(KEY_[A-Z0-9_]+)'", blob))
    # литералы с завершающим "_" — это конкатенации-префиксы ("KEY_UP_" + idx),
    # их валидирует отдельная проверка префиксов, а не точный поиск ключа
    dangling = sorted(k for k in exact if k not in keys and not k.endswith("_"))

    formats = sorted(set(re.findall(r'"(KEY_[A-Z0-9_]*%\w*[^"]*)"', blob)))
    empty_formats = []
    for frag in formats:
        rx = expand_format(frag)
        if not any(rx.match(k) for k in keys):
            empty_formats.append(frag)

    prefixes = set(re.findall(r'tr\("(KEY_[A-Z0-9_]*_)"\s*\+', blob))
    prefixes |= set(re.findall(r'"(KEY_[A-Z0-9_]*_)"\s*\+\s*str\(', blob))
    empty_prefixes = sorted(p for p in prefixes if not any(k.startswith(p) for k in keys))

    print(f"CSV keys: {len(keys)}; exact literals used: {len(exact)}")
    print(f"dangling: {len(dangling)}; empty formats: {len(empty_formats)}; "
          f"empty prefixes: {len(empty_prefixes)}")
    for k in dangling[:30]:
        print("  DANGLING:", k)
    for f in empty_formats[:20]:
        print("  FORMAT NO MATCH:", f)
    for p in empty_prefixes[:20]:
        print("  PREFIX NO MATCH:", p)

    ok = not dangling and not empty_formats and not empty_prefixes
    print("KEY_AUDIT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
