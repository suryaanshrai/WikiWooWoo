"""Shared helpers for the WikiWooWoo eval harness (M7)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = REPO_ROOT / "evals"
CASES_DIR = EVALS_DIR / "cases"
CASSETTES_DIR = EVALS_DIR / "cassettes"
REPORTS_DIR = EVALS_DIR / "reports"
LABELS_DIR = EVALS_DIR / "labels"
RUBRIC_PATH = EVALS_DIR / "rubric.md"
DEFAULT_BASELINE_POINTER = REPORTS_DIR / "latest_baseline.txt"


@dataclass(frozen=True)
class EvalDataset:
    """Loaded eval dataset with version, defaults, and resolved cases."""

    version: str
    defaults: dict[str, Any]
    cases: list[dict[str, Any]]
    source_files: list[str]


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def load_rubric_version(path: Path = RUBRIC_PATH) -> str:
    if not path.exists():
        return "unknown"
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("rubric_version:"):
            return stripped.split(":", 1)[1].strip()
    return "unknown"


def load_rubric_prompt(path: Path = RUBRIC_PATH) -> str:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if lines and lines[0].strip().startswith("rubric_version:"):
        return "\n".join(lines[1:]).lstrip()
    return text


def get_git_sha() -> str:
    """Return short git SHA if available without failing in non-git environments."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def load_dataset(cases_dir: Path = CASES_DIR) -> EvalDataset:
    """Load and merge defaults for all ``*.yaml`` files in ``cases_dir``."""
    files = sorted(cases_dir.glob("*.yaml"))
    if not files:
        msg = f"No eval case YAML files found in {cases_dir}"
        raise FileNotFoundError(msg)

    version = "0.0.0"
    defaults: dict[str, Any] = {}
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for file_path in files:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            msg = f"Invalid eval YAML root in {file_path}"
            raise ValueError(msg)
        if "version" in raw:
            version = str(raw["version"])
        file_defaults = raw.get("defaults") or {}
        if not isinstance(file_defaults, dict):
            msg = f"Invalid defaults block in {file_path}"
            raise ValueError(msg)
        defaults = {**defaults, **file_defaults}
        raw_cases = raw.get("cases") or []
        if not isinstance(raw_cases, list):
            msg = f"Invalid cases list in {file_path}"
            raise ValueError(msg)
        for item in raw_cases:
            if not isinstance(item, dict) or "id" not in item:
                msg = f"Invalid case entry in {file_path}"
                raise ValueError(msg)
            cid = str(item["id"])
            if cid in seen_ids:
                msg = f"Duplicate eval case id: {cid}"
                raise ValueError(msg)
            seen_ids.add(cid)
            merged: dict[str, Any] = {}
            for k, v in file_defaults.items():
                if isinstance(v, list):
                    merged[k] = list(v)
                elif isinstance(v, dict):
                    merged[k] = dict(v)
                else:
                    merged[k] = v
            merged.update(item)
            merged["id"] = cid
            merged["suites"] = [str(s) for s in merged.get("suites") or []]
            merged["modes"] = [str(m) for m in merged.get("modes") or ["fast", "detailed"]]
            cases.append(merged)

    return EvalDataset(
        version=version,
        defaults=defaults,
        cases=cases,
        source_files=[str(p.relative_to(REPO_ROOT)) for p in files],
    )


def json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, bytes):
        return obj.hex()
    return str(obj)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, sort_keys=False, default=json_default) + "\n",
        encoding="utf-8",
    )


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, default=json_default) for row in rows]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def stable_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, default=json_default)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def make_bundle_key(case_id: str, mode: str, preset: str, repeat_idx: int) -> str:
    """Unique per run. The preset is hashed so judges stay blind to it."""
    return f"{case_id}__{mode}__{repeat_idx}__{stable_hash(preset)[:6]}"


def run_artifact_dir(
    report_dir: Path, case_id: str, mode: str, preset: str, repeat_idx: int
) -> Path:
    return report_dir / "runs" / case_id / mode / preset / str(repeat_idx)
