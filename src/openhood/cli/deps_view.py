"""`/deps` views and the startup notice: dependency reports as readable Markdown.

Default view is the sectioned summary (`deps_summary`), `/deps all` the full table (`deps_table`),
`/deps <name>` one package in detail (`deps_detail`). Texts live in cli/copy.py.
"""

import re
from collections import defaultdict
from difflib import get_close_matches

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.core.dependencies import compare
from openhood.core.dependency_lookup import Advisory, Report
from openhood.tools.base import short

SECTION_ROWS = 5  # rows shown per summary section; the rest folds into a "+N" line

# Attention order: vulnerabilities first, then major updates...
_ORDER = {
    "major": 1,
    "minor": 2,
    "patch": 3,
    "unlocked": 4,
    "not-found": 5,
    "unknown": 6,
    "ahead": 7,
    "current": 8,
}
_SEVERITY_RANK = {"critical": 4, "high": 3, "moderate": 2, "medium": 2, "low": 1}
_UPDATES = {"major", "minor", "patch"}


def _unused(report: Report) -> bool:
    return report.used_in == 0 and report.dependency.group == "runtime"


def _rank(report: Report) -> tuple[int, str]:
    return (
        0 if report.advisories else _ORDER.get(report.status, 9),
        report.dependency.name.lower(),
    )


def _severity_text(advisory: Advisory) -> str:
    key = advisory.severity.lower()
    return copy.DEPS_SEVERITY_LABELS.get(key, key or copy.DEPS_SEVERITY_UNKNOWN)


def _severity_rank(advisory: Advisory) -> int:
    return _SEVERITY_RANK.get(advisory.severity.lower(), 0)


def _worst(report: Report) -> Advisory:
    return max(report.advisories, key=_severity_rank)


def _fixed_version(report: Report) -> str:
    """Highest first-patched version among the advisories (upgrading there clears them all)."""
    best = ""
    for advisory in report.advisories:
        if advisory.fixed and (not best or compare(advisory.fixed, best) > 0):
            best = advisory.fixed
    return best


def _by_risk(report: Report) -> tuple[int, int, str]:
    return (-_severity_rank(_worst(report)), *_runtime_first(report))


def _runtime_first(report: Report) -> tuple[int, str]:
    return (0 if report.dependency.group == "runtime" else 1, report.dependency.name.lower())


def _name_cell(report: Report) -> str:
    dep = report.dependency
    group = copy.DEPS_GROUP_LABELS.get(dep.group)
    return f"`{dep.name}`" + (f" _{group}_" if group else "")


def _more(total: int) -> str:
    return copy.deps_more(total - SECTION_ROWS) if total > SECTION_ROWS else ""


def _table(headers: tuple[str, ...], rows: list[list[str]], total: int) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    table = "\n".join(lines)
    return f"{table}\n\n{_more(total)}" if total > SECTION_ROWS else table


def _names(reports: list[Report]) -> str:
    shown = ", ".join(f"`{r.dependency.name}`" for r in reports[:SECTION_ROWS])
    return f"{shown} {_more(len(reports))}" if len(reports) > SECTION_ROWS else shown


def _files(paths: list[str]) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:3])
    return f"{shown} {copy.deps_more(len(paths) - 3)}" if len(paths) > 3 else shown


def _broken(errors: list[str]) -> str:
    """Broken manifests by file name; the parser's own message stays out of the view."""
    return copy.deps_broken(len(errors), _files([e.split(":")[0] for e in errors]))


def _risky_section(risky: list[Report]) -> str:
    rows: list[list[str]] = []
    for r in sorted(risky, key=_by_risk)[:SECTION_ROWS]:
        fixed = _fixed_version(r)
        installed = r.dependency.installed or "—"
        rows.append(
            [
                _name_cell(r),
                f"{installed} → {fixed}" if fixed else installed,
                _severity_text(_worst(r)),
                copy.deps_advisory_count(len(r.advisories)),
            ]
        )
    table = _table(copy.DEPS_COLUMNS_RISKY, rows, len(risky))
    return f"### {copy.deps_section_risky(len(risky))}\n\n{table}"


