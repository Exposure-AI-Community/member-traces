export const meta = {
  name: 'judge-all',
  description: 'member-traces: fan out judge agents over the engine queues until they are empty',
  whenToUse: 'Run by the member-traces donate skill after a scan (args {queues: ["candidates", "read"]}) or after a verify that left items in the audit queue (args {queues: ["audit"]}). Returns counts only.',
  phases: [
    { title: 'candidates', detail: 'judge agents decide what each candidate string is' },
    { title: 'read', detail: 'judge agents read text chunks and report every sensitive string' },
    { title: 'audit', detail: 'judge agents check text the verifier flagged in the anonymized copy' },
  ],
}

// args: {queues?: string[], agentsPerQueue?: number, maxRounds?: number}
let settings = args
if (typeof settings === 'string') { try { settings = JSON.parse(settings) } catch { settings = {} } }
settings = settings && typeof settings === 'object' ? settings : {}

const KNOWN = ['candidates', 'read', 'audit']
const QUEUES = (Array.isArray(settings.queues) ? settings.queues : ['candidates', 'read']).filter(q => KNOWN.includes(q))
// 3 queues x 5 agents stays under the 16-agent concurrency default.
const PER_QUEUE = Math.max(1, Math.min(5, Number(settings.agentsPerQueue) || 4))
const MAX_ROUNDS = Math.max(1, Math.min(20, Number(settings.maxRounds) || 8))

const RESULT = {
  type: 'object',
  required: ['batches', 'verdicts', 'found', 'remaining'],
  properties: {
    batches: { type: 'integer', description: 'batches taken and submitted' },
    verdicts: { type: 'integer', description: 'verdicts accepted by the engine' },
    found: { type: 'integer', description: 'found strings accepted by the engine' },
    rejected: { type: 'integer', description: 'entries the engine still rejected at the end' },
    remaining: { type: 'integer', description: 'the remaining count from the last next_batch call' },
  },
}

function brief(queue, worker) {
  return 'Drain the member-traces "' + queue + '" queue. You are judge ' + (worker + 1) + ' of ' + PER_QUEUE +
    ' working on this queue at the same time; the engine hands each of you different batches. ' +
    'Follow your instructions: take a batch with next_batch (queue "' + queue + '"), judge every item, ' +
    'submit with its batch_id, and repeat until next_batch returns no items or you have done about 15 batches. ' +
    'Return counts only, never any value from the items.'
}

const totals = {}
async function drain(queue) {
  const t = { batches: 0, verdicts: 0, found: 0, rejected: 0, remaining: null, rounds: 0, lost: 0 }
  totals[queue] = t
  for (let round = 0; round < MAX_ROUNDS; round++) {
    t.rounds = round + 1
    const results = await parallel(Array.from({ length: PER_QUEUE }, (_, w) => () =>
      agent(brief(queue, w), {
        agentType: 'member-traces:judge',
        phase: queue,
        label: queue + ' r' + (round + 1) + ' j' + (w + 1),
        schema: RESULT,
      })))
    const ok = results.filter(Boolean)
    t.lost += results.length - ok.length
    for (const r of ok) {
      t.batches += r.batches || 0
      t.verdicts += r.verdicts || 0
      t.found += r.found || 0
      t.rejected += r.rejected || 0
    }
    t.remaining = ok.length ? Math.max(...ok.map(r => r.remaining)) : t.remaining
    log(queue + ' round ' + (round + 1) + ': ' + t.batches + ' batches, ' + t.verdicts + ' verdicts, ' +
      t.found + ' found, remaining ' + t.remaining)
    if (ok.length && ok.every(r => r.remaining === 0)) break
    if (!ok.some(r => r.batches > 0)) break // nobody got work: queue empty or engine stuck
  }
  if (t.remaining) log(queue + ': stopped after ' + t.rounds + ' rounds with ' + t.remaining + ' items left; call status and run again')
  return t
}

await parallel(QUEUES.map(q => () => drain(q)))
return { queues: totals, note: 'Counts only. Call the engine status tool to confirm every queue is at 0.' }
