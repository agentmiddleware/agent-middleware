# Agent Middleware API design-partner site

Static, human-buyer-first marketing and proof surface for the governed MCP
trust-plane wedge. The public site is `https://www.agentmiddleware.dev/`; the
canonical API is `https://api.agentmiddleware.dev/`.

Before publishing a hostname change, deploy the gateway with
`PUBLIC_URL=https://api.agentmiddleware.dev` for MCP and discovery and
`RECEIPT_ISSUER=https://api.thisisatest.tech` to keep the existing hosted
issuer label. Check discovery, the trust key snapshot and an authorized MCP
replay before releasing the demo client and site. Keep the original issuer
on archived proofs. Obtain trusted verification keys independently.

The intended buyer is a platform engineering, AI infrastructure, or security
team operating internal MCP tools. Machine discovery remains available below
the one-tool pilot funnel and through the static pointer files.

## Shared page design

The public pages use `styles.css` for colors, typography, spacing, buttons,
focus states, and accessibility preferences. `partials/nav.html` and
`partials/footer.html` render into every page during the build, so navigation
and contact links also work without JavaScript. Edit those shared files once;
do not duplicate their markup in a page. Proof always opens `/proof/`, and the
Proof, Compare, Pilot, and Docs pages mark their current navigation link.
The Demo key link lives in the shared footer. On small screens, `a11y.js`
turns the always-visible links into a keyboard-accessible menu.

The stylesheet URL includes a content hash generated at build time. A style
change therefore refreshes consistently across cached pages. The archived
`/concept/` study stays unlisted but uses the same brand and controls, with
only its content width in `concept/concept.css`.

The pilot page uses native radio controls to show the first call and the
same-key retry. Its small diagram comes from `pilot/test-path.svg`. The
comparison table filters the underlying HTML by alternative and capability.
On smaller screens it initially compares one alternative at a time. With
JavaScript disabled all columns remain available in a scrollable table.

The docs search in `docs-ui.js` uses each guide's title and description
from the built directory. It requires no remote index. Enter opens the top
result, the arrow keys move through results, and Escape clears the search.
The ordinary guide list, snippets and previous/next links work without JS.

## Launch gate

Pilot intake begins by email. A prospect describes what one tool changes and
what is uncertain on retry, using a synthetic or redacted example. How they
check the outcome, the cost of a duplicate or unconfirmed action, and the budget
owner and decision date are optional. The team replies in writing.
A call happens only when a scenario needs one. The deploy build
therefore refuses to emit `dist/` until both required values are provided:

- `PUBLIC_DISPLAY_NAME`: accountable public person or entity
- `PUBLIC_CONTACT_EMAIL`: monitored email address, the primary CTA on every
  page

One value is optional:

- `PUBLIC_BOOKING_URL`: absolute HTTPS booking URL. When set, a secondary
  "Book a call if your scenario needs one" link is rendered inside the
  `<!-- booking:start -->` … `<!-- booking:end -->` blocks in the page
  sources. When unset, those blocks are removed whole, so the emitted pages
  carry no empty link and no unresolved token.

The builder rejects missing, unresolved, and obviously provisional values,
and validates a booking URL as strictly as before whenever one is supplied.
These inputs must still be exercised manually before production because
syntax validation cannot prove that a mailbox is monitored or a booking
calendar works.

The header leads to the pilot details. Pilot email links open a draft with
the two initial questions and three optional prompts. The builder
URL-encodes the subject, body, and address. No email is sent by the site.
At `/pilot/#brief`, Copy draft uses the same fixed subject and prompts for
webmail. If clipboard access fails, the page shows a selectable draft.
Staging answers and calculator inputs stay out of both drafts. The questions
and email link remain usable without JavaScript.
Optional booking links identify the accountable contact and product, and
nothing else: whatever calendar the operator runs, the note names the product
and the person, so a buyer never has to hold a second or third brand in mind
mid-pitch. That note disappears with the booking block in email-only builds.

The offer is a paid, bounded one-tool staging pilot with setup and recurring
service quoted separately after qualification. No fixed price is published.
The scope includes a partner-owned acceptance flow, onboarding and operating
measurements, and an end date with a named renewal decision owner.

## Staging checklist

`/pilot/#staging-check` summarizes the visitor’s observations about a completed
remote call and its retry. Receipt IDs, gateway counts, offline signature
verification, the signed outcome and provider evidence are separate checks.
Only five affirmative observations support agreement for that run. A later
provider confirmation never rewrites a `delivery_uncertain` receipt. Missing
evidence leaves the outcome open and any discrepancy calls for review.
The Stripe sandbox comparison cites the two runs reported in PR #579. It
never preselects answers or supplies evidence for a visitor’s own run.
The homepage payout simulator has no provider records.
The checklist cannot approve a replacement action or a production rollout.
It accepts no receipts or identifiers. It sends and stores no answers.
Copying the summary is optional. Without scripts the page shows manual steps.
Only the consistent result links directly to the two pilot questions.

