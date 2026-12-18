"""Read an Overleaf project without running its TeX code."""

import re
import shutil
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import ZipFile


COMMENT = re.compile(r"(?<!\\)((?:\\\\)*)%[^\n]*\n?")
DOCUMENT = re.compile(r"\\begin\s*\{document\}")
INCLUDE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
GRAPHICS = re.compile(r"\\includegraphics\*?\s*(?:\[([^\]]*)\]\s*)?\{([^{}]+)\}")
EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif")
MAX_PROJECT_BYTES = 1024 ** 3


def source_text(data):
    if isinstance(data, bytes):
        data = data.decode("utf-8-sig")
    # Leave literal text in verbatim environments intact.
    segments = re.split(r"(\\begin\{(?:verbatim\*?|lstlisting)\}.*?"
                        r"\\end\{(?:verbatim\*?|lstlisting)\}|\\verb\*?([^\w\s]).*?\2)",
                        data, flags=re.S)
    return "".join(
        COMMENT.sub(r"\1", part) if i % 3 == 0 else part
        for i, part in enumerate(segments) if part is not None and i % 3 != 2
    )


def archive_path(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                   or re.search(r'[<>:"|?*\x00-\x1f]', part) for part in path.parts)):
        raise ValueError(f"ZIP 내부 경로를 사용할 수 없습니다. {name}")
    return path


def zip_entrypoints(source):
    with ZipFile(source) as archive:
        candidates = []
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename.replace("\\", "/"))
            if path.suffix.lower() != ".tex" or "__MACOSX" in path.parts:
                continue
            if entry.file_size > 16 * 1024 ** 2:
                continue
            try:
                tex = source_text(archive.read(entry))
            except UnicodeDecodeError:
                continue
            if DOCUMENT.search(tex):
                candidates.append(archive_path(entry.filename).as_posix())
    return sorted(candidates, key=lambda name: (name.count("/"), name.casefold()))


def default_entrypoint(candidates):
    if len(candidates) == 1:
        return candidates[0]
    conventional = [name for name in candidates if PurePosixPath(name).name.lower() == "main.tex"]
    return conventional[0] if len(conventional) == 1 else None


def extract_project(source, destination):
    with ZipFile(source) as archive:
        entries = archive.infolist()
        if sum(entry.file_size for entry in entries) > MAX_PROJECT_BYTES:
            raise ValueError("압축 해제 후 1 GB를 넘는 프로젝트는 변환할 수 없습니다.")
        seen = set()
        for entry in entries:
            path = archive_path(entry.filename)
            if "__MACOSX" in path.parts:
                continue
            key = path.as_posix().casefold()
            if key in seen or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError(f"ZIP에 중복 경로 또는 심볼릭 링크가 있습니다. {path}")
            seen.add(key)
            target = destination.joinpath(*path.parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as incoming, target.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)


def local_file(name, directories, root, extensions=()):
    path = Path(name.strip().replace("\\", "/"))
    if path.is_absolute() or path.drive or ":" in str(path):
        return None
    for directory in directories:
        base = (directory / path).resolve()
        if not base.is_relative_to(root):
            continue
        names = [base] if base.suffix else [base, *(base.with_suffix(ext) for ext in extensions)]
        for candidate in names:
            if candidate.is_file() and candidate.resolve().is_relative_to(root):
                return candidate
    return None


def expand_source(main, root):
    """Resolve includes relative to the main file and to the file containing the command."""
    directories = [main.parent]

    def read(path, stack):
        if path in stack:
            raise ValueError(f"순환 LaTeX include를 발견했습니다. {path.name}")
        if path.parent not in directories:
            directories.append(path.parent)
        tex = source_text(path.read_bytes())

        def expand(match):
            child = local_file(match[1], (main.parent, path.parent), root, (".tex",))
            if child is None:
                raise ValueError(f"{path.name}에서 포함한 파일을 찾을 수 없습니다. {match[1]}")
            return read(child, (*stack, path))

        return INCLUDE.sub(expand, tex)

    return read(main, ()), directories


def sidecar(main, extension):
    return next((p for p in (main.with_suffix(extension), main.with_name("output" + extension))
                 if p.is_file()), None)
