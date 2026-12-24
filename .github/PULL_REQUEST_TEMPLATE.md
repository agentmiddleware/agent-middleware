## Summary

<!-- What does this change do, and why? -->

## Related issues

<!-- Link issues with phrases such as "Closes #123" when appropriate. -->

## Area and license

- [ ] I identified the repository area changed by this PR.
- [ ] I understand that `spec/`, `verifier/`, `sdk/python/`, `sdk/typescript/`, `integrations/`, and `examples/` are Apache-2.0.
- [ ] I understand that `gateway/` contributions are under FSL-1.1-ALv2 (Fair Source).
- [ ] This PR does not include proprietary hosted-service code or secrets.

## Spec changes

- [ ] This PR does not change normative spec behavior.
- [ ] If it changes normative spec behavior, I opened or linked an RFC issue.

## Validation

<!--
Attach run evidence, not a claim. After you commit, run the changed code or its tests through:

    python3 scripts/correction_loop/evidence.py -- <command>

and paste the block it prints below. Run it again after each push. See docs/correction-loop/README.md.
-->

- Tests:
- Other checks:

### Repro and truth-table evidence (bug fix / fuzz / concurrency)

<!--
Required when this PR fixes a bug, race, or fuzz finding, or adds a failing repro.
Drive the matching surface in `.claude/skills/verify/SKILL.md` (do not treat the test suite alone as evidence).
Capture the run with `python3 scripts/correction_loop/evidence.py -- <command>` and paste that block in this Validation section.
-->

#### Reproduction

<!-- Exact steps or command that shows the bad behavior on the base branch. -->

#### Truth table

<!-- Expected vs observed for the cases you drove (for example pass, refuse, conflict, delivery_uncertain). -->

| Case | Input | Expected | Observed | Evidence |
| --- | --- | --- | --- | --- |
| | | | | |

## Risk and compatibility

<!-- Note migrations, compatibility effects, security implications, or remaining risks. -->

## Contributor checklist

- [ ] I added or updated tests for behavior changes, or explained why tests are not applicable.
- [ ] I updated relevant documentation and examples.
- [ ] Every commit in this PR is signed off under the Developer Certificate of Origin.
- [ ] I agree to submit this contribution under the license applicable to the files I changed.
