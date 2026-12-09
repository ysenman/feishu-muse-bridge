"""抽取 PDF 全文（pypdf）。

用法：
    .venv/bin/python -m feishu_bridge.tools.extract_pdf <pdf路径>

打印前约 8000 字文本，同时在同目录存一份同名 .txt。
"""
import os
import sys

from pypdf import PdfReader


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: extract_pdf.py <pdf路径>", file=sys.stderr)
        sys.exit(1)
    path = sys.argv[1]
    reader = PdfReader(path)
    pages_text = []
    for i, page in enumerate(reader.pages):
        try:
            pages_text.append(page.extract_text() or "")
        except Exception as exc:  # noqa: BLE001 - 单页失败不中断全文
            print(f"[warn] page {i + 1} extract failed: {exc}", file=sys.stderr)
    text = "\n".join(pages_text)
    txt_path = os.path.splitext(path)[0] + ".txt"
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"pages={len(reader.pages)} chars={len(text)} txt={txt_path}")
    print(text[:8000])


if __name__ == "__main__":
    main()
