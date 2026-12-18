"""Convert an Optica/Overleaf LaTeX project to an editable Word document."""
import argparse
from contextlib import closing
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

from overleaf_project import (
    DOCUMENT, EXTENSIONS, GRAPHICS, default_entrypoint, expand_source, extract_project,
    local_file, sidecar, source_text, zip_entrypoints,
)

MARK = {"title": "ZZTITLEZZ", "author": "ZZAUTHORZZ",
        "address": "ZZADDRZZ", "email": "ZZEMAILZZ", "ref": "ZZREFZZ",
        "figcap": "ZZFIGCAPZZ", "tabcap": "ZZTABCAPZZ", "figure": "ZZFIGUREZZ"}
APP_DIR = Path(__file__).resolve().parent
LABEL = re.compile(r"\\label\s*\{([^{}]+)\}")
BIB = re.compile(r"\\begin\s*\{thebibliography\}\s*\{[^}]*\}(.*?)\\end\s*\{thebibliography\}", re.S)
BIBITEM = re.compile(r"\\bibitem\s*(?:\[([^\]]*)\]\s*)?\{([^{}]+)\}")
ENV = r"equation\*?|align\*?|alignat\*?|flalign\*?|gather\*?|multline\*?|figure\*?|table\*?"
EVENT = re.compile(
    rf"\\begin\s*\{{(?P<env>{ENV})\}}(?P<inner>.*?)\\end\s*\{{(?P=env)\}}"
    r"|\\(?P<section>subsubsection|subsection|section)(?![\w*])\s*(?:\[[^\]]*\]\s*)?(?=\{)"
    r"|\\setcounter\s*\{(?P<counter>\w+)\}\s*\{(?P<value>-?\d+)\}"
    r"|\\label\s*\{(?P<label>[^{}]+)\}", re.S
)


@dataclass
class ConversionResult:
    output: Path
    warnings: list[str] = field(default_factory=list)


# ----------------------------------------------------------------------------
# small LaTeX helpers
# ----------------------------------------------------------------------------
def braced(s, i):
    """Return (content, end) of the brace group that starts at s[i] == '{'."""
    if i >= len(s) or s[i] != "{":
        raise ValueError("LaTeX 명령의 중괄호 인수를 읽을 수 없습니다.")
    depth, j = 1, i + 1
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        depth += (s[j] == "{") - (s[j] == "}")
        if not depth:
            return s[i + 1:j], j + 1
        j += 1
    raise ValueError("unbalanced braces")


def pop_cmd(s, name):
    """Remove the first \\name{...} from s; return (content or None, new s)."""
    m = re.search(r"\\" + name + r"\s*(?=\{)", s)
    if not m:
        return None, s
    content, end = braced(s, m.end())
    return content, s[:m.start()] + s[end:]


def unwrap(s, name, nargs):
    """Replace \\name{a1}...{an} by its last argument (e.g. \\resizebox)."""
    while True:
        m = re.search(r"\\" + name + r"\s*(?=\{)", s)
        if not m:
            return s
        i, last = m.end(), ""
        for _ in range(nargs):
            while i < len(s) and s[i].isspace():
                i += 1
            last, i = braced(s, i)
        s = s[:m.start()] + last + s[i:]


