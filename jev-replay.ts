#!/usr/bin/env bun
// jev-replay.ts — replay a Jev pre-review battery over FINISHED duet runs and compare
// each answer with what the round-1 reviewer actually decided. Read-only on runs and
// repos; results go to ~/.duet/jev-replay/. Usage:
//   bun ~/.duet/jev-replay.ts [--dry] [run-id-substring ...]
//   bun ~/.duet/jev-replay.ts --stops [run-id-substring ...]       every stop, by cause (no key needed)
//   bun ~/.duet/jev-replay.ts --decisions [run-id-substring ...]   autopilot's decision gate vs the owner's answers
import { readFileSync, existsSync, readdirSync, mkdirSync, writeFileSync } from "fs";
import { join } from "path";

const DUET = process.env.DUET_HOME ?? join(process.env.HOME!, ".duet");
const OUT = join(DUET, "jev-replay");
const MODEL = "jev-1.13.0";          // pinned: thresholds do not survive a model swap
const FIRE = 0.7;                    // sde_cascade's gate; any per-question noul above this fires
const MAX_DIFF_BYTES = 100_000;      // ~25k tokens; API cap is 32k for state + longest question
const DRY = process.argv.includes("--dry");
const only = process.argv.slice(2).filter(a => !a.startsWith("--"));

// ---- key: ~/.duet/.env, one KEY=value per line; real env wins ----
const envPath = join(DUET, ".env");
if (existsSync(envPath)) for (const line of readFileSync(envPath, "utf8").split("\n")) {
  const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/);
  if (m && !process.env[m[1]]) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
}
const KEY = process.env.TYPESAFE_API_KEY;

// ---- runs, read-only ----
type RunState = { id: string; phase: string; stopReason?: string; decisions?: Record<string, { id: string; ticket: string; title: string; question: string; options: string[]; recommendation: string; answer?: string; autoAccepted?: boolean; boundary?: string }> };
const runIds = () => readdirSync(join(DUET, "runs")).sort().filter(rid => existsSync(join(DUET, "runs", rid, "state.json")) && (!only.length || only.some(o => rid.includes(o))));
const stateOf = (rid: string): RunState => JSON.parse(readFileSync(join(DUET, "runs", rid, "state.json"), "utf8"));

// Did the owner just take the recommendation? Exact or contained text, or a plain yes.
function ownerAccepted(d: { recommendation: string; answer?: string }): boolean | undefined {
  const norm = (x = "") => x.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const a = norm(d.answer), r = norm(d.recommendation);
  if (!r || !a) return undefined;
  return a === r || a.includes(r) || /^(yes|y|ok|okay|accept(ed)?|agree(d)?|approve(d)?|go with (it|that|the recommendation)|as recommended|recommended|do it|ship it|sounds good|fine)\b/.test(a);
}

