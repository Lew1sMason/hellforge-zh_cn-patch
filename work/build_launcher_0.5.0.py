"""Rebuild the zh-CN HellForge launcher on top of a 0.5.0-beta assembly.

Reads the 0.4.0 launcher assembly plus the 0.4.0 project tables
(zh-cn-master.csv, sync-callpoints.csv, steam-download-callpoints.csv), resolves
every approved call point onto the 0.5.0 assembly, then rebuilds the #US heap
into a new PE section and rewrites the ldstr tokens that point at it.

Matching order for one call point:
  1. same type + method + IL offset      (0.5.0 kept the layout)
  2. same type + method + IL offset via the method's string-sequence alignment
  3. same type + method + unique text
  4. unique text across the assembly
  5. unique text under that method name anywhere

Usage:
    python work/build_launcher_0.5.0.py --target-dir <unpatched 0.5.0 launcher dir>

Writes build/0.5.0/HellForge.Launcher.dll, HellForge.SteamDownload.dll and
build-report.json. Nothing outside --out is written.
"""
import argparse
import contextlib
import csv
import difflib
import hashlib
import io
import json
import runpy
import struct
import sys
from collections import defaultdict
from pathlib import Path

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
USER_STRING = 0x70000000


def read_assembly(path, reader):
    """Load work/pe_meta.py against one file and hand back its globals."""
    with contextlib.redirect_stderr(io.StringIO()):
        return runpy.run_path(str(reader), run_name="pe", init_globals={"PATH": str(path)})


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def locator_matches(ref, locator):
    """Match 'Type.Method@il_offset' against one ldstr reference."""
    method, at, offset = locator.rpartition("@")
    if not at or not offset.isdecimal() or ref["il_offset"] != int(offset):
        return False
    if method == ref["method"]:
        return True
    if not method.endswith("." + ref["method"]):
        return False
    qualifier = method[: -len(ref["method"]) - 1]
    types = ref["type_path"].split(".")
    size = len(qualifier.split("."))
    return any(".".join(types[end - size:end]) == qualifier
               for end in range(size, len(types) + 1))


def align_by_method(src, tgt):
    """Line up each method's ldstr sequence in both assemblies and pair equal runs."""
    def bucket(asm):
        out = defaultdict(list)
        for r in asm["ldstr"]:
            out[(r["type_path"], r["method"])].append(r)
        for refs in out.values():
            refs.sort(key=lambda r: r["il_offset"])
        return out

    s, t = bucket(src), bucket(tgt)
    mapping = {}
    for key, srefs in s.items():
        trefs = t.get(key)
        if not trefs:
            continue
        matcher = difflib.SequenceMatcher(
            None, [r["text"] for r in srefs], [r["text"] for r in trefs], autojunk=False)
        for block in matcher.get_matching_blocks():
            for k in range(block.size):
                mapping[srefs[block.a + k]["operand_offset"]] = trefs[block.b + k]
    return mapping


