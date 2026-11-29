import ast
from html.parser import HTMLParser
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tokenize


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_SECTIONS = ("Architecture diagram", "Use case flows", "Integration tests", "Fixes")
STATUS_LABELS = ("🟢 DONE", "🟠 PENDING")
SKILLS = ("review-payment-flow", "update-readme-for-pr")
LOCKFILES = {"package-lock.json", "pnpm-lock.yaml", "uv.lock", "yarn.lock"}
GENERATED_DIRECTORIES = {
    "__pycache__", ".pytest_cache", ".venv", "allure-results", "htmlcov",
    "node_modules", "playwright-report", "screenshots", "test-artifacts", "test-output",
    "test-reports", "test-results", "test_results", "transcripts",
}
GENERATED_FILES = re.compile(
    r"(?:^\.coverage(?:\.|$)|^\.DS_Store$|^lcov\.info$"
    r"|\.sqlite3?(?:-|$)|\.(?:pyc|pyo|log)$"
    r"|^(?:coverage|junit|pytest-report|test[-_](?:results?|reports?|output)"
    r"|screenshots?|transcripts?)(?:[-_.].*)?\.(?:html|jsonl?|md|out|png|txt|xml)$)",
    re.IGNORECASE,
)
QUOTED = r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
HEREDOC = r'''<<-?[ \t]*(?P<quote>["']?)(?P<end>[A-Za-z_]\w*)(?P=quote)[^\n]*\n.*?^[ \t]*(?P=end)[ \t]*$'''
YAML_SCALAR = (
    r"^(?P<indent>[ \t]*)(?:[^#\n]+:|-)[ \t]*[|>][-+0-9]*[ \t]*(?:#[^\n]*)?\n"
    r"(?:(?P=indent)[ \t]+[^\n]*(?:\n|$)|[ \t]*\n)*"
)
COMMENT_RULES = {
    ".css": (QUOTED + r"""|(?i:\burl)\([^\s"')]*[ \t]*\)""", r"/\*.*?\*/"),
    ".js": (QUOTED + r"|\x60(?:\\.|[^\x60\\])*\x60", r"^[ \t]*(?://[^\n]*|/\*.*?\*/)"),
    ".sh": (HEREDOC + "|" + QUOTED, r"^[ \t]*#[^\n]*"),
    ".yaml": (YAML_SCALAR + "|" + QUOTED, r"(?:^|[ \t]+)#[^\n]*"),
    ".yml": (YAML_SCALAR + "|" + QUOTED, r"(?:^|[ \t]+)#[^\n]*"),
}


class DashboardEntry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.dashboard = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        script = (attrs.get("src") or "").split("?", 1)[0].rsplit("/", 1)[-1]
        if attrs.get("data-view") == "overview" or (tag == "script" and script == "dashboard.js"):
            self.dashboard = True