def compress(nums):
    """[1,2,3,5] -> '1--3,5' (cite-package style)."""
    nums, out, i = sorted(set(nums)), [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        if j - i >= 2:
            out.append(f"{nums[i]}--{nums[j]}")
        else:
            out.extend(str(n) for n in nums[i:j + 1])
        i = j + 1
    return ",".join(out)


# ----------------------------------------------------------------------------
def pandoc_path():
    found = shutil.which("pandoc")
    if found:
        return found
    try:
        import pypandoc
        return pypandoc.get_pandoc_path()
    except (ImportError, OSError) as error:
        raise ValueError("Pandoc을 찾을 수 없습니다. requirements.txt의 패키지를 설치하세요.") from error


def run_pandoc(executable, args, cwd):
    run = subprocess.run(
        [executable, *map(str, args)], cwd=cwd, capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, timeout=180,
    )
    if run.returncode:
        details = run.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Pandoc 변환 중 오류가 발생했습니다.\n{details}")
    return run


def parse_aux(aux, root, seen=None):
    if seen is None:
        seen = set()
    aux = aux.resolve()
    if aux in seen:
        return {}, {}
    seen.add(aux)
    txt = aux.read_text(encoding="utf-8-sig", errors="replace")
    labels, cites = {}, {}
    events = re.compile(r"\\(?:(newlabel|bibcite)\{([^{}]+)\}(?=\{)|@input\{([^{}]+)\})")
    for match in events.finditer(txt):
        kind, key, include = match.groups()
        if include:
            child = local_file(include, (aux.parent,), root)
            if child:
                child_labels, child_cites = parse_aux(child, root, seen)
                labels.update(child_labels)
                cites.update(child_cites)
        else:
            data, _ = braced(txt, match.end())
            if data.startswith("{"):
                data, _ = braced(data, 0)
            if kind == "newlabel":
                labels[key] = data
            elif data.isdecimal():
                cites[key] = int(data)
    return labels, cites


def tag_text(value):
    return re.sub(r"([%&#_$])", r"\\\1", value)


def math_text(tex):
    commands = {"rm": "mathrm", "bf": "mathbf", "it": "mathit", "cal": "mathcal"}
    decl = re.compile(r"\{\s*\\(rm|bf|it|cal)\b\s*")
    offset = 0
    while match := decl.search(tex, offset):
        _, end = braced(tex, match.start())
        replacement = "\\" + commands[match[1]] + "{"
        tex = tex[:match.start() + 1] + replacement + tex[match.end():end] + "}" + tex[end:]
        offset = match.start() + len(replacement) + 1
    return tex


def wrap_equation(tex):
    """Wrap long display math at top-level operators, retaining editable OMML."""
    if re.search(r"\\begin\{|\\\\", tex):
        return tex

    def measure(line):
        line = re.sub(r"\\(?:left|right|,|!|;|:|mathrm|mathbf|mathcal|text|"
                      r"operatorname|overline|widehat|frac|sqrt)", "", line)
        return len(re.findall(r"\\[a-zA-Z]+|[^{}_\^\s]", line))

    if measure(tex) <= 79:
        return tex
    split_points = []
    depth = 0
    for match in re.finditer(r"\\[a-zA-Z]+|\\.|[{}+=,\n]", tex):
        token = match[0]
        depth += (token == "{") - (token == "}")
        if depth == 0 and token in ("+", "=", ",", "\n", r"\qquad"):
            split_points.append(match.end() if token == "," else match.start())
    lines, start = [], 0
    while measure(tex[start:]) > 79:
        options = [i for i in split_points if i > start and 25 <= measure(tex[start:i]) <= 79]
        if not options:
            break
        end = options[-1]
        lines.append(tex[start:end].strip())
        start = end
    if not lines:
        return tex
    lines.append(tex[start:].strip())
    return r"\begin{aligned}" + r" \\ ".join("&" + line for line in lines) + r"\end{aligned}"


def stage_images(tex, original, directories, root, work, warn):
    graphic_dirs = []
    for match in re.finditer(r"\\graphicspath\s*(?=\{)", original):
        group, _ = braced(original, match.end())
        for name in re.findall(r"\{([^{}]+)\}", group):
            graphic_dirs.extend(directory / name.strip() for directory in directories)
    specs = {}
    macros = dict(re.findall(r"\\(?:re)?newcommand\s*\{?\\(\w+)\}?\s*\{([^{}]+)\}", tex))

    def image(match):
        options = dict(re.findall(r"([\w-]+)\s*=\s*([^,]+)", match[1] or ""))
        name = macros.get(match[2].strip().lstrip("\\"), match[2])
        path = local_file(name, (*directories, *graphic_dirs), root, EXTENSIONS)
        if path is None:
            raise ValueError(f"프로젝트에서 그림 파일을 찾을 수 없습니다. {name.strip()}")
        suffix = path.suffix.lower()
        if suffix not in EXTENSIONS:
            raise ValueError(f"{name.strip()} 형식은 PNG, JPEG 또는 PDF로 바꿔 ZIP에 넣어 주세요.")
        key = f"tex2docx-image-{len(specs) + 1:05d}"
        spec = {k: macros.get(v.strip().lstrip("\\"), v.strip())
                for k, v in options.items() if k in ("width", "height")}
        spec["keepaspectratio"] = "keepaspectratio" in (match[1] or "")
        if set(options) - {"width", "height", "page", "keepaspectratio"}:
            warn(f"그림 옵션 일부를 적용할 수 없습니다. {name.strip()}")
        if suffix == ".pdf":
            import pypdfium2 as pdfium
            with closing(pdfium.PdfDocument(path)) as pdf:
                page_idx = int(options.get("page", "1")) - 1
                if not 0 <= page_idx < len(pdf):
                    raise ValueError(f"PDF 그림의 페이지 번호가 범위를 벗어났습니다. {name.strip()}")
                with closing(pdf[page_idx]) as page:
                    scale = min(4, 4096 / max(page.get_size()))
                    with closing(page.render(scale=scale)) as bitmap:
                        bitmap.to_pil().save(work / (key + ".png"), dpi=(72 * scale, 72 * scale))
            suffix = ".png"
        elif suffix not in (".png", ".jpg", ".jpeg"):
            from PIL import Image
            with Image.open(path) as img:
                img.convert("RGBA").save(work / (key + ".png"))
            suffix = ".png"
        else:
            shutil.copyfile(path, work / (key + suffix))
        specs[key + suffix] = spec
        return r"\includegraphics[width=1in]{" + key + suffix + "}"

    # Pandoc receives staged files with stable image IDs.
    return GRAPHICS.sub(image, tex), specs


def display_rows(tex):
    """Split an align/gather at outer row separators, leaving matrices intact."""
    depth, nested, offset = 0, 0, 0
    for match in re.finditer(r"\\begin\s*\{[^}]+\}|\\end\s*\{[^}]+\}|"
                             r"\\\\(?:\[[^\]]*\])?|\\.|[{}]", tex):
        token = match[0]
        depth += (token == "{") - (token == "}")
        nested += token.startswith(r"\begin") - token.startswith(r"\end")
        if token.startswith(r"\\") and not (depth or nested):
            yield tex[offset:match.start()]
            offset = match.end()
    yield tex[offset:]


def remove_alignment(row):
    return re.sub(
        r"(\\begin\s*\{[^}]+\}.*?\\end\s*\{[^}]+\})|(?<!\\)&",
        lambda m: m[1] or "", row, flags=re.S,
    )


def number_blocks(body, labels):
    counts = dict.fromkeys(("section", "subsection", "subsubsection", "figure", "table", "equation"), 0)
    section = None
    equations = {}
    out = []
    pos = 0

    def numbered(kind, content, fallback=None):
        keys = LABEL.findall(content)
        number = next((labels[k] for k in keys if k in labels), fallback or str(counts[kind]))
        for key in keys:
            labels.setdefault(key, number)
        return number

    def equation(content, number):
        marker = ""
        if number is not None:
            marker = f"ZZEQUATION{len(equations)}ZZ"
            equations[marker] = number
            marker += "\n\n"
        content = wrap_equation(math_text(content.strip()))
        return f"\n\n{marker}\\begin{{equation*}}\n{content}\n\\end{{equation*}}\n\n"

    for match in EVENT.finditer(body):
        if match.start() < pos:
            continue
        out.append(body[pos:match.start()])
        pos = match.end()
        if match["counter"]:
            if match["counter"] in counts:
                counts[match["counter"]] = int(match["value"])
        elif match["section"]:
            levels = ("section", "subsection", "subsubsection")
            kind = match["section"]
            level = levels.index(kind)
            counts[kind] += 1
            for lower in levels[level + 1:]:
                counts[lower] = 0
            label = ".".join(str(counts[key]) for key in levels[:level + 1])
            title, pos = braced(body, pos)
            trailing = LABEL.match(body, re.match(r"\s*", body[pos:]).end() + pos)
            section = numbered(kind, title + (trailing[0] if trailing else ""), label)
            out.append(f"\\{kind}*{{{tag_text(section)}. {LABEL.sub('', title)}}}")
        elif match["label"]:
            if section is not None:
                labels.setdefault(match["label"], section)
        else:
            kind = match["env"].rstrip("*")
            inner = match["inner"]
            if kind in ("figure", "table"):
                inner = re.sub(r"^\s*\[[^\]]*\]", "", inner)
                cap = re.search(r"\\caption\s*(?:\[[^\]]*\]\s*)?(?=\{)", inner)
                caption = ""
                if cap:
                    counts[kind] += 1
                    number = numbered(kind, inner)
                    title, end = braced(inner, cap.end())
                    inner = inner[:cap.start()] + inner[end:]
                    marker = MARK["figcap"] if kind == "figure" else MARK["tabcap"]
                    prefix = "Fig." if kind == "figure" else "Table"
                    caption = f"\n\n{marker} {prefix}~{tag_text(number)}. {title}\n\n"
                inner = LABEL.sub("", inner)
                inner = unwrap(unwrap(inner, "resizebox", 3), "scalebox", 2)
                inner = re.sub(r"\\(?:centering|noindent)\b|\\vspace\*?\{[^{}]*\}", "", inner)
                if kind == "figure":
                    while "@{" in inner:
                        start = inner.index("@{")
                        inner = inner[:start] + inner[braced(inner, start + 1)[1]:]
                    inner = re.sub(r"\\\\\[[^\]]*\]", r"\\\\", inner)
                    out.append(f"\n\n{MARK['figure']}\n\n{inner.strip()}{caption}\n\n")
                else:
                    out.append(f"\n\n{caption}{inner.strip()}\n\n")
            else:
                if kind == "alignat":
                    inner = re.sub(r"^\s*\{\d+\}", "", inner)
                rows = [inner] if kind in ("equation", "multline") else list(display_rows(inner))
                for row in rows:
                    tag = re.search(r"\\tag\*?\s*\{([^{}]+)\}", row)
                    suppressed = re.search(r"\\(?:notag|nonumber)\b", row)
                    clean = LABEL.sub("", row)
                    clean = re.sub(r"\\tag\*?\s*\{[^{}]+\}|\\(?:notag|nonumber)\b", "", clean)
                    if not clean.strip():
                        continue
                    number = tag[1] if tag else None
                    if not tag and not suppressed and not match["env"].endswith("*"):
                        counts["equation"] += 1
                        number = str(counts["equation"])
                    if number is not None:
                        number = numbered("equation", row, number)
                    if kind == "multline":
                        parts = (remove_alignment(line).strip() for line in display_rows(clean))
                        clean = r"\begin{aligned}" + r" \\ ".join("&" + p for p in parts) + r"\end{aligned}"
                    out.append(equation(remove_alignment(clean) if kind not in ("equation", "multline")
                                        else clean, number))
    return "".join(out) + body[pos:], equations


def preprocess(tex, aux_labels, aux_cites, citeproc, warn):
    begin = DOCUMENT.search(tex)
    if not begin:
        raise ValueError("LaTeX 본문의 시작을 찾을 수 없습니다.")
    pre, body = tex[:begin.start()], re.split(r"\\end\s*\{document\}", tex[begin.end():], 1)[0]
    pre = re.sub(r"\\makeatletter.*?\\makeatother", "", pre, flags=re.S)
    macro_pattern = re.compile(r"\\(?:re|provide)?(?:newcommand|command)\*?\s*"
                               r"(?:\{\\[A-Za-z]+\}|\\[A-Za-z]+)\s*(?:\[[^\]]*\]\s*){0,2}(?=\{)")
    macros = []
    for match in macro_pattern.finditer(pre):
        _, end = braced(pre, match.end())
        macros.append(pre[match.start():end])
    head = []
    for name in ("title", "author", "address", "email"):
        value, body = pop_cmd(body, name)
        if value is None:
            value, pre = pop_cmd(pre, name)
        if value:
            values = re.split(r"\\\\", value) if name == "address" else [value]
            head.extend(MARK[name] + " " + part.strip() for part in values if part.strip())
    body = re.sub(r"\\(?:maketitle|raggedbottom)\b|\\(?:thispagestyle|pagestyle|date)\{[^}]*\}"
                  r"|\\renewcommand\s*\{\\figurename\}\s*\{[^}]*\}", "", body)
    body = re.sub(r"\\begin\s*\{abstract\}(.*?)\\end\s*\{abstract\}",
                  lambda m: "\n\n" + r"\noindent\textbf{Abstract:}~" + m[1].strip() + "\n\n",
                  body, flags=re.S)
    labels = dict(aux_labels)
    body, equations = number_blocks("\n\n".join([*head, body]), labels)
    cites = {}

    def bibliography(match):
        refs = []
        items = list(BIBITEM.finditer(match[1]))
        for idx, item in enumerate(items):
            end = items[idx + 1].start() if idx + 1 < len(items) else len(match[1])
            key = item[2].strip()
            fallback = int(item[1]) if item[1] and item[1].isdecimal() else idx + 1
            cites[key] = aux_cites.get(key, fallback)
            refs.append(f"{MARK['ref']} [{cites[key]}]~{match[1][item.end():end].strip()}")
        return "\n\n\\section*{References}\n\n" + "\n\n".join(refs) + "\n\n"

    body = BIB.sub(bibliography, body)
    cites.update(aux_cites)

    def cite(match):
        keys = [key.strip() for key in match["keys"].split(",")]
        missing = [key for key in keys if key not in cites]
        if missing:
            warn("참고문헌 항목을 찾을 수 없습니다. " + ", ".join(missing))
        nums = compress(cites[key] for key in keys if key in cites)
        note = f", {match['note']}" if match["note"] else ""
        return "~[" + ",".join(part for part in (nums, *("?" for _ in missing)) if part) + note + "]"

    if not citeproc:
        body = re.sub(r"~?[ \t]*\\(?:cite|citep|citet|citealp|parencite|textcite|autocite)\*?"
                      r"\s*(?:\[[^\]]*\]\s*(?=\[))?(?:\[(?P<note>[^\]]*)\]\s*)?"
                      r"\{(?P<keys>[^{}]+)\}", cite, body)

    def crossref(match):
        kind, key = match.groups()
        if key not in labels:
            warn(f"교차참조 번호를 찾을 수 없습니다. {key}")
        value = tag_text(labels.get(key, "??"))
        if kind == "eqref":
            return "(" + value + ")"
        if kind in ("autoref", "cref", "Cref"):
            prefix = {"eq": "Eq.", "fig": "Fig.", "tab": "Table", "sec": "Section"}.get(key.split(":")[0])
            if prefix:
                return prefix + "~" + (f"({value})" if prefix == "Eq." else value)
        return value

    body = re.sub(r"\\(eqref|autoref|ref|cref|Cref)\s*\{([^{}]+)\}", crossref, body)
    return "\n".join([math_text("\n".join(macros)), r"\begin{document}",
                      math_text(body), r"\end{document}"]), equations


def set_font(style, size, bold=None, italic=None, name="Times New Roman"):
    f = style.font
    f.name, f.size, f.color.rgb = name, Pt(size), RGBColor(0, 0, 0)
    if bold is not None:
        f.bold = bold
    if italic is not None:
        f.italic = italic
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(a), name)
    for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        rfonts.attrib.pop(qn(a), None)