def _major_section(major: list[Report]) -> str:
    runtime = sum(r.dependency.group == "runtime" for r in major)
    rows = [
        [_name_cell(r), r.dependency.installed or "—", r.latest or "—"]
        for r in sorted(major, key=_runtime_first)[:SECTION_ROWS]
    ]
    table = _table(copy.DEPS_COLUMNS_MAJOR, rows, len(major))
    return f"### {copy.deps_section_major(len(major), runtime)}\n\n{table}"


def _unused_section(unused: list[Report]) -> str:
    listing = "\n".join(f"- `{r.dependency.name}`" for r in unused[:SECTION_ROWS])
    more = f"\n\n{_more(len(unused))}" if len(unused) > SECTION_ROWS else ""
    return (
        f"### {copy.deps_section_unused(len(unused))}\n\n{listing}{more}\n\n{copy.DEPS_UNUSED_NOTE}"
    )


def _count_line(reports: list[Report]) -> str:
    def count(*statuses: str) -> int:
        return sum(r.status in statuses for r in reports)

    return copy.deps_counts(
        count("minor", "patch"), count("current", "ahead"), count("unlocked"), count("unknown")
    )


def _unique(reports: list[Report]) -> list[Report]:
    """One report per package version: monorepos list the same package in many files."""
    seen: set[tuple[str, str | None]] = set()
    unique: list[Report] = []
    for r in sorted(reports, key=_runtime_first):  # the runtime entry represents the package
        key = (r.dependency.purl, r.dependency.installed)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def deps_summary(
    reports: list[Report], unparsed: list[str], errors: list[str], network: str | None
) -> str:
    """Default `/deps`: small sections in attention order; details via `all` and `<name>`."""
    reports = _unique(reports)
    risky = [r for r in reports if r.advisories]
    major = [r for r in reports if r.status == "major"]
    updates = sum(r.status in _UPDATES for r in reports)
    unused = sorted((r for r in reports if _unused(r)), key=_runtime_first)
    missing = sorted((r for r in reports if r.status == "not-found"), key=_runtime_first)
    blocks = [copy.deps_head(len(reports), len(risky), updates, len(major))]
    if network:
        blocks.append(f"{g.ALERT} {network}")
    if risky:
        blocks.append(_risky_section(risky))
    if major:
        blocks.append(_major_section(major))
    if unused:
        blocks.append(_unused_section(unused))
    if missing:
        blocks.append(copy.deps_missing(len(missing), _names(missing)))
    if unparsed:
        blocks.append(copy.deps_unparsed(_files(unparsed)))
    if errors:
        blocks.append(_broken(errors))
    counts = _count_line(reports)
    if counts:
        blocks.append(counts)
    blocks.append(copy.DEPS_FOOTER_SUMMARY)
    return "\n\n".join(blocks)


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def deps_detail(reports: list[Report], query: str) -> str:
    """Everything about one package; close names when there is no match."""
    wanted = _canon(query)
    matches = [r for r in reports if _canon(r.dependency.name) == wanted]
    matches = matches or [r for r in reports if _canon(r.dependency.name).endswith(f"/{wanted}")]
    if not matches:
        names = sorted({r.dependency.name for r in reports})
        close = [n for n in names if wanted in _canon(n)]
        close += [n for n in get_close_matches(query, names, n=5, cutoff=0.6) if n not in close]
        return copy.deps_not_found(query, close[:5])
    by_purl: dict[str, list[Report]] = defaultdict(list)
    for r in matches:
        by_purl[r.dependency.purl].append(r)
    return "\n\n".join(_detail_block(group) for group in by_purl.values())


def _used_text(report: Report) -> str:
    if report.used_in is None:
        return copy.DEPS_NOT_COUNTED
    if _unused(report):
        return copy.DEPS_UNUSED_ZERO
    return copy.deps_used_in(report.used_in)


def _place(report: Report) -> str:
    dep = report.dependency
    versions = copy.deps_declared_installed(dep.declared or "—", dep.installed or "—")
    group = copy.DEPS_GROUP_LABELS.get(dep.group, copy.DEPS_RUNTIME)
    status = copy.DEPS_STATUS_LABELS.get(report.status, report.status)
    return f"- `{dep.manifest or '—'}` · {group} · {versions} · {status}"


