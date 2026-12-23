# Copyright 2026 Alibaba Group Holding Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Compare upload content without returning file contents or metadata values."""
import re

from . import package


_MISSING = object()


def parts(files):
    raw = files["SKILL.md"]
    text = raw.decode("utf-8")
    match = re.match(r"\A---\r?\n.*?\r?\n---(?:\r?\n|$)", text, re.S)
    meta = package.metadata(raw)
    versions = {"version": meta.pop("version", _MISSING)}
    nested = meta.get("metadata")
    versions["metadata.version"] = nested.pop("version", _MISSING) if isinstance(nested, dict) else _MISSING
    if isinstance(nested, dict) and not nested:
        meta.pop("metadata")
    # Preserve meaningful indentation; only normalize line endings/boundary blank lines.
    body = text[match.end():].replace("\r\n", "\n").strip("\n")
    return meta, versions, body


def semantic(files):
    meta, _, body = parts(files)
    return {"files": package.hashes({k: v for k, v in files.items() if k != "SKILL.md"}),
            "metadata": meta, "body": body}


def compare_upload(local, remote, version):
    """Permit changed version fields only when they contain the exact checked version."""
    before, old_versions, old_body = parts(local)
    after, new_versions, new_body = parts(remote)
    normalized, unexpected = [], []
    for field in old_versions:
        old, new = old_versions[field], new_versions[field]
        if old == new:
            continue
        if isinstance(new, (str, int, float)) and str(new) == version:
            normalized.append(field)
        else:
            unexpected.append(field)
    metadata_fields = []
    for key in sorted(before.keys() | after.keys()):
        if before.get(key, _MISSING) == after.get(key, _MISSING):
            continue
        if key == "metadata" and isinstance(before.get(key), dict) and isinstance(after.get(key), dict):
            metadata_fields.extend("metadata." + child for child in sorted(before[key].keys() | after[key].keys())
                                   if before[key].get(child, _MISSING) != after[key].get(child, _MISSING))
        else:
            metadata_fields.append(key)
    changes = {"added": sorted(remote.keys() - local.keys()), "removed": sorted(local.keys() - remote.keys()),
               "modified": sorted(name for name in local.keys() & remote.keys()
                                  if name != "SKILL.md" and local[name] != remote[name])}
    body_changed = old_body != new_body
    if metadata_fields or unexpected or body_changed:
        changes["modified"].append("SKILL.md")
    # Counts remain exact even when an unusually large diff is abbreviated.
    return {"matches": not any(changes.values()), "version": version,
            "files": {key: [name[:240] for name in names[:20]] for key, names in changes.items()},
            "fileCounts": {key: len(names) for key, names in changes.items()},
            "bodyChanged": body_changed, "metadataFields": [key[:160] for key in metadata_fields[:20]],
            "metadataFieldCount": len(metadata_fields), "unexpectedVersionFields": unexpected,
            "normalizedVersionFields": normalized,
            "truncated": len(metadata_fields) > 20 or any(len(key) > 160 for key in metadata_fields) or any(len(v) > 20 or any(len(n) > 240 for n in v) for v in changes.values())}
