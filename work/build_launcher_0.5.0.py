"""Build the HellForge 0.5.0-beta zh-CN drag-and-drop package from original DLLs."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from build_launcher_preview import read_assembly, read_csv, translate_profile_descriptions
from scan_launcher_diff import MODULES, align_calls, call_site, compare, location, previous_translations, write_report

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "launcher-0.5.0-beta-zhcn"
DLL_PATHS = tuple(f"app/launcher/{module}.dll" for module in MODULES)
PROFILE_PATH = "app/profile-templates.json"
USER_STRING = 0x70000000
CECIL_SHA256 = "d2a23832aaa948ba9a01acc42b5726e34c5f995958f1b30d45c0e7c70b3a72d5"


def build_plan(old, new, translations, reviewed=(), extras=()):
    plan = {}
    matched = align_calls(old["ldstr"], new["ldstr"])
    old_locations = {location(ref): ref for ref in old["ldstr"]}
    new_locations = {location(ref): ref for ref in new["ldstr"]}
    for row in reviewed:
        previous = old_locations[row["old_location"]]
        current = new_locations[row["new_location"]]
        if (previous["text"] != row["original"] or current["text"] != row["original"]
                or previous["operand_offset"] not in translations or call_site(current) in matched):
            raise ValueError(f'Invalid reviewed move: {row["new_location"]}')
        matched[call_site(current)] = (previous, "same")
    by_operand = defaultdict(list)
    for ref in new["ldstr"]:
        by_operand[ref["operand_offset"]].append(ref)

    unresolved, overrides = [], []
    used_legacy = set()
    for offset, refs in by_operand.items():
        candidates = []
        for ref in refs:
            match = matched.get(call_site(ref))
            if match and match[1] == "same" and match[0]["operand_offset"] in translations:
                candidates.append(translations[match[0]["operand_offset"]][1])
        # A shared IL instruction can only be patched if all its callers agree.
        if len(candidates) == len(refs) and len(set(candidates)) == 1:
            plan[offset] = (int(refs[0]["token"], 16), candidates[0])
            used_legacy.update(matched[call_site(ref)][0]["operand_offset"] for ref in refs)

    explicit = {}
    for row in extras:
        methods = {method.strip() for method in row["methods"].split(";") if method.strip()}
        refs = [ref for ref in new["ldstr"] if ref["text"] == row["original"]
                and (not methods or ref["method"] in methods)]
        if not refs or (not methods and len(refs) != 1):
            raise ValueError(f'Unresolved explicit translation: {row["original"]!r} ({row["methods"]})')
        sites = {call_site(ref) for ref in refs}
        for ref in refs:
            offset = ref["operand_offset"]
            if any(call_site(shared) not in sites for shared in by_operand[offset]):
                raise ValueError(f'Explicit translation would also affect a different method: {location(ref)}')
            translation = row["translation"]
            if offset in explicit and explicit[offset] != translation:
                raise ValueError(f'Conflicting explicit translations: {location(ref)}')
            explicit[offset] = translation
            if offset in plan and plan[offset][1] != translation:
                overrides.append({"location": location(ref), "previous": plan[offset][1], "explicit": translation})
            if translation == ref["text"]:
                plan.pop(offset, None)
            else:
                plan[offset] = (int(ref["token"], 16), translation)

    for ref in old["ldstr"]:
        offset = ref["operand_offset"]
        if offset in translations and offset not in used_legacy:
            unresolved.append({"location": location(ref), "original": ref["text"], "translation": translations[offset][1]})
    return plan, unresolved, overrides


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
    before = {call_site(r): r for r in base["ldstr"]}
    after = {call_site(r): r for r in built["ldstr"]}
    if before.keys() != after.keys():
        raise ValueError("IL string instruction locations changed")
    for site, ref in before.items():
        offset = ref["operand_offset"]
        expected = plan[offset][1] if offset in plan else ref["text"]
        if after[site]["text"] != expected:
            raise ValueError(f"Unexpected text at IL operand {offset}: "
                             f"{after[offset]['text']!r} != {expected!r}")
    return len(before)


def write_dll(base, plan, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_name(destination.name + ".building")
    pending.write_bytes(relocate_metadata(base, plan))
    try:
        built = read_assembly(pending)
        checked = verify(base, built, plan)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)
    return hashlib.sha256(built["data"]).hexdigest(), checked


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def check_original(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Original SHA-256 mismatch: {path}")
    return data


def existing_strings(assembly):
    generated = {"HellForge.Launcher.ChinesePlanetLabels", "HellForge.Launcher.ChineseBundledModLabels"}
    return Counter((ref["type_path"], ref["method"], ref["text"]) for ref in assembly["ldstr"]
                   if ref["type_path"] not in generated)


def embedded_resources(assembly):
    base = assembly["rva2off"](assembly["u32"](assembly["cli"] + 24))
    return {entry["name"]: assembly["data"][base + entry["offset"] + 4:
            base + entry["offset"] + 4 + assembly["u32"](base + entry["offset"])]
            for entry in assembly["res"]}


def bundled_mod_labels(staging, app):
    rows = []
    for folder, labels in read_json(PROJECT / "bundled-mod-labels.json").items():
        mod = read_json(app / "bundled-mods" / folder / "hellforge-mod.json")
        if mod["id"] != labels["id"]:
            raise ValueError(f"Bundled mod ID changed: {folder}")
        for field in ("name", "description"):
            original, translated = labels[field]["original"], labels[field]["translation"]
            if mod[field] != original or any(char in original + translated for char in "\t\r\n"):
                raise ValueError(f"Bundled mod {field} changed: {folder}")
            rows.append(f"{mod['id']}\t{original}\t{translated}\n")
    path = staging / "bundled-mod-labels.tsv"
    path.write_text("".join(rows), encoding="utf-8")
    return path


def patch_display_labels(launcher, staging, cecil_package, app):
    labels = {}
    names = read_csv(PROJECT / "galactic-war-official-names.csv")
    descriptions = read_csv(PROJECT / "galactic-war-display.csv")
    entries = [(row["catalog_english"], row["official_zh_cn"]) for row in names]
    entries.extend((row["catalog_english"], row["display_zh_cn"]) for row in descriptions)
    for english, chinese in entries:
        if not chinese:
            continue
        if labels.setdefault(english, chinese) != chinese or any(char in english + chinese for char in "\t\r\n"):
            raise ValueError(f"Invalid or conflicting planet label: {english!r}")
    lookup = staging / "planet-labels.tsv"
    lookup.write_text("".join(f"{en}\t{zh}\n" for en, zh in sorted(labels.items())), encoding="utf-8")

    check_original(cecil_package, CECIL_SHA256)
    cecil = staging / "Mono.Cecil.dll"
    with ZipFile(cecil_package) as archive:
        cecil.write_bytes(archive.read("lib/net40/Mono.Cecil.dll"))
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    tool = staging / "PatchLauncherLabels.exe"
    config = staging / "PatchLauncherLabels.runtimeconfig.json"
    config.write_text(json_text({"runtimeOptions": {"tfm": "net10.0", "framework": {
        "name": "Microsoft.NETCore.App", "version": "10.0.0"}}}), encoding="utf-8")
    subprocess.run([str(compiler), "/nologo", "/optimize+", "/codepage:65001", f"/out:{tool}",
                    f"/reference:{cecil}", str(ROOT / "work" / "PatchLauncherLabels.cs")], check=True)
    pending = staging / "launcher-with-display-labels.dll"
    mods = bundled_mod_labels(staging, app)
    subprocess.run(["dotnet", "exec", "--runtimeconfig", str(config), str(tool), str(launcher),
                    str(pending), str(lookup), str(mods)], check=True)
    before, after = read_assembly(launcher), read_assembly(pending)
    if (before["assembly_info"] != after["assembly_info"] or existing_strings(before) != existing_strings(after)
            or embedded_resources(before) != embedded_resources(after)):
        raise ValueError("Display label pass changed existing launcher strings, identity, or embedded resources")
    pending.replace(launcher)
    return hashlib.sha256(launcher.read_bytes()).hexdigest()


def package(staging, out, manifest):
    files = manifest["files"]
    calls = []
    for relative, hashes in files.items():
        windows_path = relative.replace("/", "\\")
        calls.append(f'call :%~1 {windows_path} {hashes["original"]} {hashes["patched"]} || exit /b 1')

    templates = PROJECT / "installer" / "batch"
    name = f'HellForge-{manifest["version"]}-zhcn-{manifest["patch_commit"][:8]}.zip'
    pending = staging / name
    with ZipFile(pending, "w", compression=ZIP_DEFLATED) as archive:
        for script in ("install.bat", "uninstall.bat"):
            text = (templates / script).read_text(encoding="utf-8")
            if script == "install.bat":
                if text.count("@PATCH_FILES@") != 1:
                    raise ValueError("Missing or duplicate patch file placeholder in install.bat")
                text = text.replace("@PATCH_FILES@", "\n".join(calls))
            archive.writestr(script, text.replace("\n", "\r\n").encode("utf-8"))
        for relative in files:
            archive.write(staging / relative, f"payload/{relative}")
        archive.writestr("manifest.json", json_text(manifest))
    with ZipFile(pending) as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"Invalid ZIP member: {bad_member}")
    pending.replace(out / name)
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True, help="original 0.4 launcher DLL directory")
    parser.add_argument("--target-dir", type=Path, required=True, help="original 0.5 app/launcher directory")
    parser.add_argument("--project", type=Path, default=ROOT / "launcher-0.4.0-beta-zhcn")
    parser.add_argument("--out", type=Path, default=ROOT / "work" / "release-0.5.0-beta")
    parser.add_argument("--cecil-package", type=Path, default=ROOT / "work" / "mono.cecil.0.11.6.nupkg")
    args = parser.parse_args()

    out = args.out.resolve()
    if not out.is_relative_to(ROOT / "work"):
        parser.error("--out must be inside this repository's work directory")
    target = args.target_dir.resolve()
    inputs = args.input_dir.resolve()
    if (target.parent.name.lower(), target.name.lower()) != ("app", "launcher"):
        parser.error("--target-dir must be the original 0.5 app/launcher directory")
    if out.is_relative_to(target.parent) or out.is_relative_to(inputs):
        parser.error("--out must be separate from the original files")

    original_manifest = read_json(args.project / "installer" / "manifest.json")["files"]
    manifest = read_json(PROJECT / "installer" / "manifest.json")
    manifest["patch_commit"] = subprocess.check_output(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    for relative in DLL_PATHS:
        check_original(inputs / Path(relative).name, original_manifest[relative]["original"])
    target_root = target.parent.parent
    build = read_json(target_root / "app" / "app-build.json")
    if any(build[key] != manifest[key] for key in ("version", "commit")):
        raise ValueError("Unexpected target HellForge build")
    originals = {relative: check_original(target_root / relative, hashes["original"])
                 for relative, hashes in manifest["files"].items()}
    template_entries = read_json(args.project / "profile-template-descriptions.json")
    template_entries.update(read_json(PROJECT / "profile-template-descriptions.json"))
    profile_text = translate_profile_descriptions(originals[PROFILE_PATH], template_entries)
    extras = read_csv(PROJECT / "extra-translations.csv")
    reviewed = read_csv(PROJECT / "reviewed-callpoints.csv")

    rows = []
    report = {}
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as directory:
        staging = Path(directory)
        for module, relative in zip(MODULES, DLL_PATHS):
            old = read_assembly(inputs / f"{module}.dll")
            new = read_assembly(target_root / relative)
            translations = previous_translations(module, old, args.project)
            rows.extend(compare(module, old["ldstr"], new["ldstr"], translations))
            plan, unresolved, overrides = build_plan(
                old, new, translations,
                reviewed=reviewed if module == MODULES[0] else (),
                extras=extras if module == MODULES[0] else (),
            )
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            patched, verified = write_dll(new, plan, destination)
            if module == MODULES[0]:
                patched = patch_display_labels(destination, staging, args.cecil_package.resolve(), target_root / "app")
            manifest["files"][relative]["patched"] = patched
            report[module] = {"patched_operands": len(plan), "verified_call_sites": verified,
                              "unmapped_previous_translations": unresolved, "explicit_overrides": overrides}
            print(f"{module}: {len(plan)} operands patched, {verified} call sites verified, {len(unresolved)} old locations left for review")

        (staging / PROFILE_PATH).write_bytes(profile_text)
        manifest["files"][PROFILE_PATH]["patched"] = hashlib.sha256(profile_text).hexdigest()
        name = package(staging, out, manifest)

    write_report(out / "translation-diff.csv", rows)
    (out / "build-report.json").write_text(json_text(report), encoding="utf-8")
    print(out / name)


if __name__ == "__main__":
    main()