## Economic fit

Tab from the last input reaches the estimate. The chart updates while typing.
A single status region summarizes results when a change is committed.
On narrow screens a valid estimate also enables links between the
inputs and the result. `/pilot/#economic-fit` uses `/pilot-fit.js`
to estimate monthly duplicate loss
from actions, baseline duplicate percentage and net loss per duplicate. Dividing
total monthly cost by that loss gives the reduction needed to break even.
With no loss there is no reduction target. A target above 100% means eliminating
every duplicate would still fall short. Expected reduction is optional and
only affects the projected savings comparison.
Inputs start blank. Load example uses the worked example below, and
Restore inputs reinstates the previous values. The chart compares estimated
duplicate losses before and after the assumed reduction. It excludes service
costs, which appear separately in the comparison. An optional total monthly cost enables a break-even comparison and
loss-per-duplicate threshold. Include the service quote, buyer operations, and
amortized setup/integration costs. Unknown cost stays unqualified; zero avoided
duplicates never produces an infinite threshold or a positive fit recommendation.
Values stay in the page: no storage, network request, analytics payload, or
automatic inclusion in an email. The formula and an explicitly illustrative
example remain readable without JavaScript. The $35 example is conditional on
100,000 actions, 0.1% duplicates, 80% reduction, and $2,800 total monthly cost;
it is neither a universal threshold nor a service quote.

## Tests and local preview

Run the site checks from the repository root. The Node suites build the
site in a temporary directory and test its JavaScript. The Python tests
verify the published receipt commands and exercise the UI in Chromium.

```bash
node --test --test-concurrency=1 'site/test_*.mjs'
uv run --no-project --isolated --python 3.12 \
  --with pytest --with "cryptography>=50.0.0" --with playwright \
  bash -ec 'python -m playwright install chromium
            python -m pytest site/test_verify_receipt.py site/test_preview_sandbox.py site/test_site_links.py site/browser_smoke.py -q'
```

The browser suite checks local links, assets, fragments and label references
across the generated site. It intercepts browser requests and serves the build
locally. Use `AMW_SITE_BROWSER=firefox` or `AMW_SITE_BROWSER=webkit` with the
corresponding Playwright browser installed to repeat the journeys there.
On macOS WebKit the keyboard tests use Option-Tab to include links and buttons.

To enable the optional accessibility scan, set `AMW_AXE_PATH` to an absolute
path to a trusted local copy of `axe.min.js` (tested with axe-core 4.14.1).
Run `python -m pytest site/browser_smoke.py -k pilot_journey_accessibility_scan`
in the same Playwright environment. The scan covers the homepage, comparison,
receipt, refund guide and two pilot states. The script stays outside the deployed site.
Manual keyboard and screen reader checks are still important.

[Site tests](../.github/workflows/ci.yml) runs the Node suites on Node 22
and 24 and the Python checks once on the Node 22 runner. Changes to
`site/docs-src/*.md` trigger the job even on a documentation-only pull request.
`CI result` waits for both runners.

To preview the generated site locally, supply the launch contacts.

```bash
cd site
PUBLIC_DISPLAY_NAME="..." \
PUBLIC_CONTACT_EMAIL="..." \
python3 build_site.py            # add PUBLIC_BOOKING_URL="https://..." to render the optional link
python3 -m http.server 8765 --directory dist
```

Open `http://127.0.0.1:8765/`.

## Public surfaces

- `/docs/pilot-operations/` is the pilot operational handbook: readiness gates,
  monitoring, incident response, and incident/reconciliation report templates.
  Edit `docs-src/pilot-operations.md`; the navigation manifest, generated docs
  index, and machine-readable docs index expose it. The handbook remains a
  draft until operators supply deployment evidence and approval.
- `/` offers a free demo key and a Python quickstart for `partner.echo`.
  The optional retry guide explains matching calls, conflicts, and uncertain
  delivery using native disclosures. Both key buttons open the same panel
  and reuse a pending or issued key on the page. The panel masks the key
  and wallet until the visitor chooses Reveal.
  The hosted quickstart requires `partner.echo`. If demo key issuance returns
  HTTP 503, `/`, `/try/` and `/demo-key/` offer the historical sample and a
  local walkthrough. Only a user action retries key issuance.
  The visible setup block keeps its placeholders. Copy fills in both export
  lines on the clipboard. The waiting room arcade loads on demand.
- `/docs/` uses a native disclosure for the documentation index. On narrow
  screens it starts collapsed. Skip to content focuses the article directly.
- `/proof/` — portable receipt, matching key snapshot, and offline command
- `/pilot/` — paid pilot scope, intake questions, and economic fit calculator
- `/compare/` — named competitor comparison, build-vs-buy, and fit/compliance FAQ
- `/demo-key/` masks issued credentials and includes a terminal fallback. The
  commands create an explicit permit, call `partner.echo` twice through
  `POST /mcp` with the same request key, compare receipt IDs and verify the
  exported receipt against the request and the hosted keys. A new private
  directory holds the JSON files for each run. Only Copy commands inserts
  credentials into the script. The offline guide at /proof/#your-receipt
  keeps these files separate from the published sample.