// ---- --stops: every point a run stopped, classified by what was logged just before it ----
if (process.argv.includes("--stops")) {
  const cause = (m: string) =>
    /DECISION NEEDED|need a decision/.test(m) ? "decision request (needs_decision)" :
    /paused before the final phase/.test(m) ? "pauseBeforeFinal" :
    /final: review (REVISE|BLOCKED)|final review (REVISE|BLOCKED)|exhausted/.test(m) ? "final review did not converge" :
    /did not complete|blocked; autopilot/.test(m) ? "final fix/simplify blocked" :
    /FAILED|failed:/.test(m) ? "failed ticket" :
    /stopped by the owner/.test(m) ? "owner Ctrl-C" :
    /interrupted by SIG|supervisor crashed|SIGTERM/.test(m) ? "interrupted (SIGTERM, crash)" :
    "no reason logged";
  const counts = new Map<string, number>(); const bump = (k: string, n = 1) => counts.set(k, (counts.get(k) ?? 0) + n);
  const notes = new Map<string, number>(); const note = (k: string, n = 1) => notes.set(k, (notes.get(k) ?? 0) + n);
  let decisions = 0, answered = 0, matched = 0, noRec = 0;
  for (const rid of runIds()) {
    const st = stateOf(rid);
    const ev = readFileSync(join(DUET, "runs", rid, "events.jsonl"), "utf8").split("\n").filter(Boolean).map(l => { try { return String(JSON.parse(l).msg ?? ""); } catch { return ""; } });
    let seg: string[] = [];
    for (const m of ev) {
      if (/^resumed run|^recover: resuming/.test(m)) { const last = seg.filter(x => x && !/stopped leftover/.test(x)).slice(-2).join(" | "); bump(cause(last)); seg = []; continue; }
      seg.push(m);
      if (/carried to final gate/.test(m)) note("ticket review carried to the final gate (no stop)");
      if (/jev disputes/.test(m)) note("Jev severity dispute");
      if (/AUTO-ACCEPTED/.test(m)) note("decision auto-accepted (autopilot)");
      if (/ACCEPTED by the owner|owner carried|DROPPED by the owner/.test(m)) note("owner accept/carry/drop command");
    }
    if (st.phase === "stopped") bump(cause(st.stopReason ?? ""));
    for (const d of Object.values(st.decisions ?? {})) {
      decisions++; if (d.autoAccepted || !d.answer) continue; answered++;
      const ok = ownerAccepted(d); if (ok === undefined) noRec++; else if (ok) matched++;
    }
  }
  console.log(`${runIds().length} runs in ${join(DUET, "runs")}\n\nstops (each one needed a resume):`);
  for (const [k, n] of [...counts].sort((a, b) => b[1] - a[1])) console.log(`  ${String(n).padStart(4)}  ${k}`);
  console.log(`  ${String([...counts.values()].reduce((a, b) => a + b, 0)).padStart(4)}  total\n\nrecorded, no stop:`);
  for (const [k, n] of [...notes].sort((a, b) => b[1] - a[1])) console.log(`  ${String(n).padStart(4)}  ${k}`);
  console.log(`\ndecision requests: ${decisions}; owner-answered: ${answered}; answer took the recommendation: ${matched}; no recommendation to compare: ${noRec}`);
  process.exit(0);
}

// ---- --decisions: replay autopilot's gate over every owner-answered request ----
if (process.argv.includes("--decisions")) {
  if (!KEY) { console.error(`TYPESAFE_API_KEY not set. Put it in ${envPath}`); process.exit(2); }
  const supervisor = process.env.DUET_UNDER_TEST ?? join(DUET, "duet.ts");
  const thresholds = [0.1, 0.2, 0.3, 0.4, 0.5, 0.7];
  const rows: { where: string; title: string; jev: number; accepted: boolean | undefined; answer: string; recommendation: string; boundary?: string }[] = [];
  for (const rid of runIds()) for (const d of Object.values(stateOf(rid).decisions ?? {})) {
    if (d.autoAccepted || !d.answer) continue;   // autopilot's own answers are not evidence about the owner
    const p = Bun.spawnSync(["bun", supervisor, "jev-owner"], { stdin: Buffer.from(JSON.stringify(d)), stdout: "pipe", stderr: "pipe", env: { ...process.env, DUET_HOME: DUET } });
    const jev = JSON.parse(p.stdout.toString().trim().split("\n").pop() || "{}").jev;
    if (typeof jev !== "number") { console.error(`${rid}/${d.id}: no Jev score (${p.stderr.toString().slice(0, 200)})`); continue; }
    rows.push({ where: `${rid}/${d.id}`, title: d.title, jev, accepted: ownerAccepted(d), answer: d.answer, recommendation: d.recommendation, boundary: d.boundary });
    console.log(`${rid}/${d.id}  jev=${jev.toFixed(2)}  owner ${ownerAccepted(d) === undefined ? "had no recommendation to take" : ownerAccepted(d) ? "took the recommendation" : "overrode it"}  — ${d.title}`);
  }
  // Past requests carry no boundary category, so the hard-stop backstop cannot be replayed: these are upper bounds on auto-accepts.
  const rated = rows.filter(r => r.accepted !== undefined);
  console.log(`\n${rows.length} owner-answered requests with a Jev score; ${rated.length} had a recommendation to compare (requests without one always stop).`);
  for (const th of thresholds) {
    const auto = rated.filter(r => r.jev < th), stop = rated.filter(r => r.jev >= th);
    const good = auto.filter(r => r.accepted).length + stop.filter(r => !r.accepted).length;
    console.log(`  @${th.toFixed(1)}${th === 0.3 ? " (current)" : ""}: auto-accepts ${auto.length} (owner overrode ${auto.filter(r => !r.accepted).length}), stops ${stop.length} (owner just took the recommendation on ${stop.filter(r => r.accepted).length}); agrees with the owner on ${good}/${rated.length}`);
  }
  const bad = rated.filter(r => !r.accepted).sort((a, b) => a.jev - b.jev);
  console.log(`\nwould auto-accept something the owner overrode:`);
  for (const th of thresholds) for (const r of bad.filter(r => r.jev < th && r.jev >= (thresholds[thresholds.indexOf(th) - 1] ?? 0))) console.log(`  below ${th.toFixed(1)}: ${r.where} jev=${r.jev.toFixed(2)} "${r.title}" — recommended "${r.recommendation}", owner answered "${r.answer.slice(0, 160)}"`);
  if (!bad.some(r => r.jev < thresholds.at(-1)!)) console.log("  none");
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, "decisions.json"), JSON.stringify(rows, null, 2));
  process.exit(0);
}