class HTMLComments(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []

    def handle_comment(self, data):
        self.lines.append(self.getpos()[0])


def python_issues(source, name):
    try:
        tree = ast.parse(source, filename=str(name))
    except SyntaxError as error:
        yield f"{error.lineno or 1}: {error.msg}"
        return

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and not (token.start == (1, 0) and token.string.startswith("#!")):
            yield f"{token.start[0]}: source comment"

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                yield f"{node.body[0].lineno}: docstring"


def source_issues(path):
    if path.name in LOCKFILES:
        return
    if path.suffix == ".py":
        with tokenize.open(path) as stream:
            yield from python_issues(stream.read(), path.relative_to(ROOT))
        return
    if path.suffix == ".html":
        parser = HTMLComments()
        parser.feed(path.read_text(encoding="utf-8"))
        parser.close()
        for line in parser.lines:
            yield f"{line}: source comment"
        return
    if path.suffix in COMMENT_RULES:
        literals, comments = COMMENT_RULES[path.suffix]
        source = path.read_text(encoding="utf-8")
        for token in re.finditer(f"{literals}|(?P<comment>{comments})", source, re.MULTILINE | re.DOTALL):
            if token["comment"] and not (path.suffix == ".sh" and token.start() == 0 and source.startswith("#!")):
                line = source.count("\n", 0, token.start()) + 1
                yield f"{line}: source comment"


def architecture_issues(document):
    visible = re.sub(r"^(\x60{3,})[^\n]*\n.*?^\1[ \t]*$", "", document, flags=re.MULTILINE | re.DOTALL)
    headings = re.findall(r"^##[ \t]+(.+?)\s*$", visible, flags=re.MULTILINE)
    for heading in (*REQUIRED_SECTIONS, "Hermes operating contract"):
        if headings.count(heading) != 1:
            yield f"docs/ARCHITECTURE.md: expected one section named {heading}"
    for label in STATUS_LABELS:
        if label not in visible:
            yield f"docs/ARCHITECTURE.md: missing status label {label}"
    use_cases = re.findall(r"^###[ \t]+(UC-\d+)\b", visible, flags=re.MULTILINE)
    for number in range(1, 9):
        identifier = f"UC-{number:02}"
        if use_cases.count(identifier) != 1:
            yield f"docs/ARCHITECTURE.md: expected one heading for {identifier}"
    rows = re.findall(r"^\|[ \t]*(IT-\d+)[ \t]*\|[^\n]*\|([^|\n]*)\|[ \t]*$", visible, flags=re.MULTILINE)
    for number in range(1, 57):
        identifier = f"IT-{number:02}"
        entries = [row for case, row in rows if case == identifier]
        if len(entries) != 1 or not any(label in entries[0] for label in STATUS_LABELS):
            yield f"docs/ARCHITECTURE.md: expected one row with a status label for {identifier}"


def dashboard_issues(paths, *, root=ROOT):
    static = root / "banking" / "static"
    entry = static / "index.html"
    if entry not in paths or entry.is_symlink():
        yield "banking/static/index.html: missing canonical dashboard"

    for path in sorted(paths):
        if not path.is_relative_to(static) or path.suffix != ".html" or path.is_symlink():
            continue
        parser = DashboardEntry()
        parser.feed(path.read_text(encoding="utf-8"))
        parser.close()
        if path == entry and not parser.dashboard:
            yield "banking/static/index.html: must contain the dashboard entry point"
        if path != entry and parser.dashboard:
            yield f"{path.relative_to(root)}: extend the canonical dashboard instead of adding an entry point"

    server = root / "banking" / "server.py"
    try:
        tree = ast.parse(server.read_text(encoding="utf-8"))
        manifest = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "ASSETS" for target in node.targets))
        assets = ast.literal_eval(manifest)
        routes = [route for route, asset in assets.items() if asset[0] == entry.name]
    except (AttributeError, IndexError, OSError, StopIteration, SyntaxError, TypeError, ValueError):
        routes = []
    if routes != ["/"]:
        yield "banking/server.py: serve the existing dashboard at one route (/)"


def project_issues(paths):
    yield from dashboard_issues(paths)
    architecture = ROOT / "docs" / "ARCHITECTURE.md"
    if architecture not in paths or architecture.is_symlink():
        yield "docs/ARCHITECTURE.md: missing project harness"
    else:
        yield from architecture_issues(architecture.read_text(encoding="utf-8"))

    readme = ROOT / "README.md"
    if readme not in paths or readme.is_symlink():
        yield "README.md: missing project overview"
    else:
        overview = readme.read_text(encoding="utf-8")
        headings = re.findall(r"^## (.+)$", overview, flags=re.MULTILINE)
        if not headings or headings[-1] != "Launch":
            yield "README.md: end with launch instructions"
        images = re.findall(r"!\[[^\]]+\]\((docs/media/[^)]+)\)", overview)
        if not any(name.endswith(".gif") for name in images) or not any(not name.endswith(".gif") for name in images):
            yield "README.md: include an illustration and animated demo"
        for name in images:
            if ROOT / name not in paths:
                yield f"README.md: missing media {name}"

    for skill in SKILLS:
        path = ROOT / ".agents" / "skills" / skill / "SKILL.md"
        relative = path.relative_to(ROOT)
        if path not in paths or path.is_symlink():
            yield f"{relative}: missing project skill"
            continue
        metadata = re.match(r"\A---\n(.*?)\n---(?:\n|$)", path.read_text(encoding="utf-8"), re.DOTALL)
        frontmatter = metadata[1] if metadata else ""
        if not re.search(rf"^name:[ \t]+{re.escape(skill)}[ \t]*$", frontmatter, re.MULTILINE):
            yield f"{relative}: skill name must be {skill}"
        if not re.search(r"^description:[ \t]+\S", frontmatter, re.MULTILINE):
            yield f"{relative}: missing skill description"

    for path in sorted(paths):
        relative = path.relative_to(ROOT)
        if set(relative.parts[:-1]) & GENERATED_DIRECTORIES or GENERATED_FILES.search(path.name):
            yield f"{relative}: generated artifact"
        elif not path.is_symlink():
            for issue in source_issues(path):
                yield f"{relative}:{issue}"


def main():
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
    )
    paths = {ROOT / os.fsdecode(name) for name in names.split(b"\0") if name}
    issues = list(project_issues({path for path in paths if path.is_file() or path.is_symlink()}))
    if issues:
        print("\n".join(issues), file=sys.stderr)
        return 1
    print("Project checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