- `/concept/` is an unlisted design study excluded from the sitemap and
  search results. Only this page loads `/wave.js`. The renderer honors
  reduced motion and high contrast preferences and falls back to a static
  CSS backdrop without JavaScript or WebGL.
- `/404.html` — branded not-found page with links back into the site
- `/.well-known/agent.json` — marketing-origin pointer to API discovery
- `/.well-known/security.txt` — vulnerability-report contact (RFC 9116)
- `/llm.txt` and `/llms.txt` — machine bootstrap prose
- `/llms-full.txt` — long-form machine brief: boundary, vocabulary, non-claims
- `/fonts.css` and `/fonts/*.woff2` — self-hosted typography
- `/robots.txt` and `/sitemap.xml` — search discovery

`sitemap.xml` and `.well-known/security.txt` are rendered, not copied:
`@@BUILD_DATE@@` becomes the build date's `<lastmod>`, and
`@@SECURITY_TXT_EXPIRES@@` becomes one year past the build, so a deployed
`security.txt` never serves a lapsed `Expires`. Plain-text targets take the raw
contact value; HTML and XML targets take the entity-escaped one.

## Structured data

Each indexable page publishes one `application/ld+json` block holding a
`@graph`. One block per page is the point: separate blocks cannot reference one
another's nodes, and the subpages resolve the shared `#organization`,
`#website`, `#software`, and `#logo` definitions the homepage declares rather
than restating them and drifting. Nothing declares an offer, price, or rating,
because this stage of the product has none.

`/compare/` carries `@@FAQ_JSONLD@@` instead of a hand-written `FAQPage` node.
`build_site.py` generates that node from the page's own
`<dl class="faq-list">`, so the marked-up answers are by construction the
answers a reader sees — the mismatch Google's FAQ guidance forbids cannot be
introduced by editing one and forgetting the other. A page that carries the
token without a populated, balanced FAQ list fails the build.

Contact tokens are deliberately absent from every JSON-LD block: they are
entity-escaped for HTML targets, and entity escapes are not decoded inside a
`<script>`, so a contact value containing `&` or `"` would publish corrupted.

## Response headers and caching

`vercel.json` sends a `Content-Security-Policy` with `script-src 'self'` and no
`'unsafe-inline'`. `a11y-preload.js` applies saved accessibility preferences
before first paint. It is loaded **synchronously** in `<head>`; do not add
`defer`. PostHog uses the same-origin `posthog.js` client, loaded only when
configured. `connect-src` permits only `https://us.i.posthog.com` for PostHog.

The CSP blocks executable inline `<script>` elements. Put executable code in a
same-origin file instead.

Shared CSS and JavaScript can stay cached for a week. HTML revalidates on
each request. Use root-relative paths such as `/demo-client.js` for new
scripts. The builder sets `?v=` to the first eight hexadecimal digits of
the shipped file's SHA-256 digest and replaces old version strings.
The arcade launcher receives the same treatment for its script and style.
The builder updates the PostHog client URL inside `analytics.js` before
hashing the loader, so changing the client updates both URLs.

`utm-capture.js` loads on every page, including 404, so a landing URL's
`utm_*` parameters survive a later click to `/demo-key/`.

Explicit `/proof` → `/proof/`, `/compare` → `/compare/`, and
`/demo-key` → `/demo-key/` redirects match
those pages' `rel="canonical"`. Every directory page needs its own entry. Do **not** replace it with the global `trailingSlash: true`
setting: on Vercel that makes every `/.well-known/*` entry in `headers` stop
matching, so `agent.json` and `security.txt` silently fall back to
`max-age=0, must-revalidate` while every other configured path keeps its
headers. Confirmed on the deployed site.

`/pilot` redirects to `/pilot/`. The configuration is checked by the
site contract tests; verify the HTTP redirect after deployment because the
plain Python preview server does not implement Vercel routing rules.

## Interactive retry and receipt inspection

The homepage plays a recorded sandbox payout from `proof/retry-trace.json`.
The counts are gateway test observations. The separate signed bundle lives in
`proof/replay/`. The walkthrough checks that the original and retry reference
that receipt before it enables the controls. `/proof/?sample=replay#inspector`
loads this bundle, while `/proof/` defaults to the historical echo. In browsers
with Ed25519 support the inspector checks the actual signed bytes via Web Crypto.
A visitor can change a digit in a temporary copy and restore the original.
The matching snapshot cannot independently establish who controls the key.
Both samples have a downloadable offline verification path. The inspector
lists the active receipt ID next to its original files and uses that sample’s
issuer in the offline command. A local run uses its own receipt and keys.
An expired payout leaves the historical echo clearly labeled. Hosted demo key
instructions are separate at `/proof/#your-receipt`.

