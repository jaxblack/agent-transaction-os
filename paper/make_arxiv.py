"""Build the clean arXiv source package and compiled preprint PDF via Tectonic.

Produces:
- `paper/main.pdf` (in-place preprint compile check)
- `paper/arxiv_build/` (clean build directory with compiled `main.bbl` and `main.pdf`)
- `paper/arxiv_build/atos_arxiv_source.tar.gz` (ready for direct arXiv upload)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "arxiv_build"


def _find_tectonic() -> Path:
    cand_env = Path(os.environ.get("LOCALAPPDATA", "")) / "limbo-tools" / "tectonic.exe"
    if cand_env.exists():
        return cand_env
    which = shutil.which("tectonic")
    if which:
        return Path(which)
    raise FileNotFoundError("Could not find tectonic executable")


def main() -> None:
    tectonic = _find_tectonic()
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "sections").mkdir(parents=True)
    (OUT / "generated").mkdir()

    main_tex = (HERE / "main.tex").read_text(encoding="utf-8")
    (OUT / "main.tex").write_text(main_tex, encoding="utf-8")

    for name in ("tmlr.sty", "fancyhdr.sty", "tmlr.bst", "math_commands.tex", "references.bib"):
        shutil.copy2(HERE / name, OUT / name)

    for f in (HERE / "sections").glob("*.tex"):
        shutil.copy2(f, OUT / "sections" / f.name)

    all_tex_text = " ".join(
        p.read_text(encoding="utf-8") for p in [OUT / "main.tex", *(OUT / "sections").glob("*.tex")]
    )
    used_gen = set(re.findall(r"generated/([\w.\-]+)", all_tex_text))
    for name in sorted(used_gen):
        src = HERE / "generated" / name
        if not src.exists():
            for ext in (".tex", ".pdf"):
                if (HERE / "generated" / f"{name}{ext}").exists():
                    src = HERE / "generated" / f"{name}{ext}"
                    break
        if not src.exists():
            raise FileNotFoundError(f"Missing generated artifact referenced in TeX: {name}")
        shutil.copy2(src, OUT / "generated" / src.name)

    proc = subprocess.run(
        [str(tectonic), "--keep-intermediates", "--keep-logs", "main.tex"],
        cwd=OUT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Tectonic failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    assert (OUT / "main.bbl").exists(), "main.bbl was not produced"
    assert (OUT / "main.pdf").exists(), "main.pdf was not produced"
    shutil.copy2(OUT / "main.pdf", HERE / "main.pdf")

    # Inline `\input{main.bbl}` in the archived `main.tex` so standalone compilation
    # without `references.bib` (including Tectonic and arXiv TeXLive) resolves all citations!
    archived_main = (OUT / "main.tex").read_text(encoding="utf-8")
    archived_main = archived_main.replace(
        "\\bibliography{references}\n\\bibliographystyle{tmlr}",
        "\\input{main.bbl}",
    )
    (OUT / "main.tex").write_text(archived_main, encoding="utf-8")

    # Ensure trailing newlines for arXiv ingest
    for p in OUT.rglob("*"):
        if p.suffix in (".tex", ".bbl", ".sty") and p.is_file():
            data = p.read_bytes()
            if data and not data.endswith(b"\n"):
                p.write_bytes(data + b"\n")

    members = ["main.tex", "main.bbl", "tmlr.sty", "tmlr.bst", "fancyhdr.sty", "math_commands.tex"]
    members += [f"sections/{p.name}" for p in sorted((OUT / "sections").glob("*.tex"))]
    members += [f"generated/{p.name}" for p in sorted((OUT / "generated").iterdir())]

    tar_path = OUT / "atos_arxiv_source.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        for m in members:
            tar.add(OUT / m, arcname=m)

    print(f"Compiled PDF: {HERE / 'main.pdf'} ({(HERE / 'main.pdf').stat().st_size / 1024:.1f} KiB)")
    print(f"arXiv source tarball: {tar_path} ({tar_path.stat().st_size / 1024:.1f} KiB, {len(members)} files)")


if __name__ == "__main__":
    main()
