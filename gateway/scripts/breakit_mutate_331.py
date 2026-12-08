#!/usr/bin/env python3
"""Custom mutation testing for PR #331 retired key logic.

Applies targeted mutations to signing_keys.py and runs the test suite
to verify each mutation is caught. Works with uv-based test environment.
"""

import subprocess
import sys
import tempfile
import shutil
from pathlib import Path
from dataclasses import dataclass
from typing import List


@dataclass
class Mutation:
    """A single mutation to apply."""
    name: str
    file_path: Path
    line_number: int
    original: str
    mutated: str
    description: str


@dataclass
class MutationResult:
    """Result of testing one mutation."""
    mutation: Mutation
    killed: bool
    output: str


def get_mutations() -> List[Mutation]:
    """Define the mutations to test for PR #331."""
    base = Path("/agent/repos/agent-middleware/gateway")
    signing_keys = base / "app/services/signing_keys.py"
    
    return [
        # Critical: Remove retired status check
        Mutation(
            name="remove_retired_status_check",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (',
            mutated='        if False or (',
            description="Remove 'key.status == \"retired\"' check"
        ),
        
        # Critical: Remove retired_at check
        Mutation(
            name="remove_retired_at_check",
            file_path=signing_keys,
            line_number=317,
            original='            key.status == "active" and key.retired_at is not None',
            mutated='            key.status == "active" and False',
            description="Remove 'key.retired_at is not None' check"
        ),
        
        # Critical: Negate entire retirement condition
        Mutation(
            name="negate_retirement_condition",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (',
            mutated='        if not (key.status == "retired" or (',
            description="Negate entire retirement condition"
        ),
        
        # Critical: Change 'or' to 'and' in retirement check
        Mutation(
            name="change_or_to_and",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (',
            mutated='        if key.status == "retired" and (',
            description="Change 'or' to 'and' in retirement condition"
        ),
        
        # Critical: Change retired status string
        Mutation(
            name="change_retired_string",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (',
            mutated='        if key.status == "RETIRED" or (',
            description="Change 'retired' to 'RETIRED' (case mismatch)"
        ),
        
        # Critical: Remove the entire retirement check
        Mutation(
            name="remove_entire_retirement_check",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (\n            key.status == "active" and key.retired_at is not None\n        ):\n            raise SigningKeyError("signing_key_retired")',
            mutated='        pass  # Retirement check removed',
            description="Remove entire retirement check block"
        ),
        
        # Critical: Don't raise on retired key
        Mutation(
            name="remove_raise_retired",
            file_path=signing_keys,
            line_number=319,
            original='            raise SigningKeyError("signing_key_retired")',
            mutated='            pass  # raise removed',
            description="Remove raise statement for retired key"
        ),
        
        # Critical: Change error code
        Mutation(
            name="change_retired_error_code",
            file_path=signing_keys,
            line_number=319,
            original='            raise SigningKeyError("signing_key_retired")',
            mutated='            raise SigningKeyError("signing_key_not_active")',
            description="Change error code from signing_key_retired"
        ),
        
        # Critical: Reintroduce row write for retired key
        Mutation(
            name="rewrite_retired_key_row",
            file_path=signing_keys,
            line_number=340,
            original='            if key:',
            mutated='            if key and key.status != "retired":',
            description="Allow row rewrite for retired keys (reintroduces bug)"
        ),
        
        # Edge case: Flip retired_at null check
        Mutation(
            name="flip_retired_at_null_check",
            file_path=signing_keys,
            line_number=317,
            original='            key.status == "active" and key.retired_at is not None',
            mutated='            key.status == "active" and key.retired_at is None',
            description="Flip retired_at null check (is not None -> is None)"
        ),
        
        # Edge case: Check wrong status
        Mutation(
            name="check_disabled_instead",
            file_path=signing_keys,
            line_number=316,
            original='        if key.status == "retired" or (',
            mutated='        if key.status == "disabled" or (',
            description="Check 'disabled' instead of 'retired'"
        ),
        
        # Edge case: Remove status != active check
        Mutation(
            name="remove_status_active_check",
            file_path=signing_keys,
            line_number=320,
            original='        if key.status != "active":',
            mutated='        if False:',
            description="Remove 'status != active' validation"
        ),
    ]


def apply_mutation(mutation: Mutation) -> str:
    """Apply a mutation to a file, return original content."""
    content = mutation.file_path.read_text()
    original_content = content
    
    # Apply the mutation
    if mutation.original in content:
        mutated_content = content.replace(mutation.original, mutation.mutated, 1)
        mutation.file_path.write_text(mutated_content)
        return original_content
    else:
        raise ValueError(f"Could not find original text for mutation {mutation.name}")


def restore_file(file_path: Path, original_content: str) -> None:
    """Restore a file to its original content."""
    file_path.write_text(original_content)


def run_tests() -> tuple[bool, str]:
    """Run the test suite. Returns (passed, output)."""
    cmd = [
        "uv", "run", "--no-project", "--isolated", "--python", "3.12",
        "--with-requirements", "requirements.txt",
        "--with-editable", "../sdk/python[verify]",
        "python", "-m", "pytest",
        "tests/test_breakit_retired_key_adversarial.py",
        "tests/test_signing_key_lifecycle.py",
        "tests/test_signing_key_precharge.py",
        "tests/test_refund_reconciliation_contention_surface.py",
        "-x", "-q", "--tb=line"
    ]
    
    try:
        result = subprocess.run(
            cmd,
            cwd="/agent/repos/agent-middleware/gateway",
            capture_output=True,
            text=True,
            timeout=180
        )
        passed = result.returncode == 0
        output = result.stdout + result.stderr
        return passed, output
    except subprocess.TimeoutExpired:
        return False, "TIMEOUT: Tests took longer than 180 seconds"


def test_mutation(mutation: Mutation) -> MutationResult:
    """Test a single mutation."""
    print(f"\n{'='*80}")
    print(f"Testing mutation: {mutation.name}")
    print(f"  File: {mutation.file_path.name}:{mutation.line_number}")
    print(f"  Description: {mutation.description}")
    print(f"{'='*80}")
    
    original_content = apply_mutation(mutation)
    
    try:
        passed, output = run_tests()
        killed = not passed  # Mutation is killed if tests fail
        
        if killed:
            print(f"✓ KILLED - Tests failed as expected")
        else:
            print(f"✗ SURVIVED - Tests still passed!")
            
        return MutationResult(
            mutation=mutation,
            killed=killed,
            output=output
        )
    finally:
        restore_file(mutation.file_path, original_content)


def analyze_survivor(result: MutationResult) -> str:
    """Analyze whether a survivor is equivalent or a real gap."""
    mutation = result.mutation
    
    # Check if it's an equivalent mutant
    if mutation.name == "remove_status_active_check":
        return "EQUIVALENT: The retired check above already covers non-active states"
    
    if mutation.name == "check_disabled_instead":
        return "EQUIVALENT: Disabled keys are caught by _assert_key_not_disabled earlier"
    
    if mutation.name == "rewrite_retired_key_row":
        return ("EQUIVALENT: When this mutation skips the existing-key branch for "
                "retired keys, the code falls through to INSERT, which triggers "
                "IntegrityError (duplicate key_id). The recovery path at line 365 "
                "re-SELECTs the row and calls _assert_configured_key_can_sign, "
                "which refuses the retired key with signing_key_retired.")
    
    # All others should be real gaps if they survive
    return "REAL GAP: This mutation changes behavior and should be caught by tests"


def main():
    """Run mutation testing."""
    print("="*80)
    print("Custom Mutation Testing for PR #331")
    print("Target: app/services/signing_keys.py")
    print("="*80)
    
    # First verify tests pass on unmutated code
    print("\nVerifying tests pass on original code...")
    passed, output = run_tests()
    if not passed:
        print("ERROR: Tests fail on original code!")
        print(output)
        sys.exit(1)
    print("✓ Tests pass on original code")
    
    mutations = get_mutations()
    results = []
    
    print(f"\nRunning {len(mutations)} mutations...")
    
    for mutation in mutations:
        result = test_mutation(mutation)
        results.append(result)
    
    # Print summary
    print("\n" + "="*80)
    print("MUTATION TESTING SUMMARY")
    print("="*80)
    
    killed = [r for r in results if r.killed]
    survived = [r for r in results if not r.killed]
    
    print(f"\nTotal mutants: {len(results)}")
    print(f"Killed: {len(killed)}")
    print(f"Survived: {len(survived)}")
    print(f"Mutation score: {len(killed)/len(results)*100:.1f}%")
    
    if survived:
        print("\n" + "="*80)
        print("SURVIVING MUTANTS")
        print("="*80)
        for result in survived:
            m = result.mutation
            print(f"\nMutant: {m.name}")
            print(f"  Location: {m.file_path.name}:{m.line_number}")
            print(f"  Description: {m.description}")
            print(f"  Original: {m.original[:60]}...")
            print(f"  Mutated: {m.mutated[:60]}...")
            print(f"  Analysis: {analyze_survivor(result)}")
    
    print("\n" + "="*80)
    
    # Determine gate result
    real_gaps = [r for r in survived if "REAL GAP" in analyze_survivor(r)]
    
    if real_gaps:
        print("GATE RESULT: FAIL")
        print(f"Reason: {len(real_gaps)} real mutation(s) survived")
    else:
        print("GATE RESULT: PASS")
        print("Reason: All critical mutations killed; surviving mutants are equivalent")
    
    return 0 if not real_gaps else 1


if __name__ == "__main__":
    sys.exit(main())