The homepage waits up to 10 seconds for the recording before offering a
direct receipt link. The local preview checks runner availability in parallel
for up to 3 seconds. A manual fresh run has a 40-second client deadline.
The client keeps the last displayed result on failure and never resubmits
the run automatically.

While a payout loads, the inspector withholds the historical receipt, downloads
and commands. A failed request or a 10-second timeout restores the labeled
historical fallback. The retry results panel uses the same trace checks as
the homepage, independently of the signature check. A missing or mismatched
test log leaves the counts hidden and the receipt available for verification.

The lost reply in the recording follows a successful tool response. At that
decision, **What if delivery is uncertain?** opens guidance about
`delivery_uncertain`. It sends no request, hides the successful run's counts
and receipt, and returns to the same run. Only the recorded or local run
supplies observations. The receipt links in the walkthrough and How it works
follow the same payout. A valid signature alone cannot establish the number
of calls or prove settlement.

For a fresh local test, build the site and run this command from the repository
root in an environment with the gateway and Python SDK verification dependencies installed.

```sh
python -B site/preview_sandbox.py --port 8744
```

Open `http://127.0.0.1:8744/#retry-demo`. The preview requires port 8744
because the browser only enables fresh runs and local receipt inspection on
that origin. You can omit `--port 8744`. Only **Run a fresh local test**
starts the isolated gateway. It uses a temporary database, per-run signing key
and an in-memory payout simulator. No real payment is attempted. The preview
keeps the latest 12 public bundles in memory. Save a run's files before closing
the server to verify it later. The static site includes neither Python utility.
Only on this loopback origin, the walkthrough also saves the latest fresh
test log in `sessionStorage` under `amw:latest-local-payout`. It keeps only
the public simulator fields, without a key snapshot or credentials. The
inspector checks this log against the selected local receipt each time.
Blocked storage, older runs and tabs without a matching log fall back to
receipt-only inspection. The published recording never supplies local counts.

To refresh the published payout sample, run
`python -B site/record_retry_trace.py --output <empty-directory>`. Review the
trace, receipt and matching public keys together before replacing the three
files in `site/proof/`. The browser and verifier tests check the artifacts.

## The waiting room

This product is built for agents. During the governed loop the human has
nothing to do, so the landing page offers a way to spend that time:
`HUMANS: PRESS START` fades the page and opens a full-screen arcade with one
hundred cabinets. The launcher closes the page's own content rather than
sitting in the footer, so the joke never lands beside `Report a vulnerability`
— a security reader meeting both at once is being told two contradictory
things about how seriously this page takes itself. The whole feature lives in `/arcade.js` and `/arcade.css`,
and neither loads with the page: `/arcade-boot.js` (a few hundred bytes,
landing page only) reveals the launcher and fetches both the first time
someone presses START, hovers or focuses the control, or arrives on a
`?arcade=` deep link. The arcade is by far the heaviest asset on the site
(~145 KB gzipped), and nobody needs it until they ask for it. Once loaded,
`arcade.js` owns the launcher as it did when it loaded eagerly; the
bootstrap steps aside. The builder versions the launcher's `data-arcade-script`
and `data-arcade-style` URLs independently.

The cabinets are declared in one `CABINETS` table, each with an `id`, a `name`,
a `genre`, a `family`, a tagline, a controls line and a `pad` layout. Every one
is a failure mode of this product's own domain played straight as a game, and
none of them names anybody's franchise.

**Families, not genres, drive the filter row.** A hundred cabinets carry about
ninety distinct genres between them; ninety chips would be a worse maze than
the grid. Nine families shelve them, the stylesheet hangs each family's colour
and marquee pattern off `data-family`, and the specific genre stays on the tile
badge.

**SHOOT** (14) — `aim-drill` AIM DRILL, `artillery` ARTILLERY, `backstop` BACKSTOP, `blast-radius` BLAST RADIUS, `bullet-ledger` BULLET LEDGER, `chokepoint` CHOKEPOINT, `countersign` COUNTERSIGN, `depth-charge` DEPTH CHARGE, `hold-the-line` HOLD THE LINE, `intercept` INTERCEPT, `retry-storm` RETRY STORM, `scope-creep` SCOPE CREEP, `shard-field` SHARD FIELD, `siege-budget` SIEGE BUDGET

**ACTION** (11) — `absorb` ABSORB, `arbitration` ARBITRATION, `brute-force` BRUTE FORCE, `cold-storage` COLD STORAGE, `growth` GROWTH, `key-rotation` KEY ROTATION, `last-quorum` LAST QUORUM, `pop-the-queue` POP THE QUEUE, `race-condition` RACE CONDITION, `side-channel` SIDE CHANNEL, `swarm` SWARM