def set_par(style, align=None, before=0, after=0, line=None, first=None, hanging=None, keep=None):
    p = style.paragraph_format
    if align is not None:
        p.alignment = align
    p.space_before, p.space_after = Pt(before), Pt(after)
    if line:                       # "at least": tall inline math is never clipped
        p.line_spacing = Pt(line)
        p.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
    if first is not None:
        p.first_line_indent = Inches(first)
    if hanging is not None:
        p.left_indent, p.first_line_indent = Inches(hanging), Inches(-hanging)
    if keep is not None:
        p.keep_with_next = keep


class StyleMap:
    """Style lookup by displayed name (pandoc's reference uses 'Heading 1')."""
    def __init__(self, d):
        self.d = d

    def __getitem__(self, name):
        for st in self.d.styles:
            if st.name.lower() == name.lower():
                return st
        raise KeyError(name)


def make_reference(path, pandoc):
    default = run_pandoc(pandoc, ["--print-default-data-file", "reference.docx"], path.parent).stdout
    path.write_bytes(default)
    d = Document(str(path))
    S = StyleMap(d)
    J, C = WD_ALIGN_PARAGRAPH.JUSTIFY, WD_ALIGN_PARAGRAPH.CENTER
    for n in ("Normal", "Body Text", "First Paragraph", "Compact", "Abstract", "Block Text"):
        set_font(S[n], 10)
    set_par(S["Body Text"], J, line=12, first=0.25)
    set_par(S["First Paragraph"], J, line=12, first=0)
    set_par(S["Compact"], J, line=12, first=0)
    set_par(S["Abstract"], J, line=12, first=0, after=4)
    set_font(S["Title"], 12, bold=True)
    set_par(S["Title"], C, after=4, line=14)
    set_font(S["Author"], 10)
    set_par(S["Author"], C, after=2)
    for n in ("Heading 1", "Heading 2", "Heading 3"):
        set_font(S[n], 10, bold=(n == "Heading 1"), italic=(n != "Heading 1"))
        set_par(S[n], WD_ALIGN_PARAGRAPH.LEFT, before=6, after=2, keep=True)
    for n in ("Caption", "Image Caption", "Table Caption"):
        set_font(S[n], 8, italic=False)
        set_par(S[n], J, before=2, after=6, line=9.5)
    for n in ("Figure", "Captioned Figure"):
        set_par(S[n], C, before=6, after=0, keep=True)
    set_font(S["Bibliography"], 8)
    set_par(S["Bibliography"], J, line=9.5, hanging=0.2)
    for name, italic in (("Affiliation", True), ("Email", False)):
        st = d.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        st.base_style = S["Normal"]
        set_font(st, 9, italic=italic)
        set_par(st, C, line=11)
    sec = d.sections[0]
    sec.orientation = WD_ORIENT.PORTRAIT
    sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    sec.left_margin = sec.right_margin = Inches(1)
    sec.top_margin, sec.bottom_margin = Inches(0.5), Inches(1)
    sec.header_distance, sec.footer_distance, sec.gutter = Inches(0.3), Inches(0.5), 0
    d.save(str(path))


