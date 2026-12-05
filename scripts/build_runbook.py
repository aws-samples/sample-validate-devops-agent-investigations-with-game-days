#!/usr/bin/env python3
"""Rebuild the runbook's HTML and PDF copies from its Markdown.

  python scripts/build_runbook.py                 # DEPLOY.md -> DEPLOY.html and DEPLOY.pdf
  python scripts/build_runbook.py --chrome "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"

Needs markdown-it-py (requirements-dev.txt) and a Chromium browser, which prints the PDF; the default is Google
Chrome on macOS, or set CHROME. The Markdown is rendered as CommonMark with tables, so lists, and code blocks
indented under list items, come out the way they read in the source. Writes the two files next to the Markdown.
"""
import argparse
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
TITLE = "AWS Ops Agent game day: deploy and run"
STYLE = """
@page { size: A4; margin: 14mm 12mm 16mm;
  @bottom-center { content: counter(page) " / " counter(pages); font: 8pt Helvetica, sans-serif; color: #777; } }
body { font: 9.5pt/1.45 -apple-system, "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1f2328; }
h1 { font-size: 18pt; border-bottom: 2px solid #d0d7de; padding-bottom: 4pt; }
h2 { font-size: 13.5pt; border-bottom: 1px solid #d0d7de; padding-bottom: 3pt; margin-top: 18pt; break-after: avoid; }
h3 { font-size: 11pt; margin-top: 14pt; break-after: avoid; }
code { font: 8.2pt Menlo, Consolas, monospace; background: #f3f4f6; padding: 0 2pt; border-radius: 3px; }
pre { background: #f6f8fa; border: 1px solid #d0d7de; border-radius: 4px; padding: 6pt 8pt;
  white-space: pre-wrap; word-break: break-all; }
pre code { background: none; padding: 0; font-size: 7.8pt; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 8.3pt; }
th, td { border: 1px solid #d0d7de; padding: 3pt 5pt; vertical-align: top; text-align: left; }
th { background: #f6f8fa; }
tr { break-inside: avoid; }
td code { word-break: break-all; }
hr { border: none; border-top: 1px solid #d0d7de; margin: 14pt 0; }
"""


def render_html(markdown_text: str, title: str = TITLE) -> str:
    from markdown_it import MarkdownIt

    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(markdown_text)
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title><style>{STYLE}</style>'
            f"</head><body>\n{body}</body></html>\n")


def print_pdf(chrome: str, html_path: str, pdf_path: str) -> None:
    with tempfile.TemporaryDirectory(prefix="build-runbook-") as profile:
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                        f"--user-data-dir={profile}", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
                        pathlib.Path(html_path).resolve().as_uri()],
                       check=True, capture_output=True, timeout=300)


def main() -> None:
    ap = argparse.ArgumentParser(description="Rebuild the runbook's HTML and PDF copies from its Markdown.")
    ap.add_argument("markdown", nargs="?", default=os.path.join(ROOT, "DEPLOY.md"))
    ap.add_argument("--chrome", default=os.environ.get("CHROME", DEFAULT_CHROME),
                    help="Chromium-based browser that prints the PDF")
    a = ap.parse_args()
    if not os.path.exists(a.chrome):
        sys.exit(f"browser not found: {a.chrome} (use --chrome or CHROME)")
    base = os.path.splitext(a.markdown)[0]
    html_path, pdf_path = base + ".html", base + ".pdf"

    html = render_html(open(a.markdown, encoding="utf-8").read())
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    print_pdf(a.chrome, html_path, pdf_path)

    pages = len(re.findall(rb"/Type\s*/Page[^s]", open(pdf_path, "rb").read()))
    print(f"{html_path}: {html.count('<h2>')} sections, {html.count('<table>')} tables, "
          f"{html.count('<pre>')} code blocks")
    print(f"{pdf_path}: {pages} pages")
    if pages < 2:
        sys.exit("the PDF has only one page; check the Markdown file")


if __name__ == "__main__":
    main()