**RUN** (15) — `cavern` CAVERN, `cold-slope` COLD SLOPE, `cold-start` COLD START, `handoff` HANDOFF, `happy-path` HAPPY PATH, `invert` INVERT, `lane-hop` LANE HOP, `mine-cart` MINE CART, `rate-gate` RATE GATE, `scope-match` SCOPE MATCH, `tail-latency` TAIL LATENCY, `thrust-budget` THRUST BUDGET, `tunnel` TUNNEL, `uptime` UPTIME, `wall-jump` WALL JUMP

**PUZZLE** (19) — `append-only` APPEND-ONLY, `backpressure` BACKPRESSURE, `blast-map` BLAST MAP, `bubble-queue` BUBBLE QUEUE, `circuit-route` CIRCUIT ROUTE, `cold-move` COLD MOVE, `grid-proof` GRID PROOF, `idempotency` IDEMPOTENCY, `match-policy` MATCH POLICY, `mate-in-one` MATE IN ONE, `merge-ledger` MERGE LEDGER, `patience` PATIENCE, `pipe-permit` PIPE PERMIT, `quorum-flip` QUORUM FLIP, `reorder` REORDER, `sort-keys` SORT KEYS, `tile-audit` TILE AUDIT, `untangle` UNTANGLE, `word-lock` WORD LOCK

**TIMING** (10) — `cold-path` COLD PATH, `crossfade` CROSSFADE, `double-spend` DOUBLE SPEND, `handshake` HANDSHAKE, `heartbeat` HEARTBEAT, `nonce-burn` NONCE BURN, `replay-order` REPLAY ORDER, `slice-queue` SLICE QUEUE, `tap-order` TAP ORDER, `token-bucket` TOKEN BUCKET

**MANAGE** (15) — `block-store` BLOCK STORE, `bridge-build` BRIDGE BUILD, `catalog` CATALOG, `drop-stack` DROP STACK, `factory-line` FACTORY LINE, `harvest-window` HARVEST WINDOW, `lift-sla` LIFT SLA, `long-poll` LONG POLL, `on-call` ON CALL, `pet-agent` PET AGENT, `route-table` ROUTE TABLE, `service-menu` SERVICE MENU, `spin-plates` SPIN PLATES, `tap-forge` TAP FORGE, `ticket-queue` TICKET QUEUE

**SPORT** (9) — `bank-shot` BANK SHOT, `breaker` BREAKER, `checkout` CHECKOUT, `draw-weight` DRAW WEIGHT, `one-under` ONE UNDER, `spot-kick` SPOT KICK, `strike-quota` STRIKE QUOTA, `swish-rate` SWISH RATE, `tilt` TILT

**DRIVE** (4) — `drift-queue` DRIFT QUEUE, `orbital` ORBITAL, `soft-landing` SOFT LANDING, `throughput` THROUGHPUT

**QUEST** (3) — `deck-of-scopes` DECK OF SCOPES, `escalation` ESCALATION, `least-privilege` LEAST PRIVILEGE

Each cabinet also declares the touch layout it wants. The layouts are named
after the *inputs a cabinet reads* rather than its genre — `dpad+fire`,
`lr+fire`, `ud+fire`, `dpad`, `lr`, `ud`, `lanes`, `tap` — so two cabinets that
read the same keys always feel the same under a thumb.
Each pad must use a layout the shell can build and agree with the controls line:
a cabinet naming SPACE needs an action key, and one that never mentions the
vertical arrows should not be given them.

## The cabinet toolkit

Twenty-five cabinets could each hand-roll their own `fillRect` calls; a hundred
cannot. Four shared pieces carry the visuals, and every cabinet after the first
twenty-five is built out of them:

- **Sprites** are authored as rows of characters (`.` transparent, everything
  else a palette index) and compiled once into horizontal runs. A 16x16 sprite
  is about 40 fill calls instead of 256, which at twenty sprites a frame is the
  difference between a cabinet and a slideshow. Palette entries name ink keys
  rather than hex, so everything drawn through them follows the high-contrast
  switch for free.
- **Particles** come from one fixed pool per cabinet, reused round-robin. A
  system that allocates per emit is the easiest way to make a fixed-timestep
  canvas stutter every few seconds when the collector runs.
- **`fx`** carries shake, colour flash, hitstop and floating numbers. All four
  are suppressed under reduced motion; shake in particular is the kind of
  involuntary movement that preference exists to stop.
- **Backdrops**: starfield, parallax bands, horizon grid and a chunky vignette.
  A cabinet drawn on flat `bg` reads as a prototype no matter how good its
  sprites are.

## Touch controls

The arcade shipped keyboard-first with a pointer bolted on. On a phone the
finger covers the thing it is steering, and a swipe latch cannot express "hold
left while firing" — which most of this roster needs. There is now a real
button pad under the screen:

- Buttons are **held, not tapped**, with the pointer captured so a finger that
  slides off a key still releases it. A stuck direction is the worst bug this
  layer can have.
- They are real `<button>`s, so a keyboard or switch user can reach them; a
  click (no pointer sequence) pulses the slot for a few simulation steps the
  way a canvas tap already does.