def build_plan(src, tgt, rows, aligned, stats, unresolved, kind):
    by_text = defaultdict(list)
    by_method_text = defaultdict(list)
    for r in tgt["ldstr"]:
        by_text[r["text"]].append(r)
        by_method_text[(r["method"], r["text"])].append(r)

    by_token = defaultdict(list)
    for r in src["ldstr"]:
        by_token[int(r["token"], 16)].append(r)

    plan = {}
    for row in rows:
        refs = by_token.get(int(row["token"], 16), [])
        hits = [r for r in refs if locator_matches(r, row["locator"])]
        if len(hits) != 1:
            stats["source_locator_miss"] += 1
            continue
        s = hits[0]
        if s["text"] != row["original"]:
            stats["source_text_miss"] += 1
            continue
        translation = row["translation"]
        if translation == row["original"]:
            stats["identical"] += 1
            continue

        t, how = aligned.get(s["operand_offset"]), "align"
        if t is None:
            same = [r for r in by_text.get(s["text"], [])
                    if r["type_path"] == s["type_path"] and r["method"] == s["method"]]
            if len(same) == 1:
                t, how = same[0], "method-text"
            else:
                cands = by_text.get(s["text"], [])
                mcands = by_method_text.get((s["method"], s["text"]), [])
                if len(cands) == 1:
                    t, how = cands[0], "text-unique"
                elif len(mcands) == 1:
                    t, how = mcands[0], "method-name-text"
                else:
                    reason = "text-absent" if not cands and not mcands else f"ambiguous:{len(cands)}"
                    stats["unresolved_" + reason] += 1
                    unresolved.append({"source": row["item_id"], "text": s["text"],
                                       "method": s["method"], "type": s["type_path"],
                                       "il": s["il_offset"], "reason": reason,
                                       "translation": translation})
                    continue
        if t["text"] != s["text"]:
            stats["text_differs"] += 1
            continue
        if plan.get(t["operand_offset"], (None, None))[1] not in (None, translation):
            stats["conflict"] += 1
            continue
        plan[t["operand_offset"]] = (int(t["token"], 16), translation)
        stats[f"mapped_{kind}_{how}"] += 1
    return plan


def apply_extras(tgt, path, plan, stats, unresolved):
    """Strings that are new in the target version get their own table.

    Columns: original, translation, methods, note. methods is a ';' list of
    MethodDef names; every reference inside it is rewritten, outside it ignored.
    """
    if not Path(path).exists():
        return plan
    by_text = defaultdict(list)
    for r in tgt["ldstr"]:
        by_text[r["text"]].append(r)
    for row in read_csv(path):
        text, translation = row["original"], row["translation"]
        methods = {m.strip() for m in (row.get("methods") or "").split(";") if m.strip()}
        cands = [r for r in by_text.get(text, []) if not methods or r["method"] in methods]
        if not cands or (len(cands) > 1 and not methods):
            stats["extras_unresolved"] += 1
            unresolved.append({"source": "extra", "text": text,
                               "reason": f"matches={len(cands)}", "translation": translation})
            continue
        for ref in cands:
            if plan.get(ref["operand_offset"], (None, None))[1] not in (None, translation):
                stats["extras_conflict"] += 1
                continue
            plan[ref["operand_offset"]] = (int(ref["token"], 16), translation)
            stats["mapped_extra"] += 1
    return plan


def encode_user_string(text):
    """ECMA-335 #US record: compressed length, UTF-16LE bytes, terminator byte."""
    raw = text.encode("utf-16-le")
    special_low_bytes = {*range(1, 9), *range(14, 32), 0x27, 0x2D, 0x7F}
    marker = any(raw[1::2]) or any(byte in special_low_bytes for byte in raw[::2])
    size = len(raw) + 1
    if size < 0x80:
        prefix = bytes([size])
    elif size < 0x4000:
        prefix = struct.pack(">H", size | 0x8000)
    else:
        prefix = struct.pack(">I", size | 0xC0000000)
    return prefix + raw + bytes([marker])


def align(value, alignment):
    return (value + alignment - 1) // alignment * alignment