# ----------------------------------------------------------------------------
# 3. post-processing of pandoc's docx
# ----------------------------------------------------------------------------
def to_in(v, text_width):
    v = v.strip().removeprefix("{").removesuffix("}").strip()
    m = re.fullmatch(r"((?:\d+(?:\.\d*)?|\.\d+)?)\s*\\(?:linewidth|textwidth|columnwidth)", v)
    if m:
        return (float(m[1]) if m[1] else 1.0) * text_width
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)\s*(in|cm|mm|pt|bp)", v)
    if m:
        return float(m[1]) * {"in": 1, "cm": 1 / 2.54, "mm": 1 / 25.4,
                              "pt": 1 / 72.27, "bp": 1 / 72}[m[2]]
    return None


TBLPR_ORDER = ["tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize",
               "tblStyleColBandSize", "tblW", "jc", "tblCellSpacing", "tblInd", "tblBorders",
               "shd", "tblLayout", "tblCellMar", "tblLook", "tblCaption", "tblDescription"]


def set_tblpr(table, el):
    """Insert el into w:tblPr replacing any same-name child, in schema order."""
    tblPr = table._tbl.tblPr
    name = el.tag.split("}")[1]
    for old in tblPr.findall(qn("w:" + name)):
        tblPr.remove(old)
    rank = TBLPR_ORDER.index(name)
    for i, child in enumerate(tblPr):
        cname = child.tag.split("}")[1]
        if cname in TBLPR_ORDER and TBLPR_ORDER.index(cname) > rank:
            tblPr.insert(i, el)
            return
    tblPr.append(el)


