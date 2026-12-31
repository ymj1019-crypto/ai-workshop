#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kis-intraday-breakout 오프라인 DRY_RUN 재검증 스크립트 (표준 라이브러리 전용).

네트워크 호출, 실주문 경로, KIS 실시간 조회 명령은 포함하지 않는다.
doctor 와 리허설은 임시 폴더의 설정 사본으로 실행해 원본 state/·logs/ 를 건드리지 않는다.

실행:
    python kis-intraday-breakout/tools/dry_run_recheck.py

종료코드:
    0  모든 점검 통과
    1  1개 이상 점검 실패 또는 예외 발생
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

TRACK_DIR = Path(__file__).resolve().parent.parent
RUNNER_PATH = TRACK_DIR / "runner.py"
CONFIG_EXAMPLE_PATH = TRACK_DIR / "config.example.json"
ENV_EXAMPLE_PATH = TRACK_DIR / "env.example"
GUARD_PATH = TRACK_DIR / "intraday" / "guard.py"
TESTS_DIR = TRACK_DIR / "tests"
RUNTIME_DIRS = (TRACK_DIR / "state", TRACK_DIR / "logs")

MAX_TEST_WORKERS = 4
DOCTOR_TIMEOUT_S = 20.0
TEST_FILE_TIMEOUT_S = 90.0
REHEARSAL_SIM_TIMEOUT_S = 30.0
REHEARSAL_NAVER_TIMEOUT_S = 35.0
TAIL_MAX_LINES = 25
TAIL_MAX_CHARS = 2000

# 설정을 덮어쓰는 환경변수 — 남겨 두면 임시 설정 사본 대신 스윙 트랙의 실제 state/ 를 가리킬 수 있다.
STRIP_ENV_PREFIXES = ("KIS_", "INTRADAY_")
STRIP_ENV_NAMES = ("MAX_PER_SYMBOL_KRW", "MAX_TOTAL_KRW")

RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\s+", re.MULTILINE)
SKIP_RE = re.compile(r"\bskipped=(\d+)")
FAIL_RE = re.compile(r"^(FAIL|ERROR):\s+(.+?)\s*$", re.MULTILINE)


@dataclass
class CheckResult:
    label: str
    passed: bool
    summary: str
    elapsed_s: float = 0.0
    details: list[str] = field(default_factory=list)
    tail: str = ""


def _to_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _tail_text(text: str, *, max_lines: int = TAIL_MAX_LINES, max_chars: int = TAIL_MAX_CHARS) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    lines = stripped.splitlines()
    picked = lines[-max_lines:]
    out = "\n".join(picked)
    if len(out) > max_chars:
        out = out[-max_chars:]
    return out