- The pad defaults **on** for coarse pointers, remembers the choice in
  `localStorage`, and can be toggled by anyone. Every cabinet stays fully
  playable on the arrows and space.
- Targets are 3.5rem (56px), well over the 44px floor, and the pad sits under
  the screen rather than over it. Portrait phones cap the canvas at `46dvh` so
  the whole stage fits without the mobile browser chrome cropping the pad.

The three first-person cabinets share one raycast engine — a grid map, a DDA per
column, and billboarded sprites resolved against a per-column depth buffer, so
an enemy behind a wall corner is clipped column by column rather than
all-or-nothing. Firing is **hitscan**: at this resolution a travelling bullet
is a single pixel nobody can see. Columns are drawn `COLUMN_W` (4px) wide
rather than one pixel each, which is two things at once — a quarter of the fill
calls, and the chunky vertical banding the rest of the design system is built
out of. A one-pixel column on a 320-wide canvas renders a smooth wall, which
would look wrong next to everything else on the page.

Controls in both are **turn-and-walk, not mouselook**. The arcade binds arrows,
WASD and space plus a single pointer; there is no strafe key and no pointer
lock to take, so a mouselook camera would have nothing to read. A pointer drag
steers instead, because the overlay is reachable on a phone.

`makeCaster` names solid tiles explicitly — `#` wall, `=` boundary marker, `!`
hot wall — and treats **every other character as open floor**. Do not invert
that default. Defaulting to solid silently turns a level that uses any other
character for floor into a block of stone, and the cabinet then reports the
floor "cleared" on its first frame, because nothing can spawn in a map with no
open cells. That is a real bug this engine already shipped once.

The cabinet-select screen is an **attract screen**: a head (`.arcade-select-head`,
carrying the title and a `CREDITS ∞ · FREE PLAY · ALSO METERED` line), a genre
filter row, the tile grid, and an attract-mode strip beneath it. The filter
chips are derived from `CABINETS` itself — `ALL` plus each distinct `genre` in
roster order — so a cabinet introducing a new genre grows the row on its own
rather than needing a second list kept in step by hand. Filtering sets `hidden`
on a tile rather than toggling a CSS class, and that choice is load-bearing
twice over: `hidden` removes the tile from the tab order as well as the
layout, so a filtered-out cabinet cannot be reached by keyboard, and the
stylesheet never has to know that filtering exists.

Arrow keys walk the tile grid while the select screen is up; Space is
deliberately left alone so it still activates the focused tile the way a button
should. The vertical step is measured at runtime by counting the tiles sharing
the first tile's `offsetTop`, not assumed from the desktop layout, because the
grid reflows to a single column on a phone — a hard-coded row width would jump
the focus ring three tiles at a time there.

Per-cabinet bests live in `localStorage` under `amw-arcade-best`, next to the
accessibility panel's own key, and are shown on each tile (`BEST n`, or
`UNPLAYED`). Every read and write is wrapped in `try`/`catch`: a private
window, a browser set to block site data, a full quota, and a corrupted value
each throw or return junk here, and **none of those is a reason for the waiting
room to fail to open** — a lost joke score costs nothing, a launcher that
throws costs the whole feature. A run that beats the stored value says so on
the run-complete screen, and says explicitly that it is stored in this browser
only, because nothing about this is a leaderboard.

**Attract mode** runs a real cabinet instance into a second canvas under the
grid, driven by a demo hand whose inputs are re-rolled a few times a second, so
it reads as somebody playing rather than as a scripted replay. It is a real
cabinet rather than a recording because that is the one piece of arcade
furniture CSS cannot fake. The demo cycles on death or after about fourteen
seconds — some cabinets are survivable enough that a mediocre hand would sit on
one board forever — and it draws only from the cabinets the active genre filter
leaves visible. Under reduced motion it draws one still frame and the
loop never starts: an attract loop is precisely the unrequested motion that
preference exists to suppress.

Rules it is built to:

- **Generic by construction.** No arcade trademark, character, or company name
  appears in either file. Every cabinet is named after a failure mode of this
  product's own domain instead.
- **Fake receipts must look fake.** A run ends by issuing a prop receipt that
  says `SIMULATED · NOT A REAL RECEIPT` in its own body and links to `/proof/`
  for a real one. This site's only real claim is that a receipt is verifiable;
  a convincing fake would undercut it.
- **Progressive enhancement.** The launcher ships with `hidden` and is revealed
  only once `arcade.js` runs, so a visitor without JavaScript never sees a
  control that does nothing.
- **Accessibility.** The overlay is a focus-trapped `role="dialog"` with
  `aria-modal`, Escape closes it, focus returns to the launcher, and the page
  behind it goes `inert`. Reduced motion drops the decorative parts — the boot
  sequence prints at once and the scanlines and hover lifts are removed —
  while gameplay motion stays, since entering is an explicit opt-in. High
  contrast switches the cabinet palette rather than hiding the feature.

