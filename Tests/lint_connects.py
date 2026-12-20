#!/usr/bin/env python3
"""Линт connect-вызовов проекта (защита от «Invalid access to object»).

Правила:
  R1 — запрещена прямая цепочка `get_node_or_null(...).signal.connect(...)`
       (падение, если узла нет).
  R2 — подключение к сигналу АВТОЛОАДА вне lifecycle-функции
       (_ready/_init/_enter_tree/_notification) обязано сопровождаться
       `is_connected(...)` в той же функции (идемпотентность повторных вызовов).
       Локальные/свежесозданные объекты этим правилом не покрываются.

Запуск:  python3 Tests/lint_connects.py
Exit 0 — ок, exit 1 — найдены нарушения.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIFECYCLE = ("_ready", "_init", "_enter_tree", "_notification")
SKIP_DIRS = {".godot", ".git", "addons"}


def autoload_names() -> set:
    names = set()
    path = os.path.join(ROOT, "project.godot")
    with open(path, encoding="utf-8", errors="ignore") as f:
        in_autoload = False
        for line in f:
            if line.strip().startswith("["):
                in_autoload = line.strip() == "[autoload]"
                continue
            if in_autoload and "=" in line:
                name = line.split("=", 1)[0].strip()
                if name:
                    names.add(name)
    return names


def enclosing_func(lines, idx):
    for i in range(idx, -1, -1):
        m = re.match(r"\s*func\s+(\w+)", lines[i])
        if m:
            return m.group(1)
    return "?"


def main() -> int:
    autoloads = autoload_names()
    violations = []
    files = []
    for root, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for n in names:
            if n.endswith(".gd"):
                files.append(os.path.join(root, n))

    for path in sorted(files):
        rel = os.path.relpath(path, ROOT)
        lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()
        for i, line in enumerate(lines):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            # R1: null-chain
            if re.search(r"get_node_or_null\([^)]*\)\s*\.\s*\w+\s*\.\s*connect\(", s):
                violations.append((rel, i + 1, "R1", s[:110]))
            # R2: autoload emitter outside lifecycle without in-function guard
            m = re.match(r"([A-Za-z_]\w*)\.(\w+)\.connect\(", s)
            if m and m.group(1) in autoloads:
                fname = enclosing_func(lines, i)
                if fname not in LIFECYCLE:
                    func_body = []
                    for j in range(i, -1, -1):
                        if re.match(r"\s*func\s+\w+", lines[j]) and j != i:
                            break
                        func_body.append(lines[j])
                    if not any("is_connected" in l for l in func_body):
                        violations.append((rel, i + 1, f"R2:{fname}", s[:110]))

    print(f"lint_connects: {len(files)} files scanned")
    for rel, ln, rule, text in violations:
        print(f"  VIOLATION {rule} {rel}:{ln}  {text}")
    print("LINT_CONNECTS:", "PASS" if not violations else f"FAIL ({len(violations)})")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
