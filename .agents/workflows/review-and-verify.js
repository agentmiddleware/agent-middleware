// review-and-verify: parallel read-only audit + verifier check + synthesis.
// Read-only by design: every step, including synthesis, runs as the read-only
// verifier agent. Register with:
//   muse workflows save review-and-verify --from .agents/workflows/review-and-verify.js --scope project
export default async function reviewAndVerify(ctx) {
  const [audit, verify] = await Promise.all([
    ctx.agent({ agentType: "verifier", input: "Audit the current diff for correctness defects. Cite file and line." }),
    ctx.agent({ agentType: "verifier", input: "Audit the current diff for secret shapes and disallowed paths. Cite file and line." }),
  ]);
  return ctx.agent({ agentType: "verifier", input: `Synthesize these two read-only audits into one findings list, confirmed first:\n\nAUDIT 1\n${audit}\n\nAUDIT 2\n${verify}` });
}