def _combine_output(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
    parts = [p for p in (_to_text(stdout).strip(), _to_text(stderr).strip()) if p]
    return "\n".join(parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_integrity_targets() -> tuple[dict[str, str], list[str]]:
    """config*.json, env.example, intraday/guard.py 의 SHA-256 스냅샷을 찍는다."""
    targets: dict[str, Path] = {}
    for path in sorted(TRACK_DIR.glob("config*.json")):
        if path.is_file():
            targets[path.relative_to(TRACK_DIR).as_posix()] = path
    for path in (ENV_EXAMPLE_PATH, GUARD_PATH):
        targets[path.relative_to(TRACK_DIR).as_posix()] = path

    hashes: dict[str, str] = {}
    errors: list[str] = []
    for rel in sorted(targets):
        path = targets[rel]
        if not path.is_file():
            errors.append(f"파일 없음: {rel}")
            continue
        try:
            hashes[rel] = _sha256_file(path)
        except OSError as exc:
            errors.append(f"해시 계산 실패: {rel} ({exc})")
    return hashes, errors


def _snapshot_runtime_dirs() -> dict[str, tuple[int, int]]:
    """원본 state/·logs/ 의 파일별 (크기, 수정 시각). 내용은 읽지 않는다."""
    snapshot: dict[str, tuple[int, int]] = {}
    for base in RUNTIME_DIRS:
        for path in base.rglob("*"):
            if path.is_file():
                stat = path.stat()
                snapshot[path.relative_to(TRACK_DIR).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return snapshot


def _build_child_env(base_env: Mapping[str, str] | None = None) -> tuple[dict[str, str], int]:
    """안전한 자식 프로세스 환경 사본을 만든다(KIS_*·INTRADAY_*·한도 변수 제거 + 섀도 강제)."""
    source = os.environ if base_env is None else base_env
    env: dict[str, str] = {}
    removed_env = 0
    for key, value in source.items():
        if key.upper().startswith(STRIP_ENV_PREFIXES) or key.upper() in STRIP_ENV_NAMES:
            removed_env += 1
            continue
        env[key] = value
    env["DRY_RUN"] = "true"
    env["ALLOW_LIVE"] = "false"
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env, removed_env


def _check_parent_env() -> CheckResult:
    """부모 환경에 DRY_RUN/ALLOW_LIVE 가 이미 있으면 덮어 숨기지 않고 검사한다."""
    t0 = time.monotonic()
    issues: list[str] = []
    notes: list[str] = []

    dry_run = os.environ.get("DRY_RUN")
    if dry_run is None:
        notes.append("DRY_RUN 미설정(통과)")
    elif dry_run.strip().lower() == "true":
        notes.append("DRY_RUN=true 확인")
    else:
        issues.append(f"부모 환경 DRY_RUN={dry_run!r} (기대: 'true' 또는 미설정)")

    allow_live = os.environ.get("ALLOW_LIVE")
    if allow_live is None:
        notes.append("ALLOW_LIVE 미설정(통과)")
    elif allow_live.strip().lower() == "false":
        notes.append("ALLOW_LIVE=false 확인")
    else:
        issues.append(f"부모 환경 ALLOW_LIVE={allow_live!r} (기대: 'false' 또는 미설정)")

    elapsed = time.monotonic() - t0
    if issues:
        return CheckResult(
            label="부모 환경변수(DRY_RUN/ALLOW_LIVE)",
            passed=False,
            summary="비정상 값이 설정되어 있음 (자식 실행에는 안전 사본 사용)",
            elapsed_s=elapsed,
            details=issues + notes,
        )
    return CheckResult(
        label="부모 환경변수(DRY_RUN/ALLOW_LIVE)",
        passed=True,
        summary=" / ".join(notes),
        elapsed_s=elapsed,
    )


def _check_env_example() -> CheckResult:
    """(a) env.example 의 DRY_RUN=true, ALLOW_LIVE=false 를 확인한다."""
    t0 = time.monotonic()
    try:
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return CheckResult(
            label="(a) env.example 기본 잠금",
            passed=False,
            summary=f"파일 읽기 실패: {exc}",
            elapsed_s=time.monotonic() - t0,
        )

    found: dict[str, list[str]] = {"DRY_RUN": [], "ALLOW_LIVE": []}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key in found:
            found[key].append(value.strip())

    issues: list[str] = []
    if len(found["DRY_RUN"]) != 1 or found["DRY_RUN"][0].lower() != "true":
        issues.append(f"DRY_RUN={found['DRY_RUN']!r} (기대: ['true'])")
    if len(found["ALLOW_LIVE"]) != 1 or found["ALLOW_LIVE"][0].lower() != "false":
        issues.append(f"ALLOW_LIVE={found['ALLOW_LIVE']!r} (기대: ['false'])")

    elapsed = time.monotonic() - t0
    if issues:
        return CheckResult(
            label="(a) env.example 기본 잠금",
            passed=False,
            summary="기대값과 다름",
            elapsed_s=elapsed,
            details=issues,
        )
    return CheckResult(
        label="(a) env.example 기본 잠금",
        passed=True,
        summary="DRY_RUN=true, ALLOW_LIVE=false 확인",
        elapsed_s=elapsed,
    )


def _abs_from_track(raw_path: str) -> str:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return str(candidate)
    return str((TRACK_DIR / candidate).resolve())


def _create_temp_config(tmp_root: Path) -> Path:
    """config.example.json 사본을 임시 폴더에 만든다.

    - state_dir, log_dir, shared_lock_dir, universe.scanner.cache_dir, api.cooldown_file
      은 모두 임시 폴더로 돌린다(원본 state/, logs/ 쓰기 방지).
    - sample_dir, swing_state_dir 은 config.py 가 설정 파일 부모 폴더 기준으로 상대경로를
      해석하므로 트랙 폴더 기준 절대경로로 바꿔 경로가 깨지지 않게 한다.
    """
    raw = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("config.example.json 최상위가 JSON 객체가 아닙니다.")

    tmp_state = tmp_root / "state"
    tmp_logs = tmp_root / "logs"
    tmp_scanner_cache = tmp_state / "scanner"
    tmp_cooldown = tmp_scanner_cache / "cooldown.json"
    tmp_state.mkdir(parents=True, exist_ok=True)
    tmp_logs.mkdir(parents=True, exist_ok=True)
    tmp_scanner_cache.mkdir(parents=True, exist_ok=True)

    raw["state_dir"] = str(tmp_state)
    raw["log_dir"] = str(tmp_logs)
    raw["shared_lock_dir"] = str(tmp_state)
    raw["sample_dir"] = _abs_from_track(str(raw.get("sample_dir", "sample")))
    raw["swing_state_dir"] = _abs_from_track(
        str(raw.get("swing_state_dir", "../kis-protina-curiox/state"))
    )

    universe = raw.get("universe")
    if isinstance(universe, dict):
        scanner = universe.get("scanner")
        if isinstance(scanner, dict):
            scanner["cache_dir"] = str(tmp_scanner_cache)

    api = raw.get("api")
    if isinstance(api, dict):
        api["cooldown_file"] = str(tmp_cooldown)

    cfg_path = tmp_root / "config.recheck.json"
    cfg_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg_path


def _run_subprocess(
    cmd: list[str],
    *,
    env: dict[str, str],
    timeout_s: float,
    cwd: Path = TRACK_DIR,
) -> tuple[int | None, str, str | None, float]:
    """(종료코드 또는 None, 합친 출력, 오류 설명 또는 None, 소요시간) 반환."""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        return proc.returncode, _combine_output(proc.stdout, proc.stderr), None, time.monotonic() - t0
    except subprocess.TimeoutExpired as exc:
        output = _combine_output(exc.stdout, exc.stderr)
        return None, output, f"시간 초과({timeout_s:g}초)", time.monotonic() - t0
    except Exception as exc:
        return None, "", f"실행 예외: {type(exc).__name__}: {exc}", time.monotonic() - t0


def _check_runner_exit(
    label: str,
    args: list[str],
    *,
    expected_code: int,
    cfg_path: Path,
    base_env: dict[str, str],
    env_overrides: dict[str, str] | None = None,
    timeout_s: float,
    expected_block: str | None = None,
) -> CheckResult:
    """종료코드를 확인한다. `expected_block` 이 있으면 `[차단]` 줄에 그 사유가 있는지도 본다."""
    env = dict(base_env)
    if env_overrides:
        env.update(env_overrides)
    cmd = [sys.executable, str(RUNNER_PATH), "--config", str(cfg_path), *args]
    code, output, err, elapsed = _run_subprocess(cmd, env=env, timeout_s=timeout_s)
    if err is not None:
        return CheckResult(
            label=label,
            passed=False,
            summary=err,
            elapsed_s=elapsed,
            tail=_tail_text(output),
        )
    blocked_as_expected = expected_block is None or any(
        "[차단]" in line and expected_block in line for line in output.splitlines())
    if code == expected_code and not blocked_as_expected:
        return CheckResult(
            label=label,
            passed=False,
            summary=f"종료코드 {code} 는 맞지만 차단 사유 '{expected_block}' 문구가 없음",
            elapsed_s=elapsed,
            tail=_tail_text(output),
        )
    if code == expected_code:
        return CheckResult(
            label=label,
            passed=True,
            summary=f"종료코드 {code} (기대 {expected_code})"
                    + (f" · 차단 사유 '{expected_block}' 확인" if expected_block else ""),
            elapsed_s=elapsed,
        )
    return CheckResult(
        label=label,
        passed=False,
        summary=f"종료코드 {code} (기대 {expected_code})",
        elapsed_s=elapsed,
        tail=_tail_text(output),
    )


def _run_one_test_file(test_file: Path, base_env: dict[str, str]) -> dict:
    env = dict(base_env)
    prev_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(TRACK_DIR) if not prev_py else f"{TRACK_DIR}{os.pathsep}{prev_py}"

    cmd = [
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        str(TESTS_DIR),
        "-p",
        test_file.name,
    ]
    code, output, err, elapsed = _run_subprocess(cmd, env=env, timeout_s=TEST_FILE_TIMEOUT_S)
    ran_matches = RAN_RE.findall(output)
    ran_count = int(ran_matches[-1]) if ran_matches else 0
    skip_matches = SKIP_RE.findall(output)
    skipped_count = int(skip_matches[-1]) if skip_matches else 0
    failed_names = [f"{kind}: {name}" for kind, name in FAIL_RE.findall(output)]

    passed = err is None and code == 0 and ran_count > skipped_count
    reason = ""
    if err is not None:
        reason = err
    elif code != 0:
        reason = f"종료코드 {code}"
    elif ran_count <= skipped_count:
        reason = f"실제로 실행된 테스트 0개(건너뜀 {skipped_count}개)"

    return {
        "file": test_file.name,
        "passed": passed,
        "code": code,
        "ran": ran_count,
        "skipped": skipped_count,
        "failed_names": failed_names,
        "reason": reason,
        "elapsed_s": elapsed,
        "tail": "" if passed else _tail_text(output),
    }


def _check_unit_tests(base_env: dict[str, str]) -> CheckResult:
    """(d) tests/test_*.py 전체를 파일 단위로 최대 4개 병렬 실행한다."""
    t0 = time.monotonic()
    test_files = sorted(p for p in TESTS_DIR.glob("test_*.py") if p.is_file())
    if not test_files:
        return CheckResult(
            label="(d) 단위 테스트(병렬)",
            passed=False,
            summary=f"테스트 파일 없음: {TESTS_DIR}",
            elapsed_s=time.monotonic() - t0,
        )

    workers = min(MAX_TEST_WORKERS, len(test_files))
    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_run_one_test_file, tf, base_env): tf for tf in test_files}
        for future in concurrent.futures.as_completed(futures):
            tf = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:
                results.append({
                    "file": tf.name,
                    "passed": False,
                    "code": None,
                    "ran": 0,
                    "skipped": 0,
                    "failed_names": [],
                    "reason": f"실행 예외: {type(exc).__name__}: {exc}",
                    "elapsed_s": 0.0,
                    "tail": "",
                })

    results.sort(key=lambda item: item["file"])
    passed_files = sum(1 for item in results if item["passed"])
    total_files = len(results)
    total_ran = sum(item["ran"] for item in results)
    total_skipped = sum(item["skipped"] for item in results)
    failed_items = [item for item in results if not item["passed"]]

    details: list[str] = []
    tail_blocks: list[str] = []
    for item in failed_items:
        line = f"FAIL {item['file']}: {item['reason']} (실행 {item['ran']}개, {item['elapsed_s']:.1f}s)"
        details.append(line)
        for name in item["failed_names"]:
            details.append(f"  - {name}")
        if item["tail"]:
            tail_blocks.append(f"--- {item['file']} 출력 끝부분 ---\n{item['tail']}")

    elapsed = time.monotonic() - t0
    summary = (
        f"파일 {passed_files}/{total_files} 통과, 총 테스트 {total_ran}개 중 건너뜀 {total_skipped}개 "
        f"(병렬 {workers}개)"
    )
    if not failed_items:
        return CheckResult(
            label="(d) 단위 테스트(병렬)",
            passed=True,
            summary=summary,
            elapsed_s=elapsed,
        )
    return CheckResult(
        label="(d) 단위 테스트(병렬)",
        passed=False,
        summary=f"{summary}, 실패 파일 {len(failed_items)}개",
        elapsed_s=elapsed,
        details=details,
        tail="\n\n".join(tail_blocks),
    )


def _check_integrity(
    before_hashes: dict[str, str],
    before_errors: list[str],
) -> CheckResult:
    """(f) 점검 전후 config*.json, env.example, intraday/guard.py SHA-256 비교."""
    t0 = time.monotonic()
    after_hashes, after_errors = _snapshot_integrity_targets()
    issues: list[str] = []
    for err in before_errors:
        issues.append(f"[점검 전] {err}")
    for err in after_errors:
        issues.append(f"[점검 후] {err}")

    before_keys = set(before_hashes)
    after_keys = set(after_hashes)
    for rel in sorted(before_keys - after_keys):
        issues.append(f"파일 사라짐: {rel}")
    for rel in sorted(after_keys - before_keys):
        issues.append(f"파일 추가됨: {rel}")
    for rel in sorted(before_keys & after_keys):
        if before_hashes[rel] != after_hashes[rel]:
            issues.append(
                f"해시 변경: {rel} ({before_hashes[rel][:12]}... -> {after_hashes[rel][:12]}...)"
            )

    elapsed = time.monotonic() - t0
    if issues:
        return CheckResult(
            label="(f) 파일 무결성(SHA-256)",
            passed=False,
            summary=f"변경 또는 오류 {len(issues)}건",
            elapsed_s=elapsed,
            details=issues,
        )
    return CheckResult(
        label="(f) 파일 무결성(SHA-256)",
        passed=True,
        summary=f"대상 {len(after_hashes)}개 파일 전후 동일",
        elapsed_s=elapsed,
    )


def _check_runtime_dirs(before: dict[str, tuple[int, int]]) -> CheckResult:
    """(g) 점검 전후 원본 state/·logs/ 의 파일 목록·크기·수정 시각 비교."""
    t0 = time.monotonic()
    after = _snapshot_runtime_dirs()
    issues = [f"파일 사라짐: {rel}" for rel in sorted(set(before) - set(after))]
    issues += [f"파일 추가됨: {rel}" for rel in sorted(set(after) - set(before))]
    issues += [f"파일 변경됨: {rel}" for rel in sorted(set(before) & set(after))
               if before[rel] != after[rel]]
    return CheckResult(
        label="(g) 원본 state/·logs/ 무변경",
        passed=not issues,
        summary=(f"변경 {len(issues)}건 (다른 watch/scan 이 함께 돌고 있었는지 먼저 확인)" if issues
                 else f"대상 {len(after)}개 파일 전후 동일"),
        elapsed_s=time.monotonic() - t0,
        details=issues,
    )


def _print_result(result: CheckResult) -> None:
    status = "PASS" if result.passed else "FAIL"
    print(f"[{status}] {result.label} - {result.summary} ({result.elapsed_s:.2f}s)")
    for detail in result.details:
        print(f"       {detail}")
    if not result.passed and result.tail:
        print("       [원문 출력 마지막 부분]")
        for line in result.tail.splitlines():
            print(f"       | {line}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass

    total_t0 = time.monotonic()
    print("=== kis-intraday-breakout DRY_RUN 오프라인 재검증 ===")
    print(f"Python: {sys.version.splitlines()[0]}")
    print(f"트랙 폴더: {TRACK_DIR}")

    before_hashes, before_errors = _snapshot_integrity_targets()
    before_runtime = _snapshot_runtime_dirs()
    child_env, removed_env = _build_child_env()
    print(
        f"자식 환경 사본: DRY_RUN=true, ALLOW_LIVE=false, PYTHONUTF8=1, "
        f"PYTHONDONTWRITEBYTECODE=1 (KIS_*·INTRADAY_*·한도 변수 {removed_env}개 제거)"
    )
    print()

    results: list[CheckResult] = []
    # 부모 환경변수 검사 (덮어 숨기지 않고 보고)
    r_parent = _check_parent_env()
    results.append(r_parent)
    _print_result(r_parent)

    # (a) env.example
    r_env = _check_env_example()
    results.append(r_env)
    _print_result(r_env)

    # 임시 설정 사본을 만들어 (b), (c), (e) 실행
    tmp_root = Path(tempfile.mkdtemp(prefix="kis-dry-run-recheck-"))
    cleanup_error: str | None = None
    try:
        try:
            cfg_path = _create_temp_config(tmp_root)
        except Exception as exc:
            cfg_err = CheckResult(
                label="임시 설정 사본 생성",
                passed=False,
                summary=f"생성 실패: {type(exc).__name__}: {exc}",
            )
            results.append(cfg_err)
            _print_result(cfg_err)
            cfg_path = None

        if cfg_path is not None:
            # (b) doctor
            r_doc = _check_runner_exit(
                "(b) runner.py doctor",
                ["doctor"],
                expected_code=0,
                cfg_path=cfg_path,
                base_env=child_env,
                timeout_s=DOCTOR_TIMEOUT_S,
            )
            results.append(r_doc)
            _print_result(r_doc)

            # (c) 실주문 요청 차단 (전역 옵션 --live 는 서브커맨드 앞)
            blocked_cases = [
                ("(c-1) --live doctor", ["--live", "doctor"], None, "--live"),
                ("(c-2) DRY_RUN=false doctor", ["doctor"], {"DRY_RUN": "false"}, "DRY_RUN=false"),
                ("(c-3) ALLOW_LIVE=true doctor", ["doctor"], {"ALLOW_LIVE": "true"},
                 "ALLOW_LIVE=true"),
            ]
            for label, args, overrides, expected_block in blocked_cases:
                res = _check_runner_exit(
                    label,
                    args,
                    expected_code=9,
                    cfg_path=cfg_path,
                    base_env=child_env,
                    env_overrides=overrides,
                    timeout_s=DOCTOR_TIMEOUT_S,
                    expected_block=expected_block,
                )
                results.append(res)
                _print_result(res)

        # (d) 단위 테스트 병렬 실행
        r_tests = _check_unit_tests(child_env)
        results.append(r_tests)
        _print_result(r_tests)

        if cfg_path is not None:
            # (e) 리허설
            rehearsal_cases = [
                ("(e-1) rehearsal --simulated", ["rehearsal", "--simulated"], REHEARSAL_SIM_TIMEOUT_S),
                ("(e-2) rehearsal (기본)", ["rehearsal"], REHEARSAL_NAVER_TIMEOUT_S),
            ]
            for label, args, timeout_s in rehearsal_cases:
                res = _check_runner_exit(
                    label,
                    args,
                    expected_code=0,
                    cfg_path=cfg_path,
                    base_env=child_env,
                    timeout_s=timeout_s,
                )
                results.append(res)
                _print_result(res)
    finally:
        try:
            shutil.rmtree(tmp_root)
        except OSError as exc:
            cleanup_error = f"임시 폴더 삭제 실패: {exc}"

    if cleanup_error is not None:
        r_clean = CheckResult(
            label="임시 폴더 정리",
            passed=False,
            summary=cleanup_error,
        )
        results.append(r_clean)
        _print_result(r_clean)

    # (f) 파일 무결성 (임시 폴더 정리 후 비교)
    r_int = _check_integrity(before_hashes, before_errors)
    results.append(r_int)
    _print_result(r_int)

    # (g) 원본 state/·logs/ 무변경
    r_runtime = _check_runtime_dirs(before_runtime)
    results.append(r_runtime)
    _print_result(r_runtime)

    passed_count = sum(1 for r in results if r.passed)
    failed_count = len(results) - passed_count
    total_elapsed = time.monotonic() - total_t0

    print()
    print("=== 점검 합계 ===")
    print(f"통과 {passed_count} / 실패 {failed_count} / 전체 {len(results)} (소요 {total_elapsed:.2f}s)")
    if failed_count == 0:
        print("결과: 전체 PASS (종료코드 0)")
        return 0
    print("실패 항목:")
    for r in results:
        if not r.passed:
            print(f"  - {r.label}: {r.summary}")
    print("결과: FAIL (종료코드 1)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
