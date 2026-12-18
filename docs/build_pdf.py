"""Rebuild AeroOpt.pdf from the adjacent Markdown and screenshots."""
import os
import base64
import io
import re
import shutil
from pathlib import Path
from urllib.parse import urljoin

from markdown_it import MarkdownIt
from playwright.sync_api import sync_playwright
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
BASE = "https://github.com/Bergaff/su2_app/blob/arena/01a07108-su2-app/docs/"
STYLE = """
@page {size:A4; margin:19mm 17mm 18mm;
 @top-left {content:"AeroOpt    /    ARENA";color:#166867;font: bold 9pt Arial}
 @top-right {content:"Руководство пользователя";color:#53677b;font:9pt Arial}
 @bottom-right {content:counter(page) "   /   " counter(pages);color:#365772;font:9pt Arial}
}
body{margin:0;color:#23374c;font:10.4pt/1.41 Arial,sans-serif;overflow-wrap:anywhere}
h1,h2,h3{break-after:avoid;line-height:1.16;color:#133653;margin:0 0 3mm}
h1{font-size:21pt;padding:2mm 0 4mm;border-bottom:2pt solid #147b78}
h2{font-size:17pt;margin-top:6mm}
h2:has(#help){break-before:page}
h3{font-size:13pt;color:#146966;margin-top:5mm}
p,ol,ul{margin:2mm 0 3mm;orphans:3;widows:3}
ul,ol{padding-left:6mm}
li{margin:1mm 0}
a{color:#006675;text-decoration:none}
code,pre{font:9pt/1.38 Consolas,monospace;background:#eff4f7;white-space:pre-wrap}
pre{padding:3mm}
table{width:100%;border-collapse:collapse;font-size:9.4pt;margin:3mm 0}
h3:has(#guide-list) + p + table th:first-child{width:27%}
th,td{border:1px solid #cdd9e0;padding:1.6mm;text-align:left;vertical-align:top}
th{background:#e2eef0;color:#164b58}
tr,figure{break-inside:avoid}
figure{margin:4mm 0;text-align:center}
img{display:block;max-width:100%;max-height:126mm;margin:auto;object-fit:contain}
td img{max-width:82mm}
figcaption{font-size:9pt;color:#43576a;margin-top:1.5mm}
nav{break-after:page;font-size:10pt;line-height:1.24}
nav ul,nav li,nav p{margin:0;padding:0;list-style:none}
nav ul ul{padding-left:5mm;font-size:9pt}
nav h2,nav h3{margin:3mm 0 1.5mm}
nav a{display:flex;justify-content:space-between;gap:4mm;padding:.37mm 0}
nav a[href^="#"]::after{content:attr(data-page);min-width:6mm;text-align:right;font-weight:bold}
nav a:not([href^="#"]){color:#53677b}
"""

def render_html():
    source = (ROOT / "manual.md").read_text(encoding="utf-8")
    # Keep anchor destinations on the same page as the corresponding headings.
    source = re.sub(r'<a id="([\w-]+)"></a>\s*\n(#+) ', r'\2 <a id="\1"></a>', source)
    toc, body = re.split(r"^---\s*$", source, maxsplit=1, flags=re.M)
    md = MarkdownIt("commonmark", {"html": True}).enable("table")
    html = "<nav>" + md.render(toc) + "</nav>" + md.render(body)
    def embed(match):
        path = (ROOT / match[1]).resolve()
        if path.parent != ROOT / "images" or path.suffix.lower() != ".png":
            raise ValueError(f"Expected a local PNG: {path}")
        data = base64.b64encode(path.read_bytes()).decode()
        return f'<img src="data:image/png;base64,{data}"'
    html = re.sub(r'<img src="([^"]+)"', embed, html)
    html = re.sub(r'href="(?!#)([^"]+)"', lambda m: 'href="'+urljoin(BASE,m[1])+'"', html)
    html = html.replace("Нажмите на снимок, чтобы рассмотреть подписи.",
                        "Чтобы рассмотреть подписи, увеличьте масштаб страницы.")
    return ('<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<title>AeroOpt · Руководство пользователя</title>'
            f'<style>{STYLE}</style><body>{html}</body></html>')


def destinations(pdf, anchors):
    reader = PdfReader(io.BytesIO(pdf))
    names = {k.lstrip("/"): v for k,v in reader.named_destinations.items()}
    targets = [reader.get_destination_page_number(names[anchor]) + 1
               for anchor in anchors]
    return targets, len(reader.pages)


def build():
    html = render_html()
    with sync_playwright() as pw:
        edge = next((path for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")
                     if os.getenv(var) and
                     (path := Path(os.environ[var]) / "Microsoft/Edge/Application/msedge.exe").is_file()), None)
        browser = pw.chromium.launch(executable_path=str(edge) if edge else shutil.which("chromium"))
        page = browser.new_page(java_script_enabled=False)
        page.route("**/*", lambda route: route.abort())
        page.set_content(html)
        page.evaluate("""() => {
            for(const img of document.images){
                if (!img.naturalWidth) throw Error(img.alt);
                if (img.parentElement.tagName !== 'P') continue;
                const f=document.createElement('figure'), c=document.createElement('figcaption');
                c.textContent=img.alt;
                img.parentElement.replaceWith(f);
                f.append(img,c);
            }
            for(const a of document.querySelectorAll('a[href^="#"]')){
                if (!document.getElementById(a.hash.slice(1))) throw Error(a.hash);
            }
        }""")
        links = page.locator('nav a[href^="#"]')
        anchors = links.evaluate_all("(a) => a.map(v=>v.hash.slice(1))")
        options = dict(prefer_css_page_size=True, print_background=True, outline=True, tagged=True)
        targets, total = destinations(page.pdf(**options), anchors)
        links.evaluate_all("(a,p) => a.forEach((v,i)=>v.dataset.page=p[i])", targets)
        pdf = page.pdf(**options)
        if destinations(pdf,anchors) != (targets,total):
            raise ValueError("Pagination changed after numbering the contents")
        browser.close()
    out = ROOT / "AeroOpt.pdf"
    temp = out.with_suffix(".pdf.tmp")
    temp.write_bytes(pdf)
    temp.replace(out)
    print(f"{out} ({total} pages)")

if __name__ == "__main__":
    build()
