"""Compare ldstr call sites in two original HellForge releases for translation review."""

import argparse
from collections import Counter, defaultdict
import csv
from difflib import SequenceMatcher
import hashlib
from itertools import pairwise
from pathlib import Path
import re

from build_launcher_preview import build_plan, read_assembly, scoped_plan


MODULES = ("HellForge.Launcher", "HellForge.SteamDownload")
FIELDS = (
    "assembly", "status", "old_location", "new_location", "old_token", "new_token",
    "old_text", "new_text", "old_translation", "new_translation",
    "old_candidates", "new_candidates",
)


def method_groups(refs):
    groups = defaultdict(lambda: defaultdict(list))
    for ref in refs:
        # C# renumbers async state machines when upstream adds or moves methods.
        type_name = re.sub(r"(?<=>d__)\d+(?=\.|$)", "", ref["type_path"])
        groups[(type_name, ref["method"])][ref["method_row"]].append(ref)
    return groups


def by_text(refs):
    index = defaultdict(list)
    for ref in refs:
        index[ref["text"]].append(ref)
    return index


def numbered_labels(refs):
    labels = defaultdict(list)
    for ref in refs:
        label = re.fullmatch(r"[0-9]+\s+(\S.*)", ref["text"])
        if label:
            labels[label[1]].append(ref)
    return labels


def call_site(ref):
    # The compiler can give separate MethodDefs the same physical method body.
    return ref["method_row"], ref["il_offset"]


def align_calls(old_refs, new_refs):
    # Like PR #1, use the text sequence in a method, keeping duplicate or
    # cross-method matches for review when they cannot be assigned one-to-one.
    old_methods, new_methods = method_groups(old_refs), method_groups(new_refs)
    matches = {}
    for key in old_methods.keys() & new_methods.keys():
        old_group, new_group = old_methods[key], new_methods[key]
        if len(old_group) != 1 or len(new_group) != 1:
            continue
        old = next(iter(old_group.values()))
        new = next(iter(new_group.values()))
        old_texts, new_texts = [ref["text"] for ref in old], [ref["text"] for ref in new]
        old_index, new_index = by_text(old), by_text(new)
        if old_texts == new_texts:
            for previous, current in zip(old, new):
                if len(old_index[previous["text"]]) == 1 or previous["il_offset"] == current["il_offset"]:
                    matches[call_site(current)] = (previous, "same")
            continue

        for text in old_index.keys() & new_index.keys():
            if len(old_index[text]) == len(new_index[text]) == 1:
                matches[call_site(new_index[text][0])] = (old_index[text][0], "same")

        matcher = SequenceMatcher(None, old_texts, new_texts, autojunk=False)
        # An identical run bounded by unique strings can carry repeated labels.
        anchors = [(-1, -1)]
        for a, c, size in matcher.get_matching_blocks():
            for index in range(size):
                text = old_texts[a + index]
                if len(old_index[text]) == len(new_index[text]) == 1:
                    anchors.append((a + index, c + index))
        anchors.append((len(old), len(new)))
        for (before_old, before_new), (after_old, after_new) in pairwise(anchors):
            if old_texts[before_old + 1:after_old] == new_texts[before_new + 1:after_new]:
                for previous, current in zip(old[before_old + 1:after_old], new[before_new + 1:after_new]):
                    matches[call_site(current)] = (previous, "same")

        for operation, a, b, c, d in matcher.get_opcodes():
            if (operation == "replace" and b - a == d - c == 1
                    and old_texts[a] not in new_index and new_texts[c] not in old_index):
                matches[call_site(new[c])] = (old[a], "changed")

        old_labels, new_labels = numbered_labels(old), numbered_labels(new)
        paired = {call_site(matches[call_site(ref)][0]) for ref in new if call_site(ref) in matches}
        for label in old_labels.keys() & new_labels.keys():
            if len(old_labels[label]) == len(new_labels[label]) == 1:
                previous, current = old_labels[label][0], new_labels[label][0]
                if call_site(previous) not in paired and call_site(current) not in matches:
                    matches[call_site(current)] = (previous, "changed")
    return matches


def location(ref):
    return f'{ref["type_path"]}.{ref["method"]}@{ref["il_offset"]} [MethodDef {ref["method_row"]}]'


def report_row(module, status, old, new, translations, old_candidates=(), new_candidates=()):
    translation = translations.get(old["operand_offset"]) if old else None
    if status == "same":
        status = "reusable" if translation else "unchanged"
    return {
        "assembly": module,
        "status": status,
        "old_location": location(old) if old else "",
        "new_location": location(new) if new else "",
        "old_token": old["token"] if old else "",
        "new_token": new["token"] if new else "",
        "old_text": old["text"] if old else "",
        "new_text": new["text"] if new else "",
        "old_translation": translation[1] if translation else "",
        "new_translation": translation[1] if status == "reusable" else "",
        "old_candidates": " | ".join(location(ref) for ref in old_candidates),
        "new_candidates": " | ".join(location(ref) for ref in new_candidates),
    }


def compare(module, old_refs, new_refs, translations):
    matches = align_calls(old_refs, new_refs)
    matched_old = {call_site(ref) for ref, _ in matches.values()}
    old_index, new_index = by_text(old_refs), by_text(new_refs)
    for new in new_refs:
        match = matches.get(call_site(new))
        if match:
            old, status = match
            yield report_row(module, status, old, new, translations)
        else:
            candidates = old_index.get(new["text"], [])
            status = "ambiguous" if candidates else "added"
            yield report_row(module, status, None, new, translations, old_candidates=candidates)
    for old in old_refs:
        if call_site(old) not in matched_old:
            candidates = new_index.get(old["text"], [])
            status = "unmapped_old" if candidates else "removed"
            yield report_row(module, status, old, None, translations, new_candidates=candidates)


def previous_translations(module, old, project):
    if module == MODULES[0]:
        plan, deferred = build_plan(old, project)
        print(f"{module}: {len(deferred)} previous rows excluded by the 0.4 builder")
        return plan
    refs_by_token = defaultdict(list)
    for ref in old["ldstr"]:
        refs_by_token[int(ref["token"], 16)].append(ref)
    return scoped_plan(refs_by_token, project / "steam-download-callpoints.csv")


def write_report(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True, help="folder with both previous original DLLs")
    parser.add_argument("--new", type=Path, required=True, help="folder with both new original DLLs")
    parser.add_argument("--previous-project", type=Path, help="optional 0.4 project folder for approved translations")
    parser.add_argument("--out", type=Path, required=True, help="UTF-8 CSV report path")
    args = parser.parse_args()
    if args.out.suffix.lower() != ".csv":
        parser.error("--out must be a .csv file")

    rows = []
    for module in MODULES:
        old = read_assembly(args.old / f"{module}.dll")
        new = read_assembly(args.new / f"{module}.dll")
        translations = previous_translations(module, old, args.previous_project) if args.previous_project else {}
        module_rows = list(compare(module, old["ldstr"], new["ldstr"], translations))
        rows.extend(module_rows)
        counts = Counter(row["status"] for row in module_rows)
        print(f"{module}: {len(old['ldstr'])} -> {len(new['ldstr'])} references, {dict(sorted(counts.items()))}")
        print(f"  old SHA-256 {hashlib.sha256(old['data']).hexdigest()}")
        print(f"  new SHA-256 {hashlib.sha256(new['data']).hexdigest()}")

    write_report(args.out, rows)


if __name__ == "__main__":
    main()