def relocate_metadata(source, plan):
    """Copy the metadata blob, append the rebuilt #US heap, map it as a new section."""
    image = bytearray(source["data"])
    opt, dd, cli, coff = (source[key] for key in ("opt", "dd", "cli", "coff"))
    u32 = source["u32"]
    if u32(dd + 32) or u32(cli + 32) or u32(cli + 64) or u32(cli + 16) != 1:
        raise ValueError("Not an unsigned IL-only assembly; refusing to touch it")

    file_alignment, section_alignment = u32(opt + 36), u32(opt + 32)
    sections = source["sections"]
    header = source["sec_off"] + source["num_sections"] * 40
    if len(image) != max(raw + size for _, _, _, raw, size in sections):
        raise ValueError("Unexpected data after the last PE section")

    md, md_size, us_offset, us_size = (source[key] for key in
                                       ("md", "md_size", "us_off", "us_size"))
    metadata = bytearray(image[md:md + md_size])
    strings = bytearray(image[us_offset:us_offset + us_size])
    translations = {}
    for offset, (token, translation) in sorted(plan.items()):
        if image[offset - 1] != 0x72 or u32(offset) != token:
            raise ValueError(f"Instruction at {offset} is not the expected ldstr")
        if translation not in translations:
            if len(strings) > 0xFFFFFF:
                raise ValueError("User-string heap exceeds token address space")
            translations[translation] = USER_STRING | len(strings)
            strings.extend(encode_user_string(translation))
        struct.pack_into("<I", image, offset, translations[translation])

    stream_header = 16 + u32(md + 12)
    stream_count, = struct.unpack_from("<H", metadata, stream_header + 2)
    stream_header += 4
    for _ in range(stream_count):
        name_end = metadata.index(0, stream_header + 8)
        if metadata[stream_header + 8:name_end] == b"#US":
            strings_offset = align(len(metadata), 4)
            struct.pack_into("<II", metadata, stream_header, strings_offset,
                             align(len(strings), 4))
            metadata.extend(b"\0" * (strings_offset - len(metadata)))
            metadata.extend(strings)
            metadata.extend(b"\0" * (align(len(metadata), 4) - len(metadata)))
            break
        stream_header = align(name_end + 1, 4)
    else:
        raise ValueError("Missing #US stream")

    raw_offset = align(len(image), file_alignment)
    raw_size = align(len(metadata), file_alignment)
    virtual_end = max(va + max(vsize, size) for _, va, vsize, _, size in sections)
    if header + 40 <= min(section[3] for section in sections):
        rva = align(virtual_end, section_alignment)
        struct.pack_into("<8sIIIIIIHHI", image, header, b".hfzh", len(metadata), rva,
                         raw_size, raw_offset, 0, 0, 0, 0, 0x40000040)
        struct.pack_into("<H", image, coff + 2, source["num_sections"] + 1)
    else:
        # SteamDownload.dll has no spare section header: its .reloc is last and
        # keeps a readable flag, so the metadata goes inside it instead.
        name, va, vsize, raw, size = sections[-1]
        header -= 40
        if (name != ".reloc" or vsize > size or va + size != virtual_end
                or raw + size != raw_offset or u32(header + 36) != 0x42000040):
            raise ValueError("No room for the metadata in this PE layout")
        rva = va + size
        struct.pack_into("<I", image, header + 8, size + len(metadata))
        struct.pack_into("<I", image, header + 16, size + raw_size)
        struct.pack_into("<I", image, header + 36, 0x40000040)
    struct.pack_into("<I", image, opt + 8, u32(opt + 8) + raw_size)
    struct.pack_into("<I", image, opt + 56, align(rva + len(metadata), section_alignment))
    struct.pack_into("<I", image, opt + 64, 0)
    struct.pack_into("<II", image, cli + 8, rva, len(metadata))
    image.extend(b"\0" * (raw_offset - len(image)))
    image.extend(metadata)
    image.extend(b"\0" * (raw_size - len(metadata)))
    return image


def verify(base, built, plan):
    """Every ldstr must read back as either its old text or the approved one."""
    if base["assembly_info"] != built["assembly_info"]:
        raise ValueError("Assembly identity changed")
    before = {r["operand_offset"]: r for r in base["ldstr"]}
    after = {r["operand_offset"]: r for r in built["ldstr"]}
    if before.keys() != after.keys():
        raise ValueError("IL string instruction locations changed")
    for offset, ref in before.items():
        expected = plan[offset][1] if offset in plan else ref["text"]
        if after[offset]["text"] != expected:
            raise ValueError(f"Unexpected text at IL operand {offset}: "
                             f"{after[offset]['text']!r} != {expected!r}")
    return len(before)