if (!KEY && !DRY) { console.error(`TYPESAFE_API_KEY not set. Put it in ${envPath}`); process.exit(2); }

// ---- the battery. Every noul is phrased so TRUE = something is wrong (escalate). ----
const RUBRIC = `critical: data loss, a security hole, or a defect that reaches the user on the main path.
high: the ticket's stated behaviour is not delivered, or is delivered wrongly; a stated acceptance criterion is unmet; a bug in an edge case a user can reach; an assertion that cannot fail, or a branch carrying a stated criterion with no test at all; evidence the ticket owes that was never produced.
medium: a real weakness with no user-visible consequence — a stale comment, a leaky abstraction, an inefficiency, a convention broken without harm.
low: preference, naming, formatting, tidiness.`;

const noul = (instructions: string, yes: string, no: string) =>
  ({ type: "noul", instructions, criteria: { true: yes, false: no } });

const QUESTIONS = {
  unmet_criterion: noul(
    "Does the `diff` leave a stated acceptance criterion in `ticket` unmet, or deliver it wrongly?",
    "At least one acceptance criterion the ticket states is not delivered, or is delivered incorrectly.",
    "Every acceptance criterion the ticket states is delivered as described."),
  untested_criterion: noul(
    "Is there a stated acceptance criterion in `ticket` whose behaviour has no test in the `diff` that would fail if that behaviour broke?",
    "Some stated criterion has no test, or only a test that would stay green if the behaviour were removed.",
    "Each stated criterion has a test that would fail if its behaviour broke."),
  vacuous_assertion: noul(
    "Does the `diff` add a test assertion that cannot fail, or that merely confirms whatever the implementation happens to do rather than a required behaviour?",
    "An added assertion is tautological, always true, or coupled to implementation detail instead of required behaviour.",
    "Added assertions express acceptance criteria or valid regressions and could fail."),
  reachable_bug: noul(
    "Does the `diff` introduce a defect in a code path a user can reach?",
    "There is a concrete input or state under which the new code misbehaves for a user.",
    "No user-reachable defect is introduced."),
  out_of_scope: noul(
    "Does the `diff` change behaviour that `ticket` does not ask for?",
    "It modifies behaviour outside the ticket's stated scope.",
    "Every behavioural change traces to something the ticket asks for."),
  unrequested_file: noul(
    "Does the `diff` add a file — documentation, verification notes, scratch output — that neither `ticket` nor ordinary repository conventions call for?",
    "A file was added that no ticket requirement or repository convention asks for.",
    "Every added file is one the ticket or the repository's conventions call for."),
  // holistic, kept for contrast with the per-question gate (sde_cascade's __overall__ head)
  should_revise: noul(
    "Applying `rubric`, would a careful independent reviewer send this `diff` back for at least one critical or high finding?",
    "There is at least one critical or high finding under the rubric.",
    "There is no critical or high finding; any issues are medium or low."),
  // severity as the reviewer would grade it — tests the 'second opinion' idea
  worst_severity: {
    type: "score",
    instructions: "Applying `rubric`, what is the severity of the WORST defect in the `diff`? If there is no defect at all, choose the lowest level.",
    criteria: [
      "No defect, or only low: preference, naming, formatting, tidiness.",
      "Medium: a real weakness with no user-visible consequence — a stale comment, a leaky abstraction, an inefficiency, a convention broken without harm.",
      "High: the ticket's stated behaviour is not delivered or delivered wrongly; a stated acceptance criterion is unmet or untested; a user-reachable edge-case bug; an assertion that cannot fail.",
      "Critical: data loss, a security hole, or a defect that reaches the user on the main path.",
    ],
  },
};
const GATE = ["unmet_criterion", "untested_criterion", "vacuous_assertion", "reachable_bug", "out_of_scope", "unrequested_file"];

