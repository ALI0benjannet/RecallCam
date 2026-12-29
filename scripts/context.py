"""Read focused, current RecallCam guidance without dependencies or an index."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = "RecallCam_Cahier_des_Charges"
TEAM = "Team_Work_Split"


def key(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def headings(lines):
    fence = ""
    for i, line in enumerate(lines):
        if fence:
            if line.strip().startswith(fence):
                fence = ""
        elif line.lstrip().startswith(("```", "~~~")):
            fence = line.lstrip()[:3]
        elif match := re.match(r"^(#{1,6})\s+(.+)", line):
            yield i, len(match[1]), match[2]


def section(lines, query):
    titles = list(headings(lines))
    matches = [
        (i, depth) for i, depth, title in titles if str(i + 1) == query or key(title) == key(query)
    ]
    if not matches and key(query):
        matches = [(i, d) for i, d, t in titles if key(t).startswith(key(query) + " ")]
    if len(matches) != 1:
        choices = ", ".join(f"{i+1} {t}" for i, depth, t in titles if (i, depth) in matches)
        raise ValueError(f"Expected one heading for {query!r}. Use heading line numbers. {choices}")
    start, level = matches[0]
    end = next((i for i, d, _ in titles if i > start and d <= level), len(lines))
    return "\n".join(lines[start:end]).strip()


def guides(root):
    paths = [*root.glob("*.md"), *root.glob("docs/*.md"), *root.glob("front/*.md")]
    return {p.relative_to(root).as_posix(): p for p in sorted(paths) if p.is_file()}


def document(files, request):
    name, sep, query = request.partition("#")
    name = {"spec": SPEC, "team": TEAM, "status": "Feature_Status"}.get(name, name)
    names = [n for n, p in files.items() if key(p.stem) == key(name)]
    if name in files:
        names = [name]
    if len(names) != 1:
        options = names or [n for n in files if key(name) in key(n)]
        if not options:
            raise ValueError(f"No guide matching {name!r}. Use docs --list.")
        if len(options) == 1:
            names = options
        elif sep:
            raise ValueError("Specify a path from " + ", ".join(options))
        else:
            return "\n".join(options)
    path = names[0]
    lines = files[path].read_text(encoding="utf-8").splitlines()
    if sep:
        return path + "\n" + section(lines, query)
    return "\n".join([path, *(f"{i+1} {t}" for i, _, t in headings(lines))])


def rows(path, size):
    result = {}
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not re.match(r"^\|\s*[PR]\d", line):
            continue
        task, *cells = [s.strip() for s in re.split(r"(?<!\\)\|", line.strip("| "))]
        if not re.fullmatch(r"[PR]\d{2}", task) or len(cells) != size or not all(cells):
            raise ValueError(f"{path.name}:{i} invalid task row")
        if task in result:
            raise ValueError(f"{path.name}:{i} duplicate {task}")
        result[task] = cells
    return result


def lookup(root, mode, values):
    docs = root / "docs"
    team = docs / f"{TEAM}.md"
    work = rows(team, 2)
    status = rows(docs / "Feature_Status.md", 4)
    routes = rows(docs / "Agent_Context.md", 3)
    if not work or work.keys() != status.keys() or work.keys() != routes.keys():
        diff = (work.keys() ^ status.keys()) | (work.keys() ^ routes.keys())
        raise ValueError(f"Task coverage differs across split, status and routes: {sorted(diff)}")
    split = team.read_text(encoding="utf-8").splitlines()
    owners = {w[0] for w in work.values()}
    spec = (docs / f"{SPEC}.md").read_text(encoding="utf-8").splitlines()
    modules = set()
    for task, (paths, related, module) in routes.items():
        if status[task][0] != work[task][0]:
            raise ValueError(f"{task} owner mismatch")
        for guide in paths.split():
            if not (docs / f"{guide}.md").is_file():
                raise ValueError(f"{task} missing guide {guide}")
        if related != "-" and not set(related.split()) <= work.keys():
            raise ValueError(f"{task} unknown related ID in {related}")
        modules.add(module)
    if mode == "check":
        for module in modules:
            section(spec, module)
        for title in ("Required evaluation scope", "Mohamed Elgheith implementation priority"):
            section(split, title)
        for owner in owners:
            if not any(line.startswith(f"| {owner} |") for line in split):
                raise ValueError(f"Unknown team member {owner}")
        return f"Context OK · {len(work)} tasks · {len(owners)} owners"

    def summary(task):
        owner, state, _, _ = status[task]
        return f"{task} {owner} ({state.split('**')[1] if '**' in state else state})"

    output = ["Recorded scope only. Verify inputs in the checkout before integration."]
    if mode == "find":
        terms = key(" ".join(values)).split()
        matches = []
        for task, (_, assignment) in work.items():
            guide = routes[task][0]
            haystack = key(f"{task} {guide} {assignment} {status[task][1]}")
            if terms and all(term in haystack for term in terms):
                matches.append(f"{summary(task)} {guide}")
        if not matches:
            raise ValueError("No matching P/R tasks. Try fewer terms or docs <topic>.")
        return "\n".join(matches)
    if mode == "owner":
        name = " ".join(values)
        matches = [o for o in owners if key(o) == key(name)]
        if len(matches) != 1:
            raise ValueError("Use a full team name: " + ", ".join(sorted(owners)))
        owner = matches[0]
        output.extend(
            summary(t) + " " + routes[t][0].split()[0] for t, w in work.items() if w[0] == owner
        )
        output.append("Team guidance (initial scaffold, verify current task rows):")
        output.extend(line for line in split if line.startswith(f"| {owner} |"))
        priority = f"{owner} implementation priority"
        if f"### {priority}" in split:
            output.append(section(split, priority))
        return "\n".join(output)

    tasks = list(dict.fromkeys(t.upper() for t in values))
    related = set()
    for task in tasks:
        if task not in work:
            raise ValueError(f"Unknown {task}. Use P/R IDs or docs status#application-foundations.")
        paths, checks, module = routes[task]
        owner, state, start, live = status[task]
        output.extend(
            [
                f"{task} · {owner} · {work[task][1]}",
                f"State: {state}",
                f"Can start: {start}",
                f"Live integration: {live}",
                "Read: "
                + " ".join(f"docs/{p}.md" for p in paths.split())
                + f" · docs spec#{module}",
            ]
        )
        if checks != "-":
            related.update(checks.split())
    if related.difference(tasks):
        output.append("Check as applicable, not automatic blockers:")
        output.extend(summary(t) for t in sorted(related.difference(tasks)))
    if set(tasks) & {"P16", "R14", "R18"}:
        output.append(section(split, "Mohamed Elgheith implementation priority"))
    if set(tasks) & {"P05", "P17", "R15", "R16", "R17", "R18"}:
        output.append(section(split, "Required evaluation scope"))
    return "\n".join(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode in ("task", "owner", "find", "docs", "check", "git"):
        cmd = commands.add_parser(mode)
        if mode in {"task", "owner", "find"}:
            cmd.add_argument("values", nargs="+")
        if mode == "docs":
            cmd.add_argument("values", nargs="*")
            cmd.add_argument("--list", action="store_true")
    args = parser.parse_args()
    try:
        if args.mode == "docs":
            files = guides(ROOT)
            if args.list:
                print("\n".join(files))
            elif args.values:
                print("\n".join(document(files, v) for v in args.values))
            else:
                parser.error("Provide a topic, Guide#heading or --list")
        elif args.mode == "git":
            print((ROOT / "docs/Feature_Branches.md").read_text(encoding="utf-8").strip())
        else:
            print(lookup(ROOT, args.mode, getattr(args, "values", [])))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