def write_dll(base, plan, destination, reader):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_name(destination.name + ".building")
    pending.write_bytes(relocate_metadata(base, plan))
    try:
        built = read_assembly(pending, reader)
        checked = verify(base, built, plan)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)
    return hashlib.sha256(built["data"]).hexdigest(), checked


def approved_rows(project):
    rows = read_csv(project / "zh-cn-master.csv")
    return [r for r in rows if r["status"] in {"已译", "锁定"}]


def callpoint_rows(path):
    return [{"item_id": "cp:" + r["method_il"], "token": r["token"], "locator": r["method_il"],
             "original": r["original"], "translation": r["callpoint_translation"]}
            for r in read_csv(path)]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input-dir", required=True,
                    help="0.4.0 launcher directory holding the untouched 0.4.0 assemblies")
    ap.add_argument("--target-dir", required=True,
                    help="0.5.0 launcher directory holding untouched 0.5.0 assemblies")
    ap.add_argument("--project", default=str(ROOT / "launcher-0.4.0-beta-zhcn"),
                    help="project directory with the 0.4.0 tables")
    ap.add_argument("--reader", default=str(WORK / "pe_meta.py"),
                    help="path to work/pe_meta.py")
    ap.add_argument("--extras", default=str(ROOT / "launcher-0.5.0-beta-zhcn" / "extra-translations.csv"),
                    help="hand-written additions for strings new in the target version")
    ap.add_argument("--out", default=str(ROOT / "build" / "0.5.0"),
                    help="output directory")
    args = ap.parse_args()

    input_dir, target_dir = Path(args.input_dir), Path(args.target_dir)
    project, out, reader = Path(args.project), Path(args.out), Path(args.reader)
    out.mkdir(parents=True, exist_ok=True)

    src = read_assembly(input_dir / "HellForge.Launcher.dll", reader)
    tgt = read_assembly(target_dir / "HellForge.Launcher.dll", reader)
    aligned = align_by_method(src, tgt)
    stats, unresolved = defaultdict(int), []

    plan = build_plan(src, tgt, approved_rows(project), aligned, stats, unresolved, "master")
    scoped = callpoint_rows(project / "modules" / "sync-callpoints.csv")
    scoped_plan = build_plan(src, tgt, scoped, aligned, stats, unresolved, "scoped")
    overrides = len(set(plan) & set(scoped_plan))
    plan.update(scoped_plan)
    apply_extras(tgt, Path(args.extras), plan, stats, unresolved)

    launcher_sha, checked = write_dll(tgt, plan, out / "HellForge.Launcher.dll", reader)

    steam_src = read_assembly(input_dir / "HellForge.SteamDownload.dll", reader)
    steam_tgt = read_assembly(target_dir / "HellForge.SteamDownload.dll", reader)
    steam_plan = build_plan(steam_src, steam_tgt, callpoint_rows(project / "steam-download-callpoints.csv"),
                            align_by_method(steam_src, steam_tgt), stats, unresolved, "steam")
    steam_sha, steam_checked = write_dll(steam_tgt, steam_plan, out / "HellForge.SteamDownload.dll", reader)

    report = {
        "target_launcher_sha256": hashlib.sha256(tgt["data"]).hexdigest(),
        "patched_launcher_sha256": launcher_sha,
        "target_steam_sha256": hashlib.sha256(steam_tgt["data"]).hexdigest(),
        "patched_steam_sha256": steam_sha,
        "launcher_callpoints": len(plan),
        "steam_callpoints": len(steam_plan),
        "scoped_overrides": overrides,
        "ldstr_verified": checked,
        "steam_ldstr_verified": steam_checked,
        "stats": dict(sorted(stats.items())),
        "unresolved": unresolved,
    }
    (out / "build-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
    print(f"launcher: {len(plan)} call points, {checked} ldstr checked")
    print(f"steam:    {len(steam_plan)} call points, {steam_checked} ldstr checked")
    print(f"unresolved rows: {len(unresolved)} (see build-report.json)")


if __name__ == "__main__":
    sys.exit(main())