`?arcade=<cabinet-id>` opens straight into that cabinet — `?arcade=1` opens the
select screen — and `window.__amwArcade` exposes
`open`/`close`/`start`/`select`/`press`/`aim`/`step`/`state` so headless checks
can advance the simulation deterministically instead of racing a frame budget.
Use `aim()` rather than `press()` for the pointer: `pointerX`/`pointerY` hold a
number or `null`, and coercing them to booleans pins a cabinet's player at the
clamp floor. Cabinet ids are the hundred listed above.

## Typography

Fonts are **self-hosted**, not loaded from Google. A third-party font CDN costs
two cross-origin handshakes on the critical path — `fonts.googleapis.com` for
the CSS, then `fonts.gstatic.com` for the files — and puts an outside party
between a visitor and a page whose whole pitch is that you can verify things
yourself. Serving them here also lets the CSP stay `style-src 'self';
font-src 'self'` with no external host.

`fonts/` and `fonts.css` are **generated**. To add a family or weight, edit
`FAMILIES` in `vendor_fonts.py`, then:

```bash
cd site
python3 vendor_fonts.py          # refetch and rewrite fonts/ + fonts.css
python3 vendor_fonts.py --check  # verify the committed output matches upstream
```

Only `latin` and `latin-ext` are vendored, and each face keeps upstream's
`unicode-range`, so a browser downloads only the subsets a page actually uses.
Libre Franklin and Public Sans are variable fonts: one file per subset serves
every weight, which is why their filenames carry no weight.

All five families are OFL 1.1, and `fonts/OFL.txt` carries the **full license
text**, not a link to it — plain text so the notice deploys alongside the fonts
it covers. The bare-link shortcut the OFL FAQ tolerates applies to fonts
embedded in a document or bundled inside a program; serving `/fonts/*.woff2` as
standalone files is plain redistribution, so condition 2 applies in full. The
copyright lines are verbatim from each family's upstream `OFL.txt` — including
the Reserved Font Names on IBM Plex and Press Start 2P, which the other three
do not reserve. Adding a family to `FAMILIES` ships its woff2 files, so its
notice has to land in `OFL.txt` in the same change: condition 2 is about the
files actually served, not about the stylesheet that references them.

Filenames carry a content hash, so `vercel.json` serves `/fonts/*.woff2`
`immutable` for a year and a re-vendored font can never be served stale. The
stylesheet's own cache key is generated the same way — `@@FONTS_CSS_VERSION@@`
becomes a digest of `fonts.css` at build time. It must not become a manual
token: a visitor holding a week-old `fonts.css` would request the hashed woff2
files that re-vendoring has already deleted, and get 404s until it expired. That
also means preloads cannot be hand-written: `vendor_fonts.py` emits
`fonts.manifest.json`, and `build_site.py` expands `@@FONT_PRELOADS@@` in each
page from it. Edit `PRELOAD` in `vendor_fonts.py` to change which faces are
preloaded.

Preloads cover every face in the first viewport. Instrument Serif is the
display face (the `h1` and every `h2`), so its single 400 face is preloaded
first: a fallback flash there is a layout change, not a font swap, since no
system serif shares its metrics. Libre Franklin carries card and tile
titles and Public Sans the body; both are variable, so one file each is
enough. IBM Plex Mono carries every label, kicker, badge, code span and
receipt row; it is static, so weights 400, 500 and 600 are three separate
files and all three are preloaded. Press Start 2P is deliberately not
preloaded: the page wears it only on the `HUMANS: PRESS START` control that
closes the page and inside the arcade overlay, both far below the fold. A preload must carry `crossorigin` even
same-origin, or the browser discards it and fetches the file twice. The `404`
page preloads nothing on purpose — it is `noindex` and mostly serves scanners.

When adding a family or weight to `styles.css`, update `FAMILIES` so the browser
does not synthesise the weight. An interrupted vendoring run that empties
`fonts/` fails the launch gate rather than deploying missing font files.

## Brand graphics

`favicon.svg` is the layered logo in the header and footer. `gateway.svg`
is a self-contained illustration. The homepage and the social preview use
the same two SVGs, a warm white page, and orange accents. The gateway
artwork is decorative. All capabilities and limits appear in the text.

`social-card.png` — the 1200×630 raster the `og:image`/`twitter:image` tags
serve, because link crawlers do not rasterize SVG — is **generated**:

```bash
cd site
python3 render_social_card.py    # rasterize social-card.svg → social-card.png
```

The script (stdlib-only, like `vendor_fonts.py`) inlines the SVG into a shim
page, loads the vendored woff2 faces from `fonts/`, and screenshots it with
headless Chromium, so the card's Public Sans headline and IBM Plex Mono
labels are the site's own typography rather than an exporting machine's
substitutes. It prefers a Playwright `headless_shell` build (found under
`$PLAYWRIGHT_BROWSERS_PATH`; or point `$CHROMIUM` at any binary), whose
viewport matches `--window-size`; a full-UI Chromium reserves toolbar
height inside that size, so the script probes the render's bottom row for the
off-white background and refuses a short viewport instead of committing a card with a
blank band. Re-run it whenever the card, logo, gateway illustration, or vendored fonts
change, and commit the SVG and PNG together. Neither the SVG nor the script
deploys; `dist/` gets only the PNG.

