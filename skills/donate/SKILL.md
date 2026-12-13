---
name: donate
description: Anonymize the user's own coding-agent transcripts on this machine and, only if they approve with a click, donate them to the Exposure benchmark. Runs the member-traces engine (scan, judge, apply, verify, report, upload). Use when the user runs /member-traces:donate or asks to donate or anonymize their traces.
disable-model-invocation: true
allowed-tools: mcp__plugin_member-traces_engine__status, mcp__plugin_member-traces_engine__scan, mcp__plugin_member-traces_engine__apply, mcp__plugin_member-traces_engine__verify, mcp__plugin_member-traces_engine__report, mcp__plugin_member-traces_engine__upload, Agent(member-traces:judge), Workflow(member-traces:judge-all)
---

# Donate anonymized traces

You run the member-traces procedure for the person in front of you. A local engine (the `engine` MCP server of this plugin) reads their coding-agent transcripts, replaces every secret, name, address and ID with `[redacted]`, and checks its own work. Your part is orchestration: start the engine's jobs, send judge subagents to classify what the engine cannot decide by rule, and report progress in plain words.

Two rules hold for the whole procedure, because this conversation is the one place the raw data must not reach:

- **Never call `next_batch` or `submit` yourself, and never read candidate batches.** Only `member-traces:judge` subagents do that. Their final messages are counts.
- **Never write a secret, a candidate value, a name found in the traces, or any text from the transcripts in this chat.** Speak in counts, phases and file paths. In the rotate list, give key NAMES only (such as `OPENAI_API_KEY`), never values, even masked ones.

The engine tools are `mcp__plugin_member-traces_engine__<tool>`; below they are called by the short name.

## 1. Explain

Tell the person in two sentences: their transcripts will be scanned and an anonymized copy written on this machine (the originals are not touched), with their own Claude judging which strings are names or secrets; then they will see a report, and nothing is uploaded unless they click to approve it in a dialog.

## 2. Status

Call `status`. If the phase is already past `new` (a previous run), say where it stands and continue from the matching step instead of starting over; if it is `failed`, show the `error` and ask whether to scan again.

## 3. Scan

The scan ends by judging what it found with Exposure's decision model, which needs the person's own Exposure API token on this machine. If `status` has `"token": false`, tell them to make a token on exposureai.org (Members, Dashboard, API tokens) and to run the `login` command from `status` in a terminal of their own, where it asks for the token. They must not paste the token into this chat. Wait until they say it is done, then go on.

Call `scan`, then poll `status` about every 30 seconds until the phase is `scanned` (or `failed`). Between polls, give a one-line progress update from `progress` (done/total and the note) only when it has changed meaningfully. When it is done, show the counts and the queue sizes: numbers only.

## 4. Judge

If `status` shows a `judge` block (the scan ended with the decision model judging every string, which costs no tokens) and the queues `candidates` and `read` are both 0, say how many strings it judged and how long it took, and go straight to step 5. Do not start judge agents or the workflow in that case. Only when a queue is above 0 do the rest of this step.

Drain the queues `candidates` and `read`:

- **If the Workflow tool is available**, run the bundled workflow `member-traces:judge-all` with args `{"queues": ["candidates", "read"]}`. It fans out judge agents over both queues until they are empty and returns counts.
- **Otherwise**, spawn `member-traces:judge` subagents with the Agent tool, several in one message so they run in parallel: about four for `candidates` and two for `read`, each prompt naming its one queue ("Drain the candidates queue."). When they return, call `status`; while a queue is above 0, spawn another round for that queue. Stop after 6 rounds on a queue that does not shrink and say so.

When both queues are at 0, report the judges' totals (counts only).

If `status` or `report` lists items the engine marks as needing a person (for example a `needs_human` count), do not show them here. Tell the person how many there are and where to look at them on their own screen (the local report path from `report`, opened in their browser), then ask one question: replace all of them (the safe default), or leave them. Pass on nothing else.

## 5. Apply and verify

Call `apply` and poll `status` until `applied`. Then call `verify` and poll until the phase is `verified` or the job finishes with items in the `audit` queue. If the decision model did the judging (step 4) and verify passed, skip the audit rounds below: they are the chat-model path.

If the audit queue has items, run an audit round: the workflow with args `{"queues": ["audit"]}`, or `member-traces:judge` subagents with "Drain the audit queue.". Then call `status`: if `needs_apply` is true the judges found something new, so `apply` and `verify` again (the copy on disk is stale until you do); if it is false, the audit found nothing and you go on. Do at most 3 audit rounds. If verify still reports leftovers after the third, stop: tell the person plainly that verification did not pass, how many leftovers remain, that nothing will be uploaded, and that the anonymized copy is in the output folder for them to inspect.

## 6. Report

Call `report`. Show the summary counts, the path of the local HTML report (suggest they open it before deciding), and the `rotate` list: the names of credentials that appeared in their transcripts and how many times each was seen, with the advice to rotate those keys whatever they decide about donating, because the originals still hold them.

## 7. Upload

Only when the phase is `verified`, call `upload` (no arguments unless the person gave a destination or label). The engine opens a dialog in which the person sees what would be sent and where, and approves or refuses it themselves; do not ask for approval in chat first and do not describe their click for them. Report the result in one line. If it says the client could not show the dialog, give them the terminal command from the result. If they refused, say that nothing left their machine and stop; do not call `upload` again unless they ask.