// ---- api: plain fetch, no SDK ----
async function ask(state: unknown): Promise<any> {
  let last = "";
  for (let attempt = 0; attempt < 4; attempt++) {
    if (attempt) await Bun.sleep(500 * 2 ** attempt);
    let r: Response;
    try {
      r = await fetch("https://api.typesafe.ai/v1/systemone", {
        method: "POST",
        headers: { Authorization: `Bearer ${KEY}`, "Content-Type": "application/json" },
        body: JSON.stringify({ state, model: MODEL, questions: QUESTIONS }),
        signal: AbortSignal.timeout(30_000),
      });
    } catch (e: any) { last = String(e?.message ?? e); continue; }
    if (r.ok) return r.json();
    last = `HTTP ${r.status}: ${(await r.text()).slice(0, 400)}`;
    if (!(r.status === 429 || r.status >= 500)) break;   // 4xx other than 429: don't retry
  }
  throw new Error(last);
}

// ---- duet run readers, all read-only ----
const git = (args: string[]) => Bun.spawnSync(["git", ...args], { stdout: "pipe", stderr: "pipe" });
const NOISE = /(\.lock$|pnpm-lock\.yaml$|package-lock\.json$|\.snap$|openapi[^/]*\.(json|ya?ml)$|\.pbxproj$|\.xcodeproj\/)/;

function diffFor(repo: string, base: string, head: string): string | null {
  const names = git(["-C", repo, "diff", "--name-only", `${base}..${head}`]);
  if (names.exitCode !== 0) return null;
  const files = names.stdout.toString().split("\n").filter(f => f && !NOISE.test(f));
  const d = git(["-C", repo, "diff", `${base}..${head}`, "--", ...files]);
  return d.exitCode === 0 ? d.stdout.toString() : null;
}

function ticketText(run: any, num: string): string | null {
  const dir = join(run.inputsDir ?? join(DUET, "runs", run.id, "inputs"), "issues");
  if (!existsSync(dir)) return null;
  const f = readdirSync(dir).find(n => n.startsWith(num + "-") && n.endsWith(".md"));
  return f ? readFileSync(join(dir, f), "utf8") : null;
}

// what the FIRST reviewer of this ticket saw and said (review-1 unless an earlier round died before review)
function round1(rid: string, num: string) {
  const jobs = join(DUET, "runs", rid, "jobs", num);
  if (!existsSync(jobs)) return null;
  const first = readdirSync(jobs).filter(d => /^review-\d+$/.test(d)).sort((a, b) => +a.slice(7) - +b.slice(7))
    .find(d => existsSync(join(jobs, d, "prompt.md")) && existsSync(join(jobs, d, "reply.json")));
  if (!first) return null;
  const j = join(jobs, first);
  const p = join(j, "prompt.md"), rp = join(j, "reply.json");
  const prompt = readFileSync(p, "utf8");
  const base = prompt.match(/^Base commit: ([0-9a-f]{40})/m)?.[1];
  const head = prompt.match(/^Head commit: ([0-9a-f]{40})/m)?.[1];
  let reply: any; try { reply = JSON.parse(readFileSync(rp, "utf8")); } catch { return null; }
  if (!base || !head) return null;
  const sevs: string[] = (reply.findings ?? []).map((f: any) => f.severity);
  return { review: first, base, head, verdict: reply.verdict, sevs, blocking: sevs.some(s => s === "critical" || s === "high") };
}