The same tokens are resolved into the two surfaces that cannot import
`styles.css`: `gateway/static/dashboard.html` (the API origin's self-contained
operator index) and `gateway/app/services/approval_card.py` (permit-approval email
and hosted card, where mail clients drop `:root` and custom properties).
When the palette moves, re-resolve both. `/concept/` imports
the shared design system directly, including the accessibility controls.

## Analytics

AMW uses PostHog org **Agent Middleware**, project **844468**, on the US
ingestion host (`https://us.i.posthog.com`). Site analytics were never live
before this retarget: no PostHog keys were set in the deployment environment.
PostHog stays off until configured. Set these values in the deployment's build
environment, never in tracked files:

- `AMW_POSTHOG_KEY`: the project's public capture key, not a personal API key.
  After trimming whitespace, it must match `^phc_[A-Za-z0-9]+$` or the build
  fails. The build emits valid keys in an HTML meta tag for the browser client.
- `AMW_POSTHOG_HOST`: defaults to `https://us.i.posthog.com` when unset.
  If set with a configured key, it must equal that host after removing a
  single trailing slash; any other value fails the build.

With an absent or blank key, the build emits no PostHog configuration and the
browser loads no PostHog client or analytics requests. The host is ignored
until a key is set. No key or token is committed. Generated
`dist/` output is ignored by git and must not be committed.

Project 844468 has **Discard client IP data** on under **Settings > Project >
IP data capture configuration** (`anonymize_ips` in the API). Keep that setting
on; this documentation does not change the remote project configuration.
The client also sends `$geoip_disable: true` on every event.

`analytics.js` loads the same-origin `posthog.js` capture API client only when
configured. It sends the existing `email_click`, `demo_key_click`, and
`proof_click` event names. The existing `booking_click` event remains for
links rendered by the optional `PUBLIC_BOOKING_URL`. No `request_access`
alias is defined.

Event properties are limited to `product` (`AMW`), `page` (pathname only),
`cta_id` (the element's explicit `data-cta-id`), and the five campaign fields
`utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, and `utm_term`,
plus `$process_person_profile: false` and `$geoip_disable: true`.
`utm-capture.js` registers trimmed campaign values capped at 128 characters,
including attribution carried across this tab's pages. It still stores the
existing `amwDemoKeyUtm` session record, including its capped referrer, for
the demo-key flow. That referrer is never registered with PostHog. The
PostHog client drops any UTM value containing `@` after trimming, before
registering or sending it.

The client uses the [PostHog capture API](https://posthog.com/docs/api/capture)
with the capture key and a random identifier for the current page lifetime
at the transport envelope level. It uses no PostHog SDK, cookies, automatic
pageviews, autocapture, session recording, or identification calls. Requests omit
credentials and the HTTP referrer. Email addresses, names, form values,
receipt fields, and full URLs or referrers are not analytics properties.

Vercel Web Analytics remains off by C.Lee's standing rule; AMW uses PostHog
only. Keep the removal of `va-init.js` and the Vercel insights path. The build
never emits its loader or a `window.va` shim, and
`PUBLIC_ENABLE_VERCEL_ANALYTICS` no longer enables it.

## Deployment

Keep `vercel.json`; this change intentionally does not migrate configuration
formats.

If a merge to `main` ever fails to produce a production deployment (observed
2026-08-19: the push built and passed CI on GitHub while Vercel never started
a production build — a missed webhook), deploy the missing commit rather than
reaching for **Redeploy**: Redeploy rebuilds the selected deployment's own
commit, and with the webhook missed the latest `main` deployment is still the
previous commit, so redeploying it ships the stale tree again. Push a fresh
commit to `main` (a docs-only change is enough) to re-fire the webhook, or
create a deployment for the current `main` head explicitly (`vercel deploy
--prod`, or the dashboard's **Create Deployment** flow). HTML carries no
long-lived cache rule, so the fix is visible as soon as the new deployment
goes live. The linked Vercel project uses `site/` as its root directory and runs
the stdlib-only `python3 build_site.py` command before serving `dist/`. The
dependency-free `package.json` gives Vercel's static builder an explicit build
entrypoint; without it, a standalone JavaScript asset can be mistaken for the
entrypoint and the contact gate can be skipped.

The apex domains, `www.thisisatest.tech`, and known Vercel aliases redirect to
`https://www.agentmiddleware.dev/`. `www.agentmiddleware.dev` is not a redirect
source. Marketing discovery redirects target the
custom API origin. The infrastructure provider hostname remains a compatibility
origin only and must not appear on customer-facing pages.
