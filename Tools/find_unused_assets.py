#!/usr/bin/env python3
"""Найти файлы проекта, на которые ничего не ссылается (кандидаты на удаление).

Считает достижимыми: main_scene и autoload'ы из project.godot, все сцены/скрипты из
export_presets.cfg, а также всё, что упомянуто в Tests/ (это часть репозитория).
Игнорирует .godot/, addons/ и служебные файлы.

Запуск: python3 Tools/find_unused_assets.py [--json out.json]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".godot", ".git", "addons", "__pycache__", "Server", "Tests"}
TEXT_EXT = {".gd", ".tscn", ".tres", ".cfg", ".godot", ".json", ".sh", ".md", ".import", ".py"}
ASSET_EXT = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".ogg", ".wav", ".mp3",
             ".ttf", ".otf", ".tres", ".tscn", ".gd", ".material", ".mesh", ".glb", ".res"}
REF_RE = re.compile(r'res://[^"\'\s\)\]:,]+')


def all_files() -> list[Path]:
    out = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if rel.parts and rel.parts[0] in SKIP_DIRS:
            continue
        out.append(p)
    return out


def scan_texts(files: list[Path]) -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    for p in files:
        if p.suffix.lower() not in TEXT_EXT:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        found = {m.rstrip("/") for m in REF_RE.findall(text)}
        if found:
            refs[str(p.relative_to(ROOT))] = found
    return refs


def roots() -> set[str]:
    project = (ROOT / "project.godot").read_text(encoding="utf-8", errors="ignore")
    found: set[str] = set()
    for m in re.finditer(r'^run/main_scene="res://([^"]+)"', project, re.M):
        found.add(m.group(1))
    for m in re.finditer(r'^[A-Za-z_][A-Za-z0-9_]*="\*?res://([^"]+)"', project, re.M):
        found.add(m.group(1))
    for m in re.finditer(r'res://([^"\s\)\]:,]+)', project):
        found.add(m.group(1).rstrip("/"))
    presets = ROOT / "export_presets.cfg"
    if presets.exists():
        for m in re.finditer(r'res://([^"\s\)\]:,]+)', presets.read_text(encoding="utf-8", errors="ignore")):
            found.add(m.group(1).rstrip("/"))
    return found


def main() -> None:
    files = all_files()
    refs = scan_texts(files)

    # карта нормализованных путей (без res://, без завершающего /)
    def norm(path: str) -> str:
        return path.replace("res://", "").rstrip("/")

    used: set[str] = set()
    queue: list[str] = [norm(r) for r in roots()]
    # всё, что упоминается в Tests/, считаем используемым (тестовые фикстуры)
    for p in (ROOT / "Tests").rglob("*"):
        if p.is_file() and p.suffix.lower() in TEXT_EXT:
            text = p.read_text(encoding="utf-8", errors="ignore")
            queue.extend(norm(m) for m in REF_RE.findall(text))

    while queue:
        item = queue.pop()
        if item in used:
            continue
        used.add(item)
        src = ROOT / item
        # ресурс, у которого есть .import — ссылка идёт на исходник
        if src.is_dir():
            for child in src.rglob("*"):
                if child.is_file():
                    queue.append(str(child.relative_to(ROOT)))
            continue
        for candidate_key in (item, item + ".import"):
            for target in refs.get(candidate_key, ()):
                queue.append(norm(target))

    # все тексты проекта — для поиска «динамических» ссылок вида "...avatar_%d.png"
    corpus = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in files if p.suffix.lower() in TEXT_EXT
    )

    def covered_by_pattern(rel: str) -> bool:
        """Путь может собираться в рантайме: "Assets/Avatars/avatar_%d.png"."""
        stem = Path(rel).stem
        prefix = re.split(r"[0-9]", stem, maxsplit=1)[0]
        needle = rel[: len(rel) - len(Path(rel).name)] + prefix
        return len(prefix) >= 3 and needle in corpus

    def used_by_dir_pattern(rel: str) -> bool:
        """Каталог грузится целиком по шаблону: "res://Scenes/Turrets/%s.tscn"."""
        path = Path(rel)
        for tpl in (f"{path.parent.as_posix()}/%s{path.suffix}",
                    f"{path.parent.as_posix()}/%d{path.suffix}"):
            if tpl in corpus:
                return True
        return False

    def used_by_class_name(rel: str) -> bool:
        """Скрипт без прямых ссылок, но с class_name, который используется в коде."""
        path = ROOT / rel
        if path.suffix != ".gd" or not path.exists():
            return False
        text = path.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"^class_name\s+(\w+)", text, re.M)
        if not m:
            return False
        name = m.group(1)
        return len(re.findall(r"\b" + re.escape(name) + r"\b", corpus)) > 1

    assets = [p for p in files if p.suffix.lower() in ASSET_EXT]
    unused = []
    for p in assets:
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        if (rel in used or covered_by_pattern(rel) or used_by_dir_pattern(rel)
                or used_by_class_name(rel)):
            continue
        unused.append(rel)

    orphans = []
    for p in files:
        rel = str(p.relative_to(ROOT))
        if p.suffix == ".uid":
            if not p.with_suffix("").exists():
                orphans.append(rel)
        elif p.suffix == ".import":
            if not p.with_suffix("").exists():
                orphans.append(rel)
        elif p.suffix == ".bak" or p.name.endswith((".orig", ".rej", ".tmp")):
            orphans.append(rel)

    unused.sort()
    orphans.sort()
    total = sum((ROOT / r).stat().st_size for r in unused + orphans)
    print(f"файлов в проекте: {len(files)}")
    print(f"неиспользуемых ресурсов: {len(unused)}, осиротевших служебных файлов: {len(orphans)}")
    print(f"суммарный объём: {total / 1048576:.2f} МиБ")
    groups: dict[str, list[str]] = {}
    for r in unused:
        groups.setdefault(str(Path(r).parent), []).append(r)
    print("\n-- неиспользуемые ресурсы (по каталогам) --")
    for d in sorted(groups):
        items = groups[d]
        size = sum((ROOT / i).stat().st_size for i in items) // 1024
        print(f"  {d}/  — {len(items)} файл(ов), {size} КиБ")
        for i in items[:6]:
            print(f"      {Path(i).name}")
        if len(items) > 6:
            print(f"      ... ещё {len(items) - 6}")
    print("\n-- осиротевшие служебные файлы --")
    for r in orphans:
        print(f"  {r}")

    if "--json" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--json") + 1])
        out.write_text(json.dumps({"unused": unused, "orphans": orphans}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print(f"\nJSON: {out}")


if __name__ == "__main__":
    main()
