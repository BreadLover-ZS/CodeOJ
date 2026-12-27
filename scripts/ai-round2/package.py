"""Run python3 scripts/ai-round2/package.py at the repo root with Git and Pandoc installed."""

import shutil
import subprocess
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
repo = here.parents[1]
backend = repo / "codeoj-backend"
name = "CodeOJ-AI-Windows-Round2"


def assemble(out):
    def copy(src, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)

    for folder in ("java", "worker"):
        for src in (here / folder).rglob("*"):
            if "target" in src.parts:
                continue
            if src.name in ("Dockerfile", "pom.xml", "check.py") or src.suffix in (
                ".java",
                ".properties",
                ".sql",
            ):
                copy(src, out / src.relative_to(here))
    for module, path in [
        ("question-service", "ai"),
        ("service-client", "filter/InnerApiAuthFilter.java"),
        ("service-client", "constant/InnerAuthConstant.java"),
        ("common", "exception/BusinessException.java"),
        ("common", "common/ErrorCode.java"),
    ]:
        base = backend / ("codeoj-backend-" + module) / "src/main/java"
        source = (
            base / "com/codeoj" / ("codeojbackend" + module.replace("-", "")) / path
        )
        for src in source.rglob("*.java") if source.is_dir() else [source]:
            copy(src, out / "java/src/main/java" / src.relative_to(base))
    for version, target in [("V001", "execution"), ("V006", "tutoring")]:
        (src,) = (backend / "mysql-init/migrations").glob(version + "__*.sql")
        copy(src, out / f"java/src/main/resources/{target}.sql")

    service = repo / "codeoj-ai-service"
    paths = [
        "app",
        "tests",
        "alembic",
        "knowledge",
        "evaluation",
        "pyproject.toml",
        "alembic.ini",
    ]
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *paths], cwd=service
    )
    for path in files.decode().split("\0"):
        if path:
            copy(service / path, out / "worker" / path)
    copy(here / "compose.yaml", out / "compose.yaml")
    for path in ("start.cmd", "run.ps1"):
        (out / path).write_bytes(
            (here / path).read_text("ascii").replace("\n", "\r\n").encode("ascii")
        )
    copy(repo / "docs/ai/AI编程辅导Windows第二轮联调指南.md", out / "README.md")
    subprocess.run(
        [
            "pandoc",
            "-s",
            "-M",
            "lang=zh-CN",
            "-M",
            "pagetitle=CodeOJ Java + Python",
            "README.md",
            "-o",
            "README.html",
        ],
        cwd=out,
        check=True,
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        assemble(Path(tmp))
        print(shutil.make_archive(str(repo / "outputs" / name), "zip", tmp))