// ---- main ----
mkdirSync(OUT, { recursive: true });
const rows: any[] = [];
const jobs: (() => Promise<void>)[] = [];
for (const rid of readdirSync(join(DUET, "runs")).sort()) {
  const sj = join(DUET, "runs", rid, "state.json");
  if (!existsSync(sj)) continue;
  if (only.length && !only.some(o => rid.includes(o))) continue;
  const run = JSON.parse(readFileSync(sj, "utf8"));
  if (run.phase !== "done") { console.error(`skip ${rid}: phase=${run.phase}`); continue; }
  if (!run.repo || !existsSync(run.repo)) { console.error(`skip ${rid}: repo missing`); continue; }
  for (const num of Object.keys(run.tickets).sort()) jobs.push(async () => {
    const r1 = round1(rid, num); if (!r1) return;
    const ticket = ticketText(run, num); if (!ticket) { console.error(`${rid}/${num}: no ticket text`); return; }
    let diff = diffFor(run.repo, r1.base, r1.head); if (!diff) { console.error(`${rid}/${num}: diff unavailable`); return; }
    const truncated = diff.length > MAX_DIFF_BYTES;
    if (truncated) diff = diff.slice(0, MAX_DIFF_BYTES) + "\n[... diff truncated for size ...]";
    const truthMark = r1.blocking ? "SENT-BACK" : "approved ";
    if (DRY) { console.log(`dry  ${truthMark}  ${rid}/${num}  diff=${(diff.length / 1024) | 0}KB ticket=${(ticket.length / 1024) | 0}KB${truncated ? " [truncated]" : ""}`); return; }

    const t0 = Date.now();
    let res: any;
    try { res = await ask({ ticket, rubric: RUBRIC, diff }); } catch (e: any) { console.error(`${rid}/${num}: ${e.message}`); return; }
    const a = res.answers ?? {};
    const nouls: Record<string, number> = {};
    for (const k of Object.keys(QUESTIONS)) if (a[k]?.type === "noul") nouls[k] = a[k].noul;
    const fired = GATE.filter(k => nouls[k] > FIRE);
    const sev = a.worst_severity ?? {};
    const row = {
      run: rid, ticket: num, repo: run.repo.split("/").slice(-2).join("/"),
      truth: { review: r1.review, verdict: r1.verdict, blocking: r1.blocking, sevs: r1.sevs },
      nouls, fired, holistic: nouls.should_revise,
      severity: { score: sev.score, confidence: sev.confidence, probabilities: sev.probabilities },
      usage: res.usage, model: res.model, ms: Date.now() - t0, truncated,
    };
    rows.push(row);
    writeFileSync(join(OUT, `${rid}__${num}.json`), JSON.stringify({ ...row, answers: a }, null, 2));
    console.log(`${truthMark}  ${rid}/${num}  gate=${fired.length ? "FIRE(" + fired.join(",") + ")" : "pass"}  holistic=${nouls.should_revise?.toFixed(2)}  sev=${sev.score?.toFixed(2)}±${sev.confidence?.toFixed(2)}  ${row.ms}ms${truncated ? " [truncated]" : ""}`);
  });
}

let i = 0;   // 4 in flight; well under the 1,200 req/min limit
await Promise.all(Array.from({ length: 4 }, async () => { while (i < jobs.length) await jobs[i++](); }));
if (DRY) { console.log(`\n${jobs.length} tickets would be sent.`); process.exit(0); }

// ---- summary: does Jev agree with the reviewer? ----
const pos = rows.filter(r => r.truth.blocking), neg = rows.filter(r => !r.truth.blocking);
const mean = (xs: number[]) => (xs = xs.filter(Number.isFinite)).length ? xs.reduce((a, b) => a + b, 0) / xs.length : NaN;
console.log(`\n=== ${rows.length} tickets: ${pos.length} sent back by the reviewer (crit/high), ${neg.length} approved ===`);
console.log(`per-question gate @${FIRE}:      caught ${pos.filter(r => r.fired.length).length}/${pos.length} send-backs, false-fired on ${neg.filter(r => r.fired.length).length}/${neg.length} approved`);
console.log(`holistic should_revise @${FIRE}: caught ${pos.filter(r => r.holistic > FIRE).length}/${pos.length} send-backs, false-fired on ${neg.filter(r => r.holistic > FIRE).length}/${neg.length} approved`);
console.log(`\nmean noul, sent-back vs approved (a bigger gap = a more useful question):`);
for (const k of [...GATE, "should_revise"]) {
  const mp = mean(pos.map(r => r.nouls[k])), mn = mean(neg.map(r => r.nouls[k]));
  console.log(`  ${k.padEnd(20)} sent-back ${mp.toFixed(2)}   approved ${mn.toFixed(2)}   gap ${(mp - mn).toFixed(2)}`);
}
console.log(`severity score (0 low · 1 medium · 2 high · 3 critical): sent-back ${mean(pos.map(r => r.severity.score)).toFixed(2)}   approved ${mean(neg.map(r => r.severity.score)).toFixed(2)}`);
const tok = rows.reduce((a, r) => a + (r.usage?.input_tokens ?? 0), 0);
console.log(`\n${tok} input tokens ≈ $${(tok * 0.042 / 1e6).toFixed(4)}.  Per-ticket detail in ${OUT}/`);
writeFileSync(join(OUT, "summary.json"), JSON.stringify(rows, null, 2));
