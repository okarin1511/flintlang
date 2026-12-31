#!/usr/bin/env python3
"""Report broken relative links in markdown files. Usage: check_links.py [docs_dir]"""
import re, sys
from pathlib import Path
from urllib.parse import unquote

def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "docs")
    LINK = re.compile(r'(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)|!\[[^\]]*\]\(\s*<?([^)\s>]+)')
    broken = 0
    for md in sorted(root.rglob("*.md")):
        in_code = False
        for n, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("```"):
                in_code = not in_code
            if in_code:
                continue
            for m in LINK.finditer(line):
                t = m.group(1) or m.group(2)
                if re.match(r'^([a-zA-Z][a-zA-Z0-9+.-]*:|#|//)', t):
                    continue
                path = unquote(t.split("#")[0].split("?")[0])
                if not path:
                    continue
                dest = (root / path.lstrip("/")) if path.startswith("/") else md.parent / path
                if not dest.exists():
                    print(f"{md}:{n}: {t}")
                    broken += 1
    print(f"{broken} broken link(s)")
    sys.exit(1 if broken else 0)


if __name__ == "__main__":
    main()