def empty_borders(element):
    b = OxmlElement(element)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "none")
        b.append(e)
    return b


def no_borders(table):
    set_tblpr(table, empty_borders("w:tblBorders"))
    jc = OxmlElement("w:jc")
    jc.set(qn("w:val"), "center")
    set_tblpr(table, jc)


def cell_width(cell, inches):
    cell.width = Inches(inches)
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def merge_roman_runs(d):
    """texmath splits \\mathrm{SINR} into one run per letter; join them so the
    word stays one upright run (easier to edit in Word's equation editor)."""
    M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

    def roman(r):
        sty = r.find(f"{M}rPr/{M}sty")
        t = r.find(f"{M}t")
        return (r.tag == f"{M}r" and sty is not None and sty.get(f"{M}val") == "p"
                and t is not None and (t.text or "").isalpha())
    for r in list(d.element.body.iter(f"{M}r")):
        if r.getparent() is None or not roman(r):
            continue
        nxt = r.getnext()
        while nxt is not None and roman(nxt):
            r.find(f"{M}t").text += nxt.find(f"{M}t").text
            nxt.getparent().remove(nxt)
            nxt = r.getnext()


def figure_table_layout(table, widths):
    no_borders(table)
    table.autofit = False
    tbl_width = table._tbl.tblPr.find(qn("w:tblW"))
    tbl_width.set(qn("w:type"), "dxa")
    tbl_width.set(qn("w:w"), str(Inches(sum(widths)).twips))
    margins = OxmlElement("w:tblCellMar")
    for side in ("top", "left", "bottom", "right"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:w"), "0")
        edge.set(qn("w:type"), "dxa")
        margins.append(edge)
    set_tblpr(table, margins)
    for column, width in zip(table.columns, widths):
        column.width = Inches(width)
    for row in table.rows:
        tr_properties = row._tr.get_or_add_trPr()
        if tr_properties.find(qn("w:cantSplit")) is None:
            tr_properties.insert_element_before(OxmlElement("w:cantSplit"), "w:trHeight", "w:tblHeader")
        for cell, width in zip(row.cells, widths):
            cell_width(cell, width)
            properties = cell._tc.get_or_add_tcPr()
            previous = properties.find(qn("w:tcBorders"))
            if previous is not None:
                properties.remove(previous)
            properties.insert_element_before(empty_borders("w:tcBorders"), "w:shd", "w:noWrap",
                                             "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign")


def postprocess(path, images, equations, work, warn):
    from docx.shape import InlineShape
    from PIL import Image

    doc = Document(path)
    section = doc.sections[0]
    width = (section.page_width - section.left_margin - section.right_margin) / Inches(1)
    height = (section.page_height - section.top_margin - section.bottom_margin) / Inches(1)
    styles = StyleMap(doc)
    markers = {
        "title": "Title", "author": "Author", "address": "Affiliation",
        "email": "Email", "ref": "Bibliography", "figcap": "Image Caption",
        "tabcap": "Table Caption",
    }
    for name in (*markers.values(), "Abstract"):
        try:
            styles[name]
        except KeyError:
            style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            style.base_style = styles["Normal"]
            if name in ("Author", "Affiliation", "Email"):
                set_font(style, 10 if name == "Author" else 9, italic=name == "Affiliation")
                set_par(style, WD_ALIGN_PARAGRAPH.CENTER, keep=True)

    used = set()

    def shape_sizes(paragraph):
        sizes = []
        for drawing in paragraph._p.xpath(".//wp:inline"):
            props = drawing.xpath(".//pic:cNvPr")
            title = drawing.docPr.get("name", "")
            name = " ".join((props[0].get("name", ""), props[0].get("descr", ""))) if props else title
            identified = re.search(r"tex2docx-image-\d+\.[\w]+", name + " " + title)
            if not identified:
                identified = re.search(r"tex2docx-image-\d+\.[\w]+", drawing.docPr.get("descr", ""))
            if not identified or identified[0] not in images:
                continue
            key = identified[0]
            used.add(key)
            spec = images[key]
            shape = InlineShape(drawing)
            aspect = shape.height / shape.width
            w = to_in(spec.get("width", ""), width)
            h = to_in(spec.get("height", ""), width)
            if ("width" in spec and w is None) or ("height" in spec and h is None):
                warn("일부 그림의 LaTeX 길이 표현을 해석할 수 없어 원본 비율로 배치했습니다.")
            if w and h and spec["keepaspectratio"]:
                w = min(w, h / aspect)
                h = w * aspect
            if not (w or h):
                with Image.open(work / key) as image:
                    dpi = image.info.get("dpi", (96,))[0] or 96
                    w = min(image.width / dpi, width)
            sizes.append((shape, w or h / aspect, h or w * aspect))
        return sizes

    def place(sizes, scale):
        for shape, w, h in sizes:
            shape.width, shape.height = Inches(w * scale), Inches(h * scale)

    for p in doc.paragraphs:
        for marker, name in markers.items():
            if p.text.startswith(MARK[marker]):
                p.style = styles[name]
                for run in p.runs:
                    if MARK[marker] in run.text:
                        run.text = run.text.replace(MARK[marker] + " ", "", 1).replace(MARK[marker], "", 1)
                if marker in ("title", "author", "address", "email", "tabcap"):
                    p.paragraph_format.keep_with_next = True
                break
        if p.text.startswith("Abstract:"):
            p.style = styles["Abstract"]
        if p._p.xpath(".//m:oMathPara"):
            fmt = p.paragraph_format
            fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fmt.first_line_indent = Inches(0)
            fmt.space_before = fmt.space_after = Pt(3)
        sizes = shape_sizes(p)
        if sizes:
            span = sum(w for _, w, _ in sizes)
            scale = min(1, (width - 0.09 * (len(sizes) - 1)) / span,
                        (height - 0.45) / max(h for _, _, h in sizes))
            place(sizes, scale)
            if not p.text.strip() or (p._p.getprevious() is not None
                                     and Paragraph(p._p.getprevious(), p._parent).text == MARK["figure"]):
                p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.first_line_indent = Inches(0)
                p.paragraph_format.keep_with_next = True
                p.paragraph_format.keep_together = True
                p.paragraph_format.space_before = Pt(5)
                p.paragraph_format.space_after = Pt(0)

    for p in list(doc.paragraphs):
        following = p._p.getnext()
        if p.text == MARK["figure"]:
            if following is not None and following.tag == qn("w:tbl"):
                table = Table(following, doc._body)
                count = len(table.columns)
                widths = [0.15] * count
                found = []
                for row in table.rows:
                    for idx, cell in enumerate(row.cells[:count]):
                        for cell_par in cell.paragraphs:
                            fmt = cell_par.paragraph_format
                            fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            fmt.line_spacing = 1.0
                            fmt.first_line_indent = Inches(0)
                            fmt.space_before = fmt.space_after = Pt(1)
                            fmt.keep_with_next = True
                            sizes = shape_sizes(cell_par)
                            if sizes:
                                widths[idx] = max(widths[idx], sum(w for _, w, _ in sizes))
                                found.extend(sizes)
                if found:
                    gap = 0.05
                    factor = min(1, (width - gap * count) / sum(widths),
                                 (height - 0.7) / max(h for _, _, h in found))
                    figure_table_layout(table, [w * factor + gap for w in widths])
                    place(found, factor)
            p._p.getparent().remove(p._p)
        elif p.text in equations:
            if following is None or not following.xpath(".//m:oMathPara"):
                warn(f"수식 ({equations[p.text]})을 편집 가능한 Word 수식으로 변환할 수 없었습니다.")
                p.text = f"({equations[p.text]})"
                continue
            # A narrow number column gives the equation room to wrap.
            number = equations[p.text]
            side = min(width / 3, max(0.4, 0.07 * (len(number) + 2)))
            table = doc.add_table(rows=1, cols=2)
            figure_table_layout(table, [width - side, side])
            p._p.addprevious(table._tbl)
            mid, right = table.rows[0].cells
            mid.paragraphs[0]._p.addprevious(following)
            mid._tc.remove(mid.paragraphs[-1]._p)
            right_p = right.paragraphs[0]
            right_p.style = Paragraph(following, mid).style
            right_p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            right_p.paragraph_format.first_line_indent = Inches(0)
            right_p.paragraph_format.space_before = right_p.paragraph_format.space_after = Pt(0)
            right_p.add_run(f"({number})")
            p._p.getparent().remove(p._p)

    missing = len(images.keys() - used)
    if missing:
        warn(f"Word에서 확인할 수 없는 그림이 {missing}개 있습니다. 변환 로그를 확인하세요.")
    merge_roman_runs(doc)
    # Word and LibreOffice otherwise may inherit their larger math default in math tables.
    for run in doc.element.body.xpath(".//m:oMath//m:r"):
        props = run.find(qn("w:rPr"))
        if props is None:
            props = OxmlElement("w:rPr")
            run.insert(1 if run.find(qn("m:rPr")) is not None else 0, props)
        size = props.find(qn("w:sz"))
        if size is None:
            size = OxmlElement("w:sz")
            props.append(size)
        size.set(qn("w:val"), "20")
    doc.save(path)


def validate_ast(tree, images):
    """Allow the DOCX writer to embed only the image files staged for this job."""
    if isinstance(tree, dict):
        if tree.get("t") == "Image":
            target = tree["c"][-1][0]
            if target not in images:
                raise ValueError(f"그림 참조를 해석할 수 없습니다. {target}")
        for value in tree.values():
            validate_ast(value, images)
    elif isinstance(tree, list):
        for value in tree:
            validate_ast(value, images)


def convert(source, output, *, main_tex=None, reference=None, aux=None, bbl=None, report=print):
    source, output = Path(source).resolve(), Path(output).resolve()
    suffix = source.suffix.lower()
    if suffix not in (".zip", ".tex") or not source.is_file():
        raise ValueError("Overleaf ZIP 또는 LaTeX .tex 파일을 선택하세요.")
    if output.suffix.lower() != ".docx":
        raise ValueError("저장할 파일 이름은 .docx로 끝나야 합니다.")
    if not output.parent.is_dir():
        raise ValueError("Word 파일을 저장할 폴더가 존재하지 않습니다.")
    if reference and output == Path(reference).resolve():
        raise ValueError("Word 서식 파일과 저장 파일은 서로 다른 경로를 사용하세요.")
    result = ConversionResult(output)

    def warn(message):
        if message not in result.warnings:
            result.warnings.append(message)
            report("주의  " + message)

    with TemporaryDirectory(prefix="overleaf-") as job, TemporaryDirectory(
            prefix=".overleaf-", dir=output.parent) as destination:
        job = Path(job)
        work = job / "pandoc"
        work.mkdir()
        if suffix == ".zip":
            report("ZIP 프로젝트를 읽는 중")
            candidates = zip_entrypoints(source)
            if main_tex is None:
                main_tex = default_entrypoint(candidates)
            if not main_tex or main_tex not in candidates:
                raise ValueError("ZIP에서 문서의 메인 .tex 파일을 선택하세요. " + ", ".join(candidates))
            root = job / "source"
            extract_project(source, root)
            main = root / main_tex
        else:
            main, root = source, source.parent
        report(f"메인 파일  {main.name}")
        tex, directories = expand_source(main, root)
        aux_path = Path(aux).resolve() if aux else sidecar(main, ".aux")
        bbl_path = Path(bbl).resolve() if bbl else sidecar(main, ".bbl")
        labels, cites = {}, {}
        if aux_path:
            labels, cites = parse_aux(aux_path, root if aux_path.is_relative_to(root) else aux_path.parent)
            report(f"AUX 번호 사용  {aux_path.name}")
        else:
            report("AUX 없이 원고와 참고문헌의 순서로 번호를 계산합니다.")

        bib_command = re.compile(r"\\(?:bibliography|addbibresource)\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}")
        commands = list(bib_command.finditer(tex))
        bibliography = []
        if bbl_path and not BIB.search(tex):
            bbl_text = source_text(bbl_path.read_bytes())
            if BIB.search(bbl_text):
                end = re.search(r"\\end\s*\{document\}", tex)
                pos = end.start() if end else len(tex)
                tex = tex[:pos] + "\n" + bbl_text + "\n" + tex[pos:]
                report(f"BBL 참고문헌 사용  {bbl_path.name}")
            else:
                warn("BBL의 thebibliography 목록을 읽을 수 없어 .bib 파일을 확인합니다.")
        if not BIB.search(tex):
            for match in commands:
                for name in match[1].split(","):
                    bib_path = local_file(name, directories, root, (".bib",))
                    if bib_path and bib_path not in bibliography:
                        bibliography.append(bib_path)
                    elif bib_path is None:
                        warn(f"참고문헌 파일을 찾을 수 없습니다. {name}")
            if bibliography:
                report("BIB 참고문헌에 대괄호 숫자 인용을 적용합니다.")
                if cites:
                    warn("BIB만으로 참고문헌을 생성해 인용 순서로 번호를 매겼습니다. PDF 번호를 재사용하려면 BBL을 추가하세요.")

        tex = bib_command.sub("", tex)
        tex = re.sub(r"\\bibliographystyle\s*\{[^{}]*\}|\\printbibliography(?:\[[^\]]*\])?", "", tex)
        report("수식, 교차참조, 그림을 준비하는 중")
        prepared, equations = preprocess(tex, labels, cites, bool(bibliography), warn)
        prepared, images = stage_images(prepared, tex, directories, root, work, warn)
        manuscript = work / "manuscript.tex"
        manuscript.write_text(prepared, encoding="utf-8")
        pandoc = pandoc_path()
        ref = Path(reference).resolve() if reference else APP_DIR / "optica_reference.docx"
        if not reference and not ref.exists():
            ref = work / "optica_reference.docx"
            make_reference(ref, pandoc)
        report("Optica Word 문서를 조판하는 중")
        parsed = run_pandoc(pandoc, ["--sandbox", "-f", "latex", "-t", "json", manuscript], work)
        tree = json.loads(parsed.stdout)
        validate_ast(tree, images)
        intermediate = work / "manuscript.json"
        intermediate.write_bytes(parsed.stdout)
        draft = Path(destination) / "converted.docx"
        command = ["-f", "json", "-t", "docx", "--reference-doc", ref, "-o", draft, intermediate]
        if bibliography:
            command.extend(["--citeproc", "--csl", APP_DIR / "numeric.csl",
                            "-M", "reference-section-title=References"])
            for bib_path in bibliography:
                command.extend(["--bibliography", bib_path])
        written = run_pandoc(pandoc, command, work)
        for proc in (parsed, written):
            for line in proc.stderr.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    warn(line.strip())
        postprocess(draft, images, equations, work, warn)
        os.replace(draft, output)
    report(f"저장 완료  {output.name}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", help="Overleaf ZIP or .tex file")
    parser.add_argument("-o", "--out", type=Path)
    parser.add_argument("--main", help="entrypoint inside ZIP")
    parser.add_argument("--ref", type=Path, help="reference DOCX")
    parser.add_argument("--aux", type=Path, help="compiled LaTeX AUX")
    parser.add_argument("--bbl", type=Path, help="compiled BibTeX BBL")
    args = parser.parse_args()
    if args.source is None:
        from tex2docx_gui import main as open_gui
        open_gui()
        return
    try:
        convert(args.source, args.out or args.source.with_suffix(".docx"), main_tex=args.main,
                reference=args.ref, aux=args.aux, bbl=args.bbl)
    except Exception as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
