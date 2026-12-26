"""对整个仓库做脱敏：把真实房间号 / UID / 昵称 / 直播标题换成示例值。

替换规则放在仓库外的 rules 文件里（默认同目录的 sanitize_rules.txt），
避免规则表本身（含真实值）被提交到公开仓库。

rules 文件格式：每行 ``原值<TAB>替换值``，``#`` 开头是注释。

用法（在仓库根目录执行）：
    python sanitize_repo.py                    # 预览
    python sanitize_repo.py --apply            # 实际写入
    python sanitize_repo.py --rules my.txt     # 指定规则文件
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

SKIP_DIRS = {".git", "__pycache__", "emotes", "out", "build", "dist", ".test-tmp"}
SKIP_FILES = {"cookies.json", "cookies.cookie-only.bak.json",
              "config.local.json", "sanitize_repo.py", "sanitize_rules.txt"}
SUFFIXES = {".py", ".md", ".json", ".bat", ".toml", ".txt"}


def load_rules(path: Path) -> list[tuple[str, str]]:
    if not path.is_file():
        raise SystemExit(
            f"找不到规则文件：{path}\n"
            "每行写「原值<TAB>替换值」，例如：\n"
            "    myroom12345\t12345\n"
            "    MyNickname\t示例主播\n"
        )
    rules: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split(None, 1)
        if len(parts) != 2:
            continue
        old, new = parts[0].strip(), parts[1].strip()
        if old:
            rules.append((old, new))
    # 长串优先，避免短串先替换把长串拆坏
    rules.sort(key=lambda kv: len(kv[0]), reverse=True)
    return rules


def wanted(p: Path) -> bool:
    if p.suffix.lower() not in SUFFIXES:
        return False
    if p.name in SKIP_FILES:
        return False
    return not any(part in SKIP_DIRS for part in p.parts)


def main() -> None:
    args = sys.argv[1:]
    apply = "--apply" in args
    rules_path = ROOT / "sanitize_rules.txt"
    if "--rules" in args:
        rules_path = Path(args[args.index("--rules") + 1])

    rules = load_rules(rules_path)
    changed: list[tuple[Path, int]] = []

    for p in sorted(ROOT.rglob("*")):
        if not p.is_file() or not wanted(p):
            continue
        enc = "gbk" if p.suffix.lower() == ".bat" else "utf-8-sig"
        out_enc = "gbk" if p.suffix.lower() == ".bat" else "utf-8"
        try:
            text = p.read_text(encoding=enc)
        except (UnicodeDecodeError, LookupError):
            continue

        new, hits = text, 0
        for old, repl in rules:
            if old in new:
                hits += new.count(old)
                new = new.replace(old, repl)
        if hits:
            changed.append((p.relative_to(ROOT), hits))
            if apply:
                nl = "\r\n" if "\r\n" in text else "\n"
                with open(p, "w", encoding=out_enc, newline="") as fh:
                    fh.write(new.replace("\r\n", "\n").replace("\n", nl))

    verb = "已修改" if apply else "将修改"
    total = sum(h for _, h in changed)
    for rel, hits in changed:
        print(f"{verb}: {rel}  ({hits} 处)")
    print(f"\n{verb} {len(changed)} 个文件，共 {total} 处")
    if not apply and changed:
        print("\n加 --apply 实际写入")


if __name__ == "__main__":
    main()