def _detail_block(group: list[Report]) -> str:
    first = group[0]
    lines = [f"### `{first.dependency.name}` · {first.dependency.ecosystem}"]
    if first.description:
        lines.append(first.description)
    facts = [
        f"**{copy.DEPS_FACT_LATEST}:** {first.latest or '—'}",
        f"**{copy.DEPS_FACT_USAGE}:** {_used_text(first)}",
    ]
    if first.deprecated:
        facts.append(f"**{copy.DEPS_FACT_STATE}:** {first.deprecated}")
    lines.append(" · ".join(facts))
    places = [_place(r) for r in group]
    lines.append(f"**{copy.DEPS_FILES_TITLE}**\n\n" + "\n".join(places))
    seen: set[tuple[str, tuple[str, ...]]] = set()
    advisories: list[Advisory] = []
    for r in group:
        for a in r.advisories:
            if (a.title, a.ids) not in seen:
                seen.add((a.title, a.ids))
                advisories.append(a)
    if advisories:
        rows: list[str] = []
        for a in sorted(advisories, key=lambda a: -_severity_rank(a)):
            ids = f" ({', '.join(a.ids[:2])})" if a.ids else ""
            fix = f" · {copy.deps_fixed_by(a.fixed)}" if a.fixed else ""
            rows.append(f"- **{_severity_text(a)}** · {a.title}{ids}{fix} · {a.url}")
        lines.append(f"**{copy.deps_advisories_title(len(advisories))}**\n\n" + "\n".join(rows))
    return "\n\n".join(lines)


def deps_table(
    reports: list[Report], unparsed: list[str], errors: list[str], network: str | None
) -> str:
    risky = [r for r in reports if r.advisories]
    updates = [r for r in reports if r.status in _UPDATES]
    major = sum(r.status == "major" for r in updates)
    unused = [r for r in reports if _unused(r)]
    missing = [r for r in reports if r.status == "not-found"]
    head = [
        copy.deps_head(len(reports), len(risky), len(updates), major)
        + copy.deps_head_unused(len(unused))
    ]
    if network:
        head.append(f"{g.ALERT} {network}")
    columns = copy.DEPS_COLUMNS_FULL
    rows = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for r in sorted(reports, key=_rank):
        dep = r.dependency
        status = copy.DEPS_STATUS_LABELS.get(r.status, r.status)
        if r.advisories:
            worst = _worst(r)
            fix = f", {copy.deps_fixed_by(worst.fixed)}" if worst.fixed else ""
            count = copy.deps_advisory_count(len(r.advisories))
            status = f"**{count}** ({_severity_text(worst)}{fix}) · {status}"
        if r.deprecated:
            status += f" · {r.deprecated}"
        used = "—" if r.used_in is None else ("**0**" if _unused(r) else str(r.used_in))
        rows.append(
            f"| {_name_cell(r)} | {short(r.description, 60) or '—'} | {used} | "
            f"{dep.installed or (dep.declared or '—')} | {r.latest or '—'} | {status} |"
        )
    foot: list[str] = []
    for r in sorted(risky, key=_by_risk):
        worst = _worst(r)
        ids = f" ({', '.join(worst.ids[:2])})" if worst.ids else ""
        more = (
            f" · {copy.deps_advisory_more(len(r.advisories) - 1)}" if len(r.advisories) > 1 else ""
        )
        foot.append(
            f"- `{r.dependency.name}` {r.dependency.installed}: {worst.title}{ids}{more} · "
            f"`/deps {r.dependency.name}`"
        )
    if unused:
        foot.append(f"**0**: {copy.DEPS_UNUSED_NOTE}")
    if missing:
        foot.append(copy.deps_missing(len(missing), _names(missing)))
    if unparsed:
        foot.append(copy.deps_unparsed(_files(unparsed)))
    if errors:
        foot.append(_broken(errors))
    foot.append(copy.DEPS_FOOTER_TABLE)
    return "\n\n".join(["\n".join(head), "\n".join(rows), "\n".join(foot)])


def deps_notice(reports: list[Report]) -> str | None:
    risky = sum(bool(r.advisories) for r in reports)
    major = sum(r.status == "major" for r in reports)
    if not risky and not major:
        return None
    return copy.deps_notice(risky, major)
