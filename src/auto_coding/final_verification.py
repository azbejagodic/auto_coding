"""Small plan policy and evidence checks for the final unittest verification gate."""
import hashlib
import json
import re
from auto_coding.session_testing import coverage_policy

MAX_SESSION_SECONDS = 86400
HOST_OVERHEAD_SECONDS = 1500


class VerificationPolicyError(ValueError):
    """Actionable preflight data while retaining the legacy ValueError contract."""

    def __init__(self, code, message, correction):
        self.diagnostics = [{"check": code, "message": message, "correction": correction}]
        super().__init__(f"{message}. Correction: {correction}")


def verification_policy(value):
    try:
        return _verification_policy(value)
    except ValueError as exc:
        if not hasattr(exc, 'diagnostics'):
            exc.diagnostics = [{"check": "verification_policy", "message": str(exc),
                                "correction": "Correct the bounded argv, timeout and coverage declarations in final_verification"}]
        raise


def _verification_policy(value):
    if (not isinstance(value, dict) or not {"test_commands", "minimum_tests"} <= set(value)
            <= {"test_commands", "minimum_tests", "timeout_seconds", "session_coverage", "sandbox_correction"}):
        raise ValueError("Final verification requires test_commands and minimum_tests; timeout_seconds is optional")
    commands = value["test_commands"]
    if (not isinstance(commands, list) or not 1 <= len(commands) <= 10
            or any(not isinstance(cmd, list) or not 1 <= len(cmd) <= 32
                   or any(not isinstance(arg, str) or not arg or '\x00' in arg or len(arg) > 4096 for arg in cmd) for cmd in commands)):
        raise ValueError("Final test commands must be nonempty argv lists, never shell strings")
    timeout = value.get("timeout_seconds", 1800)
    if type(timeout) is not int or not 30 <= timeout <= 86400:
        raise ValueError("Verification timeout must be an integer from 30 to 86400 seconds")
    if timeout * len(commands) > MAX_SESSION_SECONDS:
        raise VerificationPolicyError("session_deadline", "Combined session command deadlines exceed 86400 seconds",
                                      "Reduce command count or timeout_seconds; host overhead is separate")
    minimum = value["minimum_tests"]
    if type(minimum) is not int or not 1 <= minimum <= 1000000:
        raise ValueError("Final verification minimum_tests must be a positive bounded integer")
    result = {"test_commands": [list(cmd) for cmd in commands], "minimum_tests": minimum,
              "timeout_seconds": timeout}
    if 'session_coverage' in value:
        result['session_coverage'] = coverage_policy(value['session_coverage'], len(commands), minimum)
    if 'sandbox_correction' in value:
        correction = value['sandbox_correction']
        if (not isinstance(correction, dict) or set(correction) != {'max_rounds', 'path_scope'}
                or type(correction['max_rounds']) is not int or not 1 <= correction['max_rounds'] <= 5
                or correction['path_scope'] != 'original_changed_paths'):
            raise ValueError('Sandbox correction requires 1..5 rounds and original_changed_paths scope')
        if 'session_coverage' not in result:
            raise ValueError('Sandbox correction requires complete approved session coverage')
        result['sandbox_correction'] = dict(correction)
    return result


def validate_session_policy(value, repo, *, require_coverage=False):
    """Pure technical preflight: no execution, imports of tests, or file probes.

    Use the adapter's exact path mapper, including its interpreter exception.
    Future task-created test files are intentionally not required to exist.
    """
    try:
        policy = verification_policy(value)
        if require_coverage and 'session_coverage' not in policy:
            raise VerificationPolicyError('session_coverage', 'Windows final testing requires approved session_coverage',
                                          'Declare path rules, per-suite minimums and mandatory security suites before audit')
        from auto_coding.windows_sandbox import guest_command
        from pathlib import Path
        mapped = [guest_command(command, Path(repo).absolute()) for command in policy['test_commands']]
    except ValueError as exc:
        return {"valid": False, "diagnostics": getattr(exc, 'diagnostics', [{
            "check": "session_policy", "message": str(exc),
            "correction": "Use bounded argv commands, mapped repository paths and matching coverage/minimum suite declarations"}])}
    seconds = policy['timeout_seconds'] * len(mapped)
    return {"valid": True, "diagnostics": [], "command_seconds": seconds,
            "host_overhead_seconds": HOST_OVERHEAD_SECONDS, "host_timeout_seconds": seconds + HOST_OVERHEAD_SECONDS}


def policy_sha256(policy):
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def unittest_evidence(output):
    """An exit code or an arbitrary 'OK' line is not a full-suite result.

    The prepared plan designates the suite and its expected minimum coverage.
    Use the last unittest summary, so nested suite output cannot hide failure
    of the enclosing suite. Skips remain incomplete verification in this gate.
    """
    match = None
    for match in re.finditer(r"(?m)^Ran ([0-9]{1,7}) tests? in [0-9.]+s\r?$", output):
        pass
    if match is None:
        return None
    verdict = output[match.end():].lstrip("\r\n").split("\n", 1)[0].rstrip("\r")
    successful = re.fullmatch(r"OK(?: \(skipped=([0-9]+)\))?", verdict)
    return {"tests": int(match[1]), "skipped": int(successful[1] or 0) if successful else 0,
            "successful": successful is not None,
            "failed": verdict.startswith("FAILED (")}
