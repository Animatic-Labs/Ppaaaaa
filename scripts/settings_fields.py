"""Print setting names without importing or exposing their values."""

import argparse
import ast
import io
import re
import tokenize
from collections import Counter
from pathlib import Path


# Only fixed schema keys are disclosed; arbitrary mapping keys may be secrets.
DATABASE_KEYS = {
    "default", "ENGINE", "NAME", "USER", "PASSWORD", "HOST", "PORT",
    "OPTIONS", "init_command", "charset", "CONN_MAX_AGE",
    "CONN_HEALTH_CHECKS", "ATOMIC_REQUESTS", "AUTOCOMMIT", "TIME_ZONE",
    "TEST", "ssl", "read_default_file",
}
SETTING_NAME = re.compile(r"[A-Z][A-Z_0-9]*\Z")
OPTIONAL_FIELD = re.compile(r"#\s+([A-Z][A-Z_0-9]*)\s*=")


def database_fields(value, prefix):
    if not isinstance(value, ast.Dict):
        return
    for key, child in zip(value.keys, value.values):
        if isinstance(key, ast.Constant) and key.value in DATABASE_KEYS:
            path = prefix + "." + key.value
            yield path
            yield from database_fields(child, path)
        else:
            yield prefix + ".<other key>"


def fields(source):
    """Return only assignment names and known database field paths."""
    result = []
    skipped = []

    def visit(statements, conditional=False):
        for statement in statements:
            if isinstance(statement, ast.If):
                visit(statement.body, True)
                visit(statement.orelse, True)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = (
                    statement.targets if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for target in targets:
                    if (isinstance(target, ast.Name)
                            and SETTING_NAME.fullmatch(target.id)):
                        suffix = " (conditional)" if conditional else ""
                        result.append(target.id + suffix)
                        if target.id == "DATABASES":
                            result.extend(
                                "  " + path for path in database_fields(
                                    statement.value, target.id)
                            )
                    else:
                        skipped.append(statement.lineno)
            elif not isinstance(statement, (ast.Import, ast.ImportFrom)):
                skipped.append(statement.lineno)

    visit(ast.parse(source).body)
    return result, skipped


def setting_names(paths):
    return [path.split()[0] for path in paths if not path.startswith(" ")]


def template_fields(source):
    paths, skipped = fields(source)
    if skipped:
        raise ValueError("Unsupported template syntax")
    active = set(setting_names(paths))
    optional = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and token.start[1] == 0:
            match = OPTIONAL_FIELD.match(token.string)
            if match:
                optional.add(match[1])
    return active, optional - active


def report(source, template=None):
    paths, skipped = fields(source)
    names = setting_names(paths)
    lines = paths.copy()
    duplicates = sorted(name for name, count in Counter(names).items()
                        if count > 1)
    if duplicates:
        lines.extend(["", "Repeated assignments:", *duplicates])
    if template is not None:
        active, optional = template_fields(template)
        current = set(names)
        groups = [
            ("Absent active template fields:", active - current),
            ("Absent optional template fields:", optional - current),
            ("Not in template:", current - active - optional),
        ]
        for heading, items in groups:
            lines.extend(["", heading, *(sorted(items) or ["(none)"])])
    if skipped:
        lines.extend([
            "", "Unsupported statements on lines: "
            + ", ".join(map(str, skipped)),
        ])
    return "\n".join(lines), bool(skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--template", type=Path)
    args = parser.parse_args()
    try:
        source = args.file.read_text(encoding="utf-8-sig")
        template = (args.template.read_text(encoding="utf-8-sig")
                    if args.template else None)
        output, partial = report(source, template)
    except (OSError, UnicodeError, SyntaxError, ValueError,
            tokenize.TokenError, RecursionError):
        # SyntaxError often includes the original line, including credentials.
        parser.exit(1, "Cannot read or parse settings file.\n")
    print(output)
    return 2 if partial else 0


if __name__ == "__main__":
    raise SystemExit(main())
